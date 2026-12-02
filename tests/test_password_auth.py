"""Tests for local password login (UNIT_AUTH_MODE=password).

Covers: hashed-only storage, password policy, lockout, disable/enable,
session source/mode precedence (password sessions ignored in CAC mode,
proxy header ignored in password mode), admin-only account management,
dev login still testing-only, migration of pre-existing databases, and
the full login flow over HTTP against the real server.
"""
import http.client
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
import urllib.parse
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as app_module
import auth
import db
import handlers

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class FakeHandler:
    """Minimal stand-in for BaseHTTPRequestHandler for get_current_user."""

    def __init__(self, headers, client_address=None):
        self.headers = headers
        if client_address is not None:
            self.client_address = client_address


def make_ctx(conn, role="admin", fields=None, query=None, upload_dir=""):
    class App:
        pass
    app = App()
    app.conn = conn
    app.sp = None
    app.pbi = None
    app.sp_error = None
    app.pbi_error = None
    app.data_dir = ""
    app.upload_dir = upload_dir
    app.secret = b"test-secret"
    user = {"username": "test.%s" % role, "display_name": "Test",
            "role": role, "source": "password", "csrf": "x"}
    return handlers.Ctx(app, user, query or {}, fields or {},
                        {}, {"unit_csrf": "x"}, "POST")


class PasswordCase(unittest.TestCase):
    """Base: temp DB + saved/restored auth env vars."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.init_db(self.tmp.name)
        self.secret = auth.load_secret(self.tmp.name)
        self._saved = {k: os.environ.get(k) for k in
                       ("UNIT_AUTH_MODE", "UNIT_DEV_LOGIN")}
        os.environ.pop("UNIT_AUTH_MODE", None)
        os.environ.pop("UNIT_DEV_LOGIN", None)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()
        for key, val in self._saved.items():
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val

    def set_password_mode(self):
        os.environ["UNIT_AUTH_MODE"] = "password"

    def _session_cookie(self, username, role, source="password"):
        return auth.make_session(self.secret, username, role, username,
                                 source=source)

    def _user_from_cookie(self, cookie):
        handler = FakeHandler({"Cookie": "unit_session=" + cookie})
        return auth.get_current_user(handler, self.conn, self.secret)


# ---------------------------------------------------------------- storage
class HashStorageCase(PasswordCase):
    def test_hash_is_not_plaintext_and_is_salted(self):
        h1 = db.hash_password("correct horse battery staple")
        h2 = db.hash_password("correct horse battery staple")
        self.assertNotIn("correct horse", h1)
        self.assertTrue(h1.startswith("scrypt$"))
        # Same password, different salt: the stored values differ.
        self.assertNotEqual(h1, h2)
        self.assertTrue(db.verify_password("correct horse battery staple", h1))
        self.assertTrue(db.verify_password("correct horse battery staple", h2))
        self.assertFalse(db.verify_password("wrong password", h1))

    def test_verify_rejects_garbage_and_empty(self):
        self.assertFalse(db.verify_password("anything", ""))
        self.assertFalse(db.verify_password("anything", "not-a-hash"))
        self.assertFalse(db.verify_password("anything", "scrypt$1$2"))
        self.assertFalse(db.verify_password("", db.hash_password("x")))

    def test_password_policy_min_length(self):
        ok, msg = db.check_password("short")
        self.assertFalse(ok)
        self.assertIn("8", msg)
        ok, _ = db.check_password("long-enough-1")
        self.assertTrue(ok)

    def test_set_password_rejects_short_and_unknown_user(self):
        ok, msg = db.set_password(self.conn, "admin", "jeremy.davis", "short")
        self.assertFalse(ok)
        ok, msg = db.set_password(self.conn, "admin", "no.such.user",
                                  "long-enough-1")
        self.assertFalse(ok)
        self.assertIn("not found", msg)

    def test_set_password_stores_hash_not_plaintext(self):
        ok, _ = db.set_password(self.conn, "admin", "jeremy.davis",
                                "correct-horse-1")
        self.assertTrue(ok)
        row = db.get_user(self.conn, "jeremy.davis")
        self.assertNotIn("correct-horse-1", row["password_hash"])
        self.assertTrue(row["password_hash"].startswith("scrypt$"))
        self.assertTrue(db.verify_password("correct-horse-1",
                                           row["password_hash"]))
        # The audit row records the reset, never the password.
        rows = db.list_audit(self.conn)
        self.assertTrue(any(a["action"] == "user.password.set"
                            for a in rows))
        self.assertFalse(any("correct-horse-1" in a["details"]
                             for a in rows))

    def test_add_user_with_and_without_password(self):
        ok, _ = db.add_user(self.conn, "admin", "with.pw", "With Pw",
                            "viewer", password="with-password-1")
        self.assertTrue(ok)
        row = db.get_user(self.conn, "with.pw")
        self.assertTrue(db.verify_password("with-password-1",
                                           row["password_hash"]))
        ok, _ = db.add_user(self.conn, "admin", "without.pw", "Without Pw",
                            "viewer")
        self.assertTrue(ok)
        row = db.get_user(self.conn, "without.pw")
        self.assertEqual(row["password_hash"], "")
        # A too-short password at creation is refused, user not created.
        ok, msg = db.add_user(self.conn, "admin", "short.pw", "Short Pw",
                              "viewer", password="short")
        self.assertFalse(ok)
        self.assertIsNone(db.get_user(self.conn, "short.pw"))


# ---------------------------------------------------------------- lockout
class LockoutCase(PasswordCase):
    def test_five_failures_lock_and_success_clears(self):
        db.set_password(self.conn, "admin", "jeremy.davis",
                        "correct-horse-1")
        for _ in range(4):
            self.assertFalse(
                db.record_failed_login(self.conn, "jeremy.davis"))
        row = db.get_user(self.conn, "jeremy.davis")
        self.assertFalse(db.account_locked(row))
        self.assertTrue(db.record_failed_login(self.conn, "jeremy.davis"))
        self.assertTrue(db.account_locked(
            db.get_user(self.conn, "jeremy.davis")))
        # A good login clears the count and the lockout.
        db.record_successful_login(self.conn, "jeremy.davis")
        row = db.get_user(self.conn, "jeremy.davis")
        self.assertFalse(db.account_locked(row))
        self.assertEqual(row["failed_attempts"], 0)

    def test_lockout_expires_and_reset_unlocks(self):
        db.set_password(self.conn, "admin", "jeremy.davis",
                        "correct-horse-1")
        for _ in range(5):
            db.record_failed_login(self.conn, "jeremy.davis")
        self.assertTrue(db.account_locked(
            db.get_user(self.conn, "jeremy.davis")))
        # Expired lockout (past timestamp): no longer locked.
        self.conn.execute(
            "UPDATE users SET locked_until = 1 WHERE username = ?",
            ("jeremy.davis",))
        self.conn.commit()
        self.assertFalse(db.account_locked(
            db.get_user(self.conn, "jeremy.davis")))
        # Re-lock, then a password reset by an admin unlocks at once.
        for _ in range(5):
            db.record_failed_login(self.conn, "jeremy.davis")
        self.assertTrue(db.account_locked(
            db.get_user(self.conn, "jeremy.davis")))
        ok, _ = db.set_password(self.conn, "admin", "jeremy.davis",
                                "brand-new-pass-1")
        self.assertTrue(ok)
        self.assertFalse(db.account_locked(
            db.get_user(self.conn, "jeremy.davis")))

    def test_expired_lockout_resets_the_count(self):
        # Regression (reviewer S1): after a 15-minute lockout expired,
        # the failure count stayed at 5, so one more wrong password
        # re-locked at once. An expired lockout restarts the count.
        db.set_password(self.conn, "admin", "jeremy.davis",
                        "correct-horse-1")
        for _ in range(5):
            db.record_failed_login(self.conn, "jeremy.davis")
        self.assertTrue(db.account_locked(
            db.get_user(self.conn, "jeremy.davis")))
        # Fake the expiry: lockout timestamp in the past.
        self.conn.execute(
            "UPDATE users SET locked_until = 1 WHERE username = ?",
            ("jeremy.davis",))
        self.conn.commit()
        # One more failure does NOT re-lock; the count restarts at 1.
        self.assertFalse(db.record_failed_login(self.conn, "jeremy.davis"))
        row = db.get_user(self.conn, "jeremy.davis")
        self.assertFalse(db.account_locked(row))
        self.assertEqual(row["failed_attempts"], 1)
        # Four more failures (five since the expiry) lock again.
        for _ in range(3):
            self.assertFalse(
                db.record_failed_login(self.conn, "jeremy.davis"))
        self.assertTrue(db.record_failed_login(self.conn, "jeremy.davis"))

    def test_failed_login_for_unknown_user_records_nothing(self):
        self.assertFalse(db.record_failed_login(self.conn, "ghost.user"))


# ---------------------------------------------------------------- disable
class DisableCase(PasswordCase):
    def test_disable_blocks_login_and_kills_session(self):
        self.set_password_mode()
        db.set_password(self.conn, "admin", "jeremy.davis",
                        "correct-horse-1")
        db.add_user(self.conn, "admin", "second.admin", "Second", "admin")
        cookie = self._session_cookie("jeremy.davis", "admin")
        self.assertIsNotNone(self._user_from_cookie(cookie))
        ok, _ = db.set_user_disabled(self.conn, "admin", "jeremy.davis",
                                     True)
        self.assertTrue(ok)
        # The live session dies on the next request.
        self.assertIsNone(self._user_from_cookie(cookie))
        # Re-enabling restores it (same cookie, still within TTL).
        ok, _ = db.set_user_disabled(self.conn, "admin", "jeremy.davis",
                                     False)
        self.assertTrue(ok)
        self.assertIsNotNone(self._user_from_cookie(cookie))

    def test_cannot_disable_last_admin(self):
        ok, msg = db.set_user_disabled(self.conn, "admin", "jeremy.davis",
                                       True)
        self.assertFalse(ok)
        self.assertIn("last admin", msg)
        db.add_user(self.conn, "admin", "second.admin", "Second", "admin")
        ok, _ = db.set_user_disabled(self.conn, "admin", "jeremy.davis",
                                     True)
        self.assertTrue(ok)

    def test_cannot_disable_last_enabled_admin(self):
        # Regression (reviewer B1): with two admins, disabling the
        # first used to succeed and then disabling the second — the
        # last ENABLED admin — also succeeded, leaving zero admins
        # who could sign in. count_admins counts enabled admins only.
        db.add_user(self.conn, "admin", "second.admin", "Second", "admin")
        ok, _ = db.set_user_disabled(self.conn, "admin", "jeremy.davis",
                                     True)
        self.assertTrue(ok)
        self.assertEqual(db.count_admins(self.conn), 1)
        ok, msg = db.set_user_disabled(self.conn, "admin", "second.admin",
                                       True)
        self.assertFalse(ok)
        self.assertIn("last admin", msg)
        self.assertFalse(db.is_disabled(
            db.get_user(self.conn, "second.admin")))
        # Same root cause: removing or demoting the last ENABLED admin
        # is refused too, even though a disabled admin still exists.
        ok, msg = db.remove_user(self.conn, "admin", "second.admin")
        self.assertFalse(ok)
        self.assertIn("last admin", msg)
        ok, msg = db.set_user_role(self.conn, "admin", "second.admin",
                                   "viewer")
        self.assertFalse(ok)
        self.assertIn("last admin", msg)
        # The "Admins: N" count is enabled admins only.
        self.assertEqual(db.count_admins(self.conn), 1)

    def test_disable_unknown_user(self):
        ok, msg = db.set_user_disabled(self.conn, "admin", "ghost.user",
                                       True)
        self.assertFalse(ok)
        self.assertIn("not found", msg)


# ---------------------------------------------------------------- migration
class MigrationCase(unittest.TestCase):
    def test_old_database_gains_columns_and_keeps_working(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "unit.db")
            # A database as an earlier version created it: users table
            # with NO password/disabled/lockout columns.
            conn = sqlite3.connect(path)
            conn.execute(
                "CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT,"
                " username TEXT UNIQUE NOT NULL, display_name TEXT NOT NULL,"
                " role TEXT NOT NULL CHECK (role IN ('admin','editor',"
                "'viewer')), created_at TEXT NOT NULL)")
            conn.execute(
                "INSERT INTO users (username, display_name, role,"
                " created_at) VALUES ('old.user', 'Old User', 'editor',"
                " '2026-01-01T00:00:00+00:00')")
            conn.commit()
            conn.close()
            # Opening it with the current code migrates it in place.
            conn = db.init_db(tmp)
            try:
                cols = {r[1] for r in
                        conn.execute("PRAGMA table_info(users)")}
                for col in ("password_hash", "disabled", "failed_attempts",
                            "locked_until"):
                    self.assertIn(col, cols)
                row = db.get_user(conn, "old.user")
                self.assertIsNotNone(row)
                self.assertEqual(row["role"], "editor")
                self.assertEqual(row["password_hash"], "")
                self.assertFalse(db.is_disabled(row))
                # The old user can now have a password set and use it.
                ok, _ = db.set_password(conn, "admin", "old.user",
                                        "old-user-pass-1")
                self.assertTrue(ok)
                self.assertTrue(db.verify_password(
                    "old-user-pass-1",
                    db.get_user(conn, "old.user")["password_hash"]))
            finally:
                # Close before the temp dir is deleted (Windows file
                # lock) — including on the assertion-failure path.
                conn.close()


# ---------------------------------------------------------------- mode precedence
class ModePrecedenceCase(PasswordCase):
    def test_auth_mode_defaults_to_cac_and_rejects_garbage(self):
        self.assertEqual(auth.auth_mode(), "cac")
        os.environ["UNIT_AUTH_MODE"] = "banana"
        self.assertEqual(auth.auth_mode(), "cac")
        os.environ["UNIT_AUTH_MODE"] = "PASSWORD"
        self.assertEqual(auth.auth_mode(), "password")

    def test_password_session_ignored_in_cac_mode(self):
        cookie = self._session_cookie("jeremy.davis", "admin")
        # CAC mode (default): a password session is not honoured, and
        # with no proxy header there is no user at all.
        self.assertIsNone(self._user_from_cookie(cookie))

    def test_password_session_works_in_password_mode(self):
        self.set_password_mode()
        db.set_password(self.conn, "admin", "jeremy.davis",
                        "correct-horse-1")
        cookie = self._session_cookie("jeremy.davis", "admin")
        user = self._user_from_cookie(cookie)
        self.assertIsNotNone(user)
        self.assertEqual(user["role"], "admin")
        self.assertEqual(user["source"], "password")

    def test_proxy_header_ignored_in_password_mode(self):
        self.set_password_mode()
        handler = FakeHandler({"X-Remote-User": "jeremy.davis"},
                              client_address=("127.0.0.1", 1234))
        self.assertIsNone(auth.get_current_user(handler, self.conn,
                                                self.secret))
        # Even with a valid password session cookie present, a forged
        # header adds nothing (the session is what authenticates).
        cookie = self._session_cookie("sample.viewer", "viewer")
        handler = FakeHandler({"Cookie": "unit_session=" + cookie,
                               "X-Remote-User": "jeremy.davis"},
                              client_address=("127.0.0.1", 1234))
        user = auth.get_current_user(handler, self.conn, self.secret)
        self.assertEqual(user["username"], "sample.viewer")

    def test_proxy_header_still_works_in_cac_mode(self):
        handler = FakeHandler({"X-Remote-User": "jeremy.davis"},
                              client_address=("127.0.0.1", 1234))
        user = auth.get_current_user(handler, self.conn, self.secret)
        self.assertEqual(user["role"], "admin")
        self.assertEqual(user["source"], "proxy")

    def test_disabled_cac_user_is_not_a_viewer(self):
        db.add_user(self.conn, "admin", "second.admin", "Second", "admin")
        db.set_user_disabled(self.conn, "admin", "jeremy.davis", True)
        handler = FakeHandler({"X-Remote-User": "jeremy.davis"},
                              client_address=("127.0.0.1", 1234))
        self.assertIsNone(auth.get_current_user(handler, self.conn,
                                                self.secret))

    def test_dev_session_ignored_in_password_mode_when_dev_off(self):
        self.set_password_mode()
        cookie = self._session_cookie("jeremy.davis", "admin",
                                      source="dev")
        self.assertIsNone(self._user_from_cookie(cookie))

    def test_session_role_follows_db_for_password_sessions(self):
        self.set_password_mode()
        # Payload claims admin; the DB says editor. DB wins.
        cookie = self._session_cookie("sample.editor", "admin")
        user = self._user_from_cookie(cookie)
        self.assertEqual(user["role"], "editor")


# ---------------------------------------------------------------- handlers
class LoginHandlerCase(PasswordCase):
    def _login_post(self, username, password):
        ctx = make_ctx(self.conn, fields={
            "csrf": "x", "username": username, "password": password})
        return handlers.local_login_post(ctx)

    def test_correct_login_issues_password_session(self):
        self.set_password_mode()
        db.set_password(self.conn, "admin", "jeremy.davis",
                        "correct-horse-1")
        resp = self._login_post("jeremy.davis", "correct-horse-1")
        self.assertEqual(resp.status, 302)
        cookie = resp.headers.get("Set-Cookie", "")
        self.assertIn("unit_session=", cookie)
        value = cookie.split("unit_session=", 1)[1].split(";", 1)[0]
        # make_ctx signs with b"test-secret", not the temp-dir secret.
        payload = auth.parse_session(b"test-secret", value)
        self.assertIsNotNone(payload)
        self.assertEqual(payload.get("s"), "password")

    def test_wrong_password_rejected_with_generic_message(self):
        self.set_password_mode()
        db.set_password(self.conn, "admin", "jeremy.davis",
                        "correct-horse-1")
        resp = self._login_post("jeremy.davis", "wrong-password")
        self.assertEqual(resp.status, 302)
        self.assertIn("Wrong%20username%20or%20password",
                      resp.headers.get("Location", ""))
        self.assertNotIn("unit_session", resp.headers.get("Set-Cookie", ""))

    def test_unknown_user_gets_same_message(self):
        self.set_password_mode()
        resp = self._login_post("ghost.user", "whatever-password")
        self.assertEqual(resp.status, 302)
        self.assertIn("Wrong%20username%20or%20password",
                      resp.headers.get("Location", ""))
        self.assertNotIn("unit_session", resp.headers.get("Set-Cookie", ""))

    def test_user_without_password_cannot_log_in(self):
        self.set_password_mode()
        resp = self._login_post("sample.viewer", "anything-at-all")
        self.assertEqual(resp.status, 302)
        self.assertIn("Wrong%20username%20or%20password",
                      resp.headers.get("Location", ""))

    def test_locked_account_rejects_even_correct_password(self):
        self.set_password_mode()
        db.set_password(self.conn, "admin", "jeremy.davis",
                        "correct-horse-1")
        for _ in range(5):
            self._login_post("jeremy.davis", "wrong-password")
        resp = self._login_post("jeremy.davis", "correct-horse-1")
        self.assertEqual(resp.status, 302)
        self.assertIn("locked", resp.headers.get("Location", ""))
        self.assertNotIn("unit_session", resp.headers.get("Set-Cookie", ""))

    def test_fifth_failure_does_not_reveal_lockout(self):
        # Regression (reviewer S2): the 5th failure used to say
        # "locked", which confirms the account exists after 5 tries,
        # and a wrong password while locked also leaked it. Now the
        # lockout is revealed only to a CORRECT password while locked.
        self.set_password_mode()
        db.set_password(self.conn, "admin", "jeremy.davis",
                        "correct-horse-1")
        for _ in range(5):
            resp = self._login_post("jeremy.davis", "wrong-password")
            self.assertIn("Wrong%20username%20or%20password",
                          resp.headers.get("Location", ""))
            self.assertNotIn("locked", resp.headers.get("Location", ""))
        # Wrong password while locked: still the generic error.
        resp = self._login_post("jeremy.davis", "another-wrong-password")
        self.assertIn("Wrong%20username%20or%20password",
                      resp.headers.get("Location", ""))
        self.assertNotIn("locked", resp.headers.get("Location", ""))
        # Correct password while locked: the one place the lockout is
        # revealed — and still no session is issued.
        resp = self._login_post("jeremy.davis", "correct-horse-1")
        self.assertIn("locked", resp.headers.get("Location", ""))
        self.assertIn("15%20minutes", resp.headers.get("Location", ""))
        self.assertNotIn("unit_session", resp.headers.get("Set-Cookie", ""))

    def test_login_tolerates_pre_migration_row(self):
        # Regression (reviewer S6): a users row from before password
        # login has no password_hash column. Logging in as that user
        # must fail cleanly with the generic error, not a 500.
        import sqlite3
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "unit.db")
            raw = sqlite3.connect(path)
            try:
                raw.execute(
                    "CREATE TABLE users (id INTEGER PRIMARY KEY"
                    " AUTOINCREMENT, username TEXT UNIQUE NOT NULL,"
                    " display_name TEXT NOT NULL, role TEXT NOT NULL,"
                    " created_at TEXT NOT NULL)")
                raw.execute(
                    "INSERT INTO users (username, display_name, role,"
                    " created_at) VALUES ('old.user', 'Old User', 'viewer',"
                    " '2026-01-01T00:00:00+00:00')")
                raw.commit()
                raw.row_factory = sqlite3.Row
                self.set_password_mode()
                ctx = make_ctx(raw, fields={
                    "csrf": "x", "username": "old.user",
                    "password": "whatever-password"})
                resp = handlers.local_login_post(ctx)
                self.assertEqual(resp.status, 302)
                self.assertIn("Wrong%20username%20or%20password",
                              resp.headers.get("Location", ""))
            finally:
                # Close before the temp dir is deleted (Windows file
                # lock) — including on the assertion-failure path.
                raw.close()

    def test_disabled_account_cannot_log_in(self):
        self.set_password_mode()
        db.set_password(self.conn, "admin", "jeremy.davis",
                        "correct-horse-1")
        db.add_user(self.conn, "admin", "second.admin", "Second", "admin")
        db.set_user_disabled(self.conn, "admin", "jeremy.davis", True)
        resp = self._login_post("jeremy.davis", "correct-horse-1")
        self.assertEqual(resp.status, 302)
        self.assertNotIn("unit_session", resp.headers.get("Set-Cookie", ""))

    def test_disabled_account_login_runs_dummy_hash_check(self):
        # Re-review nit: the disabled-account branch used to return the
        # generic error immediately, skipping the dummy scrypt check
        # the unknown-user and wrong-password-while-locked branches
        # run — a timing tell that the account is disabled rather
        # than unknown. Now it costs the same dummy check.
        self.set_password_mode()
        db.set_password(self.conn, "admin", "jeremy.davis",
                        "correct-horse-1")
        db.add_user(self.conn, "admin", "second.admin", "Second", "admin")
        db.set_user_disabled(self.conn, "admin", "jeremy.davis", True)
        calls = []
        real_verify = db.verify_password

        def spy(password, stored):
            calls.append(stored)
            return real_verify(password, stored)

        db.verify_password = spy
        try:
            resp = self._login_post("jeremy.davis", "correct-horse-1")
        finally:
            db.verify_password = real_verify
        self.assertEqual(resp.status, 302)
        self.assertNotIn("unit_session", resp.headers.get("Set-Cookie", ""))
        # Exactly one check, against the dummy hash — not the real one.
        self.assertEqual(len(calls), 1)
        self.assertNotEqual(calls[0],
                            db.get_user(self.conn, "jeremy.davis")
                            ["password_hash"])

    def test_login_pages_are_distinct(self):
        self.set_password_mode()
        ctx = make_ctx(self.conn, role="admin")
        ctx.method = "GET"
        resp = handlers.local_login_page(ctx)
        self.assertIn(b"Sign in to ChamboGram", resp.body)
        self.assertIn(b"15 minutes", resp.body)
        self.assertNotIn(b"DEV LOGIN", resp.body)
        self.assertNotIn(b"Role", resp.body)
        resp = handlers.dev_login_page(ctx)
        self.assertIn(b"DEV LOGIN", resp.body)
        self.assertIn(b"role", resp.body)

    def test_dispatcher_cac_mode_has_no_password_login(self):
        # Default (CAC) mode: GET explains CAC, POST is refused.
        ctx = make_ctx(self.conn, role="admin")
        ctx.method = "GET"
        resp = handlers.login_page(ctx)
        self.assertIn(b"CAC", resp.body)
        self.assertNotIn(b"Password", resp.body)
        ctx = make_ctx(self.conn, fields={"csrf": "x",
                                          "username": "jeremy.davis",
                                          "password": "correct-horse-1"})
        resp = handlers.login_post(ctx)
        self.assertEqual(resp.status, 403)

    def test_dispatcher_password_mode_serves_local_login(self):
        self.set_password_mode()
        ctx = make_ctx(self.conn, role="admin")
        ctx.method = "GET"
        resp = handlers.login_page(ctx)
        self.assertIn(b"Sign in to ChamboGram", resp.body)


class AdminAccountCase(PasswordCase):
    def test_non_admin_cannot_manage_accounts(self):
        for fn, fields in (
                (handlers.admin_users_password,
                 {"csrf": "x", "username": "jeremy.davis",
                  "password": "new-password-1"}),
                (handlers.admin_users_disable,
                 {"csrf": "x", "username": "sample.viewer"}),
                (handlers.admin_users_add,
                 {"csrf": "x", "username": "evil.user",
                  "display_name": "", "role": "admin",
                  "password": "evil-password-1"})):
            for role in ("viewer", "editor"):
                ctx = make_ctx(self.conn, role=role, fields=fields)
                resp = fn(ctx)
                self.assertEqual(resp.status, 403, (fn.__name__, role))
        self.assertIsNone(db.get_user(self.conn, "evil.user"))

    def test_admin_password_reset_and_disable_over_handlers(self):
        db.set_password(self.conn, "admin", "sample.viewer",
                        "old-password-1")
        ctx = make_ctx(self.conn, fields={
            "csrf": "x", "username": "sample.viewer",
            "password": "new-password-1"})
        resp = handlers.admin_users_password(ctx)
        self.assertEqual(resp.status, 302)
        row = db.get_user(self.conn, "sample.viewer")
        self.assertTrue(db.verify_password("new-password-1",
                                           row["password_hash"]))
        self.assertFalse(db.verify_password("old-password-1",
                                            row["password_hash"]))
        ctx = make_ctx(self.conn, fields={
            "csrf": "x", "username": "sample.viewer"})
        resp = handlers.admin_users_disable(ctx)
        self.assertEqual(resp.status, 302)
        self.assertTrue(db.is_disabled(
            db.get_user(self.conn, "sample.viewer")))
        # Toggling again re-enables.
        resp = handlers.admin_users_disable(ctx)
        self.assertEqual(resp.status, 302)
        self.assertFalse(db.is_disabled(
            db.get_user(self.conn, "sample.viewer")))

    def test_admin_cannot_disable_self(self):
        ctx = make_ctx(self.conn, fields={
            "csrf": "x", "username": "test.admin"})
        resp = handlers.admin_users_disable(ctx)
        self.assertEqual(resp.status, 302)
        self.assertIn("yourself", resp.headers.get("Location", ""))

    def test_admin_users_page_shows_account_status(self):
        db.set_password(self.conn, "admin", "jeremy.davis",
                        "correct-horse-1")
        ctx = make_ctx(self.conn, role="admin")
        ctx.method = "GET"
        resp = handlers.admin_users(ctx)
        self.assertEqual(resp.status, 200)
        self.assertIn(b"password set", resp.body)
        self.assertIn(b"no password set", resp.body)  # sample users
        self.assertIn(b"Reset a password", resp.body)
        self.assertIn(b"Disable", resp.body)


# ---------------------------------------------------------------- HTTP
class PasswordHttpCase(unittest.TestCase):
    """Boots the real server in password mode and drives the login flow."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls._saved = {k: os.environ.get(k) for k in
                      ("UNIT_AUTH_MODE", "UNIT_DEV_LOGIN", "UNIT_SECRET")}
        os.environ["UNIT_AUTH_MODE"] = "password"
        os.environ.pop("UNIT_DEV_LOGIN", None)
        os.environ["UNIT_SECRET"] = "password-http-test-secret"
        cls.state = app_module.AppState(cls.tmp.name)
        db.set_password(cls.state.conn, "system", "jeremy.davis",
                        "correct-horse-1")
        db.add_user(cls.state.conn, "system", "lockout.test",
                    "Lockout Test", "viewer", password="lockout-pass-1")
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0),
                                         app_module.Handler)
        cls.server.app_state = cls.state
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever,
                                      daemon=True)
        cls.thread.start()
        cls.cookies = {}

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.state.conn.close()
        cls.tmp.cleanup()
        for key, val in cls._saved.items():
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val

    def setUp(self):
        type(self).cookies = {}

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        hdrs = dict(headers or {})
        if self.cookies:
            hdrs["Cookie"] = "; ".join("%s=%s" % kv
                                       for kv in self.cookies.items())
        conn.request(method, path, body=body, headers=hdrs)
        resp = conn.getresponse()
        data = resp.read()
        for key, val in resp.getheaders():
            if key.lower() == "set-cookie":
                pair = val.split(";", 1)[0]
                if "=" in pair:
                    k, _, v = pair.partition("=")
                    self.cookies[k.strip()] = v.strip()
        conn.close()
        return resp.status, dict(resp.getheaders()), data

    def get(self, path):
        return self.request("GET", path)

    def post_form(self, path, fields):
        body = urllib.parse.urlencode(fields)
        return self.request("POST", path, body=body,
                            headers={"Content-Type":
                                     "application/x-www-form-urlencoded"})

    def login(self, username, password):
        status, _, _ = self.get("/login")
        self.assertEqual(status, 200)
        csrf = self.cookies.get("unit_csrf")
        self.assertTrue(csrf)
        return self.post_form("/login", {
            "csrf": csrf, "username": username, "password": password})

    def test_login_page_is_the_production_page(self):
        status, _, body = self.get("/login")
        self.assertEqual(status, 200)
        self.assertIn(b"Sign in to ChamboGram", body)
        self.assertNotIn(b"DEV LOGIN", body)

    def test_full_password_login_flow_over_http(self):
        # Anonymous home: not signed in.
        status, _, body = self.get("/")
        self.assertIn(b"Not signed in", body)
        # Wrong password: no session.
        status, headers, _ = self.login("jeremy.davis", "wrong-password")
        self.assertEqual(status, 302)
        self.assertNotIn("unit_session", self.cookies)
        # Right password: session, dashboard renders.
        status, headers, _ = self.login("jeremy.davis", "correct-horse-1")
        self.assertEqual(status, 302)
        self.assertIn("unit_session", self.cookies)
        status, _, body = self.get("/")
        self.assertEqual(status, 200)
        self.assertIn(b"Commander dashboard", body)
        # Logout (POST + CSRF) clears the session.
        status, _, _ = self.post_form(
            "/logout", {"csrf": self.cookies["unit_csrf"]})
        self.assertEqual(status, 302)
        status, _, body = self.get("/")
        self.assertIn(b"Not signed in", body)

    def test_lockout_over_http(self):
        for _ in range(5):
            status, headers, _ = self.login("lockout.test", "wrong-password")
            self.assertEqual(status, 302)
            self.assertNotIn("unit_session", self.cookies)
        # Now locked: even the right password is refused.
        status, headers, _ = self.login("lockout.test", "lockout-pass-1")
        self.assertEqual(status, 302)
        self.assertIn("locked", headers.get("Location", ""))
        self.assertNotIn("unit_session", self.cookies)
        # An admin reset unlocks the account (reset via the DB here;
        # the UI path is covered in AdminAccountCase).
        db.set_password(self.state.conn, "system", "lockout.test",
                        "lockout-pass-2")
        status, _, _ = self.login("lockout.test", "lockout-pass-2")
        self.assertEqual(status, 302)
        self.assertIn("unit_session", self.cookies)

    def test_proxy_header_ignored_over_http(self):
        # A forged X-Remote-User header from the loopback test client
        # must NOT sign anyone in when password mode is on.
        status, _, body = self.get(
            "/", )
        self.assertIn(b"Not signed in", body)
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("GET", "/", headers={
            "X-Remote-User": "jeremy.davis"})
        resp = conn.getresponse()
        body = resp.read()
        conn.close()
        self.assertIn(b"Not signed in", body)

    def test_admin_creates_user_who_can_log_in(self):
        status, _, _ = self.login("jeremy.davis", "correct-horse-1")
        self.assertIn("unit_session", self.cookies)
        csrf = self.cookies["unit_csrf"]
        status, _, _ = self.post_form("/admin/users/add", {
            "csrf": csrf, "username": "new.person",
            "display_name": "New Person", "role": "editor",
            "password": "new-person-pass-1"})
        self.assertEqual(status, 302)
        self.cookies.pop("unit_session", None)
        status, _, _ = self.login("new.person", "new-person-pass-1")
        self.assertEqual(status, 302)
        self.assertIn("unit_session", self.cookies)
        status, _, body = self.get("/")
        self.assertIn(b"Commander dashboard", body)


if __name__ == "__main__":
    unittest.main()
