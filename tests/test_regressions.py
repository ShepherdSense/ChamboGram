"""Regression tests for the reviewer fix round (B1-B6, S1-S17).

Each test targets a finding the reviewers verified live against the
pre-fix code. Where a test exercises an HTTP path, it boots the real
server the same way tests/test_integration.py does.
"""
import base64
import hashlib
import hmac
import http.client
import json
import os
import re
import socket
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
import powerbi
import sharepoint
import uploads as up

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class FakeHandler:
    """Minimal stand-in for BaseHTTPRequestHandler for get_current_user."""

    def __init__(self, headers, client_address=None):
        self.headers = headers
        if client_address is not None:
            self.client_address = client_address


def make_ctx(conn, role="admin", fields=None, query=None, upload_dir="",
             app_extra=None):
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
    if app_extra:
        for key, val in app_extra.items():
            setattr(app, key, val)
    user = {"username": "test.%s" % role, "display_name": "Test",
            "role": role, "source": "dev", "csrf": "x"}
    return handlers.Ctx(app, user, query or {}, fields or {},
                        {}, {"unit_csrf": "x"}, "POST")


class DbCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.init_db(self.tmp.name)
        self.upload_dir = os.path.join(self.tmp.name, "uploads")
        os.makedirs(self.upload_dir, exist_ok=True)
        self._saved_dev_login = os.environ.get("UNIT_DEV_LOGIN")
        os.environ["UNIT_DEV_LOGIN"] = "1"

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()
        if self._saved_dev_login is None:
            os.environ.pop("UNIT_DEV_LOGIN", None)
        else:
            os.environ["UNIT_DEV_LOGIN"] = self._saved_dev_login


# ---------------------------------------------------------------- B2
class MalformedIdsCase(DbCase):
    def test_vehicles_add_bad_assignee(self):
        ctx = make_ctx(self.conn, fields={
            "csrf": "x", "identifier": "BAD-1", "vtype": "HMMWV",
            "status": "available", "assignee_id": "not-a-number",
            "notes": ""})
        resp = handlers.vehicles_add(ctx)
        self.assertEqual(resp.status, 302)
        self.assertIn("Bad", resp.headers["Location"])

    def test_milestone_toggle_bad_id(self):
        eid, _ = db.add_event(self.conn, "admin", "E", "", "2027-01-01", "")
        ctx = make_ctx(self.conn, fields={
            "csrf": "x", "event_id": str(eid), "milestone_id": "xyz"})
        resp = handlers.milestone_toggle(ctx)
        self.assertEqual(resp.status, 302)
        self.assertIn("Bad", resp.headers["Location"])

    def test_tasking_toggle_bad_id(self):
        eid, _ = db.add_event(self.conn, "admin", "E", "", "2027-01-01", "")
        ctx = make_ctx(self.conn, fields={
            "csrf": "x", "event_id": str(eid), "tasking_id": "1.5"})
        resp = handlers.tasking_toggle(ctx)
        self.assertEqual(resp.status, 302)
        self.assertIn("Bad", resp.headers["Location"])

    def test_tasking_add_bad_owner(self):
        eid, _ = db.add_event(self.conn, "admin", "E", "", "2027-01-01", "")
        ctx = make_ctx(self.conn, fields={
            "csrf": "x", "event_id": str(eid), "title": "T",
            "owner_id": "abc", "due_date": ""})
        resp = handlers.tasking_add(ctx)
        self.assertEqual(resp.status, 302)
        self.assertIn("Bad", resp.headers["Location"])

    def test_child_add_nonexistent_event(self):
        for fn, fields in (
                (handlers.milestone_add,
                 {"csrf": "x", "event_id": "99999", "title": "M",
                  "due_date": ""}),
                (handlers.tasking_add,
                 {"csrf": "x", "event_id": "99999", "title": "T",
                  "owner_id": "", "due_date": ""})):
            ctx = make_ctx(self.conn, fields=fields)
            resp = fn(ctx)
            self.assertEqual(resp.status, 302)
            self.assertIn("Event%20not%20found", resp.headers["Location"])

    def test_db_child_add_nonexistent_event_no_fk_error(self):
        mid, msg = db.add_milestone(self.conn, "admin", 99999, "M", "")
        self.assertIsNone(mid)
        self.assertIn("Event not found", msg)
        tid, msg = db.add_tasking(self.conn, "admin", 99999, "T", None, "")
        self.assertIsNone(tid)
        self.assertIn("Event not found", msg)


# ---------------------------------------------------------------- B3 / S17
class SessionRevocationCase(DbCase):
    def setUp(self):
        super().setUp()
        self.secret = auth.load_secret(self.tmp.name)

    def _session_cookie(self, username, role):
        return auth.make_session(self.secret, username, role, username)

    def _user_from_cookie(self, cookie):
        handler = FakeHandler({"Cookie": "unit_session=" + cookie})
        return auth.get_current_user(handler, self.conn, self.secret)

    def test_session_dead_after_user_removed(self):
        cookie = self._session_cookie("jeremy.davis", "admin")
        self.assertEqual(self._user_from_cookie(cookie)["role"], "admin")
        db.add_user(self.conn, "jeremy.davis", "jane.admin", "Jane", "admin")
        ok, _ = db.remove_user(self.conn, "jane.admin", "jeremy.davis")
        self.assertTrue(ok)
        self.assertIsNone(self._user_from_cookie(cookie))

    def test_session_role_follows_db_not_payload(self):
        cookie = self._session_cookie("sample.editor", "admin")
        # Payload claims admin; the DB says editor. DB wins.
        user = self._user_from_cookie(cookie)
        self.assertEqual(user["role"], "editor")
        db.set_user_role(self.conn, "jeremy.davis", "sample.editor", "viewer")
        user = self._user_from_cookie(cookie)
        self.assertEqual(user["role"], "viewer")

    def test_session_ignored_when_dev_login_off(self):
        cookie = self._session_cookie("jeremy.davis", "admin")
        self.assertIsNotNone(self._user_from_cookie(cookie))
        os.environ["UNIT_DEV_LOGIN"] = "0"
        try:
            self.assertIsNone(self._user_from_cookie(cookie))
        finally:
            os.environ["UNIT_DEV_LOGIN"] = "1"

    def test_parse_session_nondict_payload(self):
        raw = b'["not", "a", "dict"]'
        sig = hmac.new(self.secret, raw, hashlib.sha256).digest()
        value = (base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")
                 + "." + base64.urlsafe_b64encode(sig).rstrip(b"=")
                 .decode("ascii"))
        self.assertIsNone(auth.parse_session(self.secret, value))

    def test_load_secret_empty_file_regenerates(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "secret.key")
            with open(path, "wb") as fh:
                fh.write(b"")
            secret = auth.load_secret(tmp)
            self.assertEqual(len(secret), 64)  # token_hex(32)
            self.assertNotEqual(secret, b"")


# ---------------------------------------------------------------- B1 (proxy)
class ProxyHeaderCase(DbCase):
    def test_proxy_header_trusted_from_loopback_only(self):
        handler = FakeHandler({"X-Remote-User": "jeremy.davis"},
                              client_address=("127.0.0.1", 1234))
        user = auth.get_current_user(handler, self.conn, b"secret")
        self.assertEqual(user["role"], "admin")
        self.assertEqual(user["source"], "proxy")

    def test_proxy_header_ignored_from_remote_peer(self):
        handler = FakeHandler({"X-Remote-User": "jeremy.davis"},
                              client_address=("203.0.113.5", 1234))
        user = auth.get_current_user(handler, self.conn, b"secret")
        self.assertIsNone(user)


# ---------------------------------------------------------------- B4 / S14
class CsvImportCase(DbCase):
    def test_bom_csv_no_phantom_person(self):
        text = ("\ufeffname,rank,section,contact\n"
                "BOM One,SrA,Operations,b1@example.local\n"
                "BOM Two,SSgt,Support,b2@example.local\n")
        imported, errors = db.import_roster_csv(self.conn, "admin", text)
        self.assertEqual(imported, 2)
        self.assertEqual(errors, [])
        names = [p["name"] for p in db.list_people(self.conn)]
        self.assertNotIn("\ufeffname", names)
        self.assertIn("BOM One", names)

    def test_reimport_dedups(self):
        text = ("name,rank,section,contact\n"
                "Dup One,SrA,Operations,d1@example.local\n")
        imported, _ = db.import_roster_csv(self.conn, "admin", text)
        self.assertEqual(imported, 1)
        imported, errors = db.import_roster_csv(self.conn, "admin", text)
        self.assertEqual(imported, 0)
        self.assertTrue(any("duplicate" in e.lower() for e in errors))
        self.assertEqual(db.muster_counts(self.conn)["TOTAL"], 7)


# ---------------------------------------------------------------- B5
class AttachmentCleanupCase(DbCase):
    def _attach(self, owner_type, owner_id, filename="note.txt"):
        stored = "1_" + filename
        with open(os.path.join(self.upload_dir, stored), "wb") as fh:
            fh.write(b"attachment bytes")
        return db.add_upload(self.conn, "admin", stored, filename,
                             "text/plain", 16, "attachment", owner_type,
                             owner_id, "test file")

    def test_delete_person_removes_attachments(self):
        pid, _ = db.add_person(self.conn, "admin", "Doomed Person", "A1C",
                               "Ops", "")
        uid = self._attach("person", pid)
        ok, _ = db.delete_person(self.conn, "admin", pid,
                                 upload_dir=self.upload_dir)
        self.assertTrue(ok)
        self.assertIsNone(db.get_upload(self.conn, uid))
        self.assertFalse(os.path.exists(
            os.path.join(self.upload_dir, "1_note.txt")))

    def test_delete_event_removes_attachments_and_download_404s(self):
        eid, _ = db.add_event(self.conn, "admin", "Doomed Event", "",
                              "2027-01-01", "")
        uid = self._attach("event", eid)
        ok, _ = db.delete_event(self.conn, "admin", eid,
                                upload_dir=self.upload_dir)
        self.assertTrue(ok)
        self.assertIsNone(db.get_upload(self.conn, uid))
        self.assertFalse(os.path.exists(
            os.path.join(self.upload_dir, "1_note.txt")))
        ctx = make_ctx(self.conn, query={"id": [str(uid)]},
                       upload_dir=self.upload_dir)
        ctx.method = "GET"
        resp = handlers.download(ctx)
        self.assertEqual(resp.status, 404)


# ---------------------------------------------------------------- B6
class BootstrapCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._saved = os.environ.pop("UNIT_BOOTSTRAP_ADMIN", None)

    def tearDown(self):
        self.tmp.cleanup()
        if self._saved is None:
            os.environ.pop("UNIT_BOOTSTRAP_ADMIN", None)
        else:
            os.environ["UNIT_BOOTSTRAP_ADMIN"] = self._saved

    def test_bootstrap_never_promotes(self):
        conn = db.init_db(self.tmp.name)
        state = None
        try:
            self.assertEqual(db.get_user(conn, "sample.viewer")["role"], "viewer")
            os.environ["UNIT_BOOTSTRAP_ADMIN"] = "sample.viewer"
            try:
                state = app_module.AppState(self.tmp.name)
            finally:
                os.environ.pop("UNIT_BOOTSTRAP_ADMIN", None)
            self.assertEqual(db.get_user(conn, "sample.viewer")["role"], "viewer")
        finally:
            # Close both connections before tearDown deletes the temp
            # dir: on Windows an open sqlite handle locks unit.db and
            # the cleanup fails — including on the assertion-failure
            # path, so a FAIL does not turn into a masking cleanup
            # ERROR. (AppState opens its own connection to the same
            # unit.db.)
            conn.close()
            if state is not None:
                state.conn.close()

    def test_bootstrap_creates_missing_admin(self):
        os.environ["UNIT_BOOTSTRAP_ADMIN"] = "brand.new"
        try:
            state = app_module.AppState(self.tmp.name)
        finally:
            os.environ.pop("UNIT_BOOTSTRAP_ADMIN", None)
        try:
            row = db.get_user(state.conn, "brand.new")
            self.assertIsNotNone(row)
            self.assertEqual(row["role"], "admin")
        finally:
            # Close before tearDown deletes the temp dir (Windows
            # file lock) — including on the assertion-failure path.
            state.conn.close()


# ---------------------------------------------------------------- S1
class GitignoreCase(unittest.TestCase):
    def test_both_connector_configs_ignored(self):
        with open(os.path.join(BASE, ".gitignore"), encoding="utf-8") as fh:
            lines = [ln.strip() for ln in fh]
        self.assertIn("config/sharepoint.json", lines)
        self.assertIn("config/powerbi.json", lines)


# ---------------------------------------------------------------- S6 / S8 / S14 / S15 / S16
class DataValidationCase(DbCase):
    def test_event_date_must_be_real_yyyy_mm_dd(self):
        for bad in ("not-a-date", "2027-02-30", "2027-2-3", "20270203"):
            eid, msg = db.add_event(self.conn, "admin", "E", "", bad, "")
            self.assertIsNone(eid, bad)
            self.assertIn("YYYY-MM-DD", msg)
        eid, _ = db.add_event(self.conn, "admin", "E", "", "2027-02-28", "")
        self.assertIsNotNone(eid)

    def test_milestone_tasking_due_date_validated(self):
        eid, _ = db.add_event(self.conn, "admin", "E", "", "2027-01-01", "")
        mid, msg = db.add_milestone(self.conn, "admin", eid, "M", "soon")
        self.assertIsNone(mid)
        self.assertIn("YYYY-MM-DD", msg)
        tid, msg = db.add_tasking(self.conn, "admin", eid, "T", None, "soon")
        self.assertIsNone(tid)
        mid, _ = db.add_milestone(self.conn, "admin", eid, "M", "")
        self.assertIsNotNone(mid)  # empty due date is still allowed

    def test_negative_equipment_quantity_rejected(self):
        eid, msg = db.add_equipment(self.conn, "admin", "Bad item", -3,
                                    "available", "")
        self.assertIsNone(eid)
        self.assertIn("negative", msg)

    def test_duplicate_vehicle_identifier_rejected(self):
        vid, msg = db.add_vehicle(self.conn, "admin", "SAMPLE-01", "HMMWV",
                                  "available", None, "")
        self.assertIsNone(vid)
        self.assertIn("already exists", msg)
        vid, msg = db.add_vehicle(self.conn, "admin", "sample-01", "HMMWV",
                                  "available", None, "")
        self.assertIsNone(vid)

    def test_document_search_escapes_like_wildcards(self):
        db.add_upload(self.conn, "admin", "1_a.pdf", "100% sure.pdf",
                      "application/pdf", 10, "document", None, None, "")
        db.add_upload(self.conn, "admin", "2_b.txt", "a_b.txt",
                      "text/plain", 10, "document", None, None, "")
        db.add_upload(self.conn, "admin", "3_c.txt", "plain.txt",
                      "text/plain", 10, "document", None, None, "")
        results = db.list_documents(self.conn, "100%")
        self.assertEqual([r["original_name"] for r in results],
                         ["100% sure.pdf"])
        results = db.list_documents(self.conn, "a_b")
        self.assertEqual([r["original_name"] for r in results], ["a_b.txt"])

    def test_malformed_tasker_needs_attention(self):
        items = [
            {"title": "bad date", "done": 0, "due_date": "not-a-date",
             "owner_name": "A", "source": "sharepoint"},
            {"title": "good", "done": 0, "due_date": "2027-06-01",
             "owner_name": "B", "source": "built-in"},
        ]
        out = db.summarize_taskers(items, "2026-12-02")
        self.assertEqual(out["needs_attention"], 1)
        self.assertEqual(out["open"], 2)
        self.assertEqual(out["overdue"], 0)

    def test_readiness_excludes_malformed_from_on_track(self):
        self.conn.execute("DELETE FROM taskings")
        eid, _ = db.add_event(self.conn, "admin", "E", "", "2027-01-01", "")
        # Two valid on-track taskings + one malformed (inserted directly,
        # bypassing write validation, as a SharePoint tasker could be).
        for i in range(2):
            self.conn.execute(
                "INSERT INTO taskings (event_id, title, due_date, done)"
                " VALUES (?,?,?,0)", (eid, "good %d" % i, "2027-06-01"))
        self.conn.execute(
            "INSERT INTO taskings (event_id, title, due_date, done)"
            " VALUES (?,?,?,0)", (eid, "bad date", "not-a-date"))
        self.conn.commit()
        ready = db.readiness(self.conn, "2026-12-02")
        self.assertAlmostEqual(ready["taskers_pct"], 66.7, places=1)

    def test_upcoming_events_uses_local_today(self):
        from datetime import date as _date, timedelta as _td
        today = _date.today().isoformat()
        yesterday = (_date.today() - _td(days=1)).isoformat()
        db.add_event(self.conn, "admin", "Today Event", "", today, "")
        db.add_event(self.conn, "admin", "Yesterday Event", "", yesterday, "")
        titles = [e["title"] for e in db.upcoming_events(self.conn)]
        self.assertIn("Today Event", titles)
        self.assertNotIn("Yesterday Event", titles)


# ---------------------------------------------------------------- S10 / S9
class LayoutAndDownloadCase(DbCase):
    def test_event_titled_placeholder_does_not_resubstitute(self):
        eid, _ = db.add_event(self.conn, "admin", "{{body}}", "desc",
                              "2027-01-01", "")
        ctx = make_ctx(self.conn, query={"id": [str(eid)]})
        ctx.method = "GET"
        resp = handlers.event(ctx)
        self.assertEqual(resp.status, 200)
        html = resp.body.decode("utf-8")
        self.assertIn("<title>{{body}} — ChamboGram</title>", html)
        # The page body must not have been injected inside <title>.
        title = html.split("<title>", 1)[1].split("</title>", 1)[0]
        self.assertNotIn("Timeline", title)

    def test_download_uses_server_mime_not_uploader_mime(self):
        stored = "1_x.pdf"
        with open(os.path.join(self.upload_dir, stored), "wb") as fh:
            fh.write(b"%PDF-fake")
        uid = db.add_upload(self.conn, "admin", stored, "x.pdf",
                            "text/html", 9, "document", None, None, "")
        ctx = make_ctx(self.conn, query={"id": [str(uid)]},
                       upload_dir=self.upload_dir)
        ctx.method = "GET"
        resp = handlers.download(ctx)
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.content_type, "application/pdf")

    def test_download_empty_stored_name_404s(self):
        uid = db.add_upload(self.conn, "admin", "", "orphan.pdf",
                            "application/pdf", 9, "document", None, None, "")
        ctx = make_ctx(self.conn, query={"id": [str(uid)]},
                       upload_dir=self.upload_dir)
        ctx.method = "GET"
        resp = handlers.download(ctx)
        self.assertEqual(resp.status, 404)


# ---------------------------------------------------------------- S4
class UploadRollbackCase(DbCase):
    def test_failed_store_rolls_back_row(self):
        pid, _ = db.add_person(self.conn, "admin", "P", "A1C", "Ops", "")
        orig_store = up.store_upload

        def boom(*args, **kwargs):
            raise OSError("disk full (simulated)")

        up.store_upload = boom
        try:
            ctx = make_ctx(self.conn, fields={
                "csrf": "x", "person_id": str(pid), "description": ""},
                upload_dir=self.upload_dir)
            ctx.files = {"file": ("note.txt", "text/plain", b"hello")}
            resp = handlers.person_upload(ctx)
        finally:
            up.store_upload = orig_store
        self.assertEqual(resp.status, 302)
        self.assertIn("Upload%20failed", resp.headers["Location"])
        self.assertEqual(db.list_attachments(self.conn, "person", pid), [])


# ---------------------------------------------------------------- S11 / S13
class ConnectorConfigErrorCase(unittest.TestCase):
    def test_malformed_connector_json_surfaces_config_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = os.path.join(tmp, "bad.json")
            with open(bad, "w", encoding="utf-8") as fh:
                fh.write("{not json")
            with self.assertRaises(json.JSONDecodeError):
                sharepoint.SharePointConfig.from_env_and_file(
                    config_path=bad)
            with self.assertRaises(json.JSONDecodeError):
                powerbi.PowerBIConfig.from_env_and_file(config_path=bad)

    def test_appstate_records_connector_error(self):
        orig_sp = sharepoint.load_client
        orig_pbi = powerbi.load_client
        sharepoint.load_client = lambda: (_ for _ in ()).throw(
            ValueError("bad sharepoint json"))
        powerbi.load_client = lambda: (_ for _ in ()).throw(
            ValueError("bad powerbi json"))
        try:
            with tempfile.TemporaryDirectory() as tmp:
                state = app_module.AppState(tmp)
                try:
                    self.assertIsNone(state.sp)
                    self.assertIn("bad sharepoint json", state.sp_error)
                    self.assertIsNone(state.pbi)
                    self.assertIn("bad powerbi json", state.pbi_error)
                    ctx = handlers.Ctx(state, {
                        "username": "jeremy.davis", "display_name": "Jeremy",
                        "role": "admin", "source": "dev", "csrf": "x"},
                        {}, {}, {}, {"unit_csrf": "x"}, "GET")
                    body = handlers.settings(ctx).body.decode("utf-8")
                    self.assertIn("Configuration error", body)
                finally:
                    # Close before the temp dir is deleted (Windows
                    # file lock) — including on the assertion-failure
                    # path.
                    state.conn.close()
        finally:
            sharepoint.load_client = orig_sp
            powerbi.load_client = orig_pbi

    def test_settings_lists_live_powerbi_reports(self):
        class FakePBI:
            class config:
                tiles = [{"workspace_id": "ws-1", "report_id": "rep-1",
                          "title": "Readiness tile"}]

            def list_reports(self, workspace_id):
                return [{"id": "rep-1", "name": "Readiness"},
                        {"id": "rep-2", "name": "Manning"}]

        with tempfile.TemporaryDirectory() as tmp:
            conn = db.init_db(tmp)
            try:
                ctx = make_ctx(conn, app_extra={"pbi": FakePBI()})
                ctx.method = "GET"
                body = handlers.settings(ctx).body.decode("utf-8")
                self.assertIn("Readiness", body)
                self.assertIn("Manning", body)
            finally:
                # Close before the temp dir is deleted (Windows file
                # lock) — including on the assertion-failure path.
                conn.close()


# ---------------------------------------------------------------- HTTP level
class RegressionServerCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        os.environ["UNIT_DEV_LOGIN"] = "1"
        os.environ["UNIT_SECRET"] = "regression-test-secret"
        cls.state = app_module.AppState(cls.tmp.name)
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
        os.environ.pop("UNIT_DEV_LOGIN", None)
        os.environ.pop("UNIT_SECRET", None)

    def setUp(self):
        type(self).cookies = {}

    # -- http helpers ---------------------------------------------------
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

    def raw_request(self, raw_bytes):
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=10)
        sock.sendall(raw_bytes)
        chunks = []
        try:
            while True:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                chunks.append(chunk)
        finally:
            sock.close()
        head = b"".join(chunks).split(b"\r\n\r\n", 1)[0].decode("latin-1")
        status = int(head.split(" ", 2)[1])
        return status, head

    def get(self, path):
        return self.request("GET", path)

    def post_form(self, path, fields):
        body = urllib.parse.urlencode(fields)
        return self.request("POST", path, body=body,
                            headers={"Content-Type":
                                     "application/x-www-form-urlencoded"})

    def post_multipart(self, path, fields, file_field, filename, data,
                       content_type="application/octet-stream"):
        boundary = "----testboundary1234"
        parts = []
        for key, val in fields.items():
            parts.append(("--%s\r\nContent-Disposition: form-data; "
                          'name="%s"\r\n\r\n%s\r\n' % (boundary, key, val)
                          ).encode())
        parts.append(("--%s\r\nContent-Disposition: form-data; "
                      'name="%s"; filename="%s"\r\n'
                      "Content-Type: %s\r\n\r\n" % (boundary, file_field,
                                                    filename, content_type)
                      ).encode() + data + b"\r\n")
        parts.append(("--%s--\r\n" % boundary).encode())
        body = b"".join(parts)
        return self.request("POST", path, body=body,
                            headers={"Content-Type":
                                     "multipart/form-data; boundary=" + boundary})

    def login(self, username="jeremy.davis"):
        status, _, _ = self.get("/login")
        self.assertEqual(status, 200)
        csrf = self.cookies.get("unit_csrf")
        self.assertTrue(csrf)
        status, headers, _ = self.post_form("/login", {
            "csrf": csrf, "username": username, "role": "admin"})
        self.assertEqual(status, 302)
        self.assertIn("unit_session", self.cookies)

    # -- B2 over HTTP ----------------------------------------------------
    def test_bad_ids_over_http(self):
        self.login()
        csrf = self.cookies["unit_csrf"]
        status, headers, _ = self.post_form("/vehicles/add", {
            "csrf": csrf, "identifier": "HTTP-1", "vtype": "HMMWV",
            "status": "available", "assignee_id": "abc", "notes": ""})
        self.assertEqual(status, 302)  # was: connection dropped
        self.assertIn("Bad", headers.get("Location", ""))
        status, headers, _ = self.post_form("/event/tasking/add", {
            "csrf": csrf, "event_id": "99999", "title": "T",
            "owner_id": "", "due_date": ""})
        self.assertEqual(status, 302)
        self.assertIn("Event%20not%20found", headers.get("Location", ""))

    def test_garbage_content_length_400(self):
        status, _ = self.raw_request(
            b"POST /login HTTP/1.1\r\nHost: 127.0.0.1\r\n"
            b"Content-Length: garbage\r\n"
            b"Content-Type: application/x-www-form-urlencoded\r\n"
            b"Connection: close\r\n\r\n")
        self.assertEqual(status, 400)

    def test_oversized_body_413(self):
        status, _ = self.raw_request(
            b"POST /docs/upload HTTP/1.1\r\nHost: 127.0.0.1\r\n"
            b"Content-Length: 12582912\r\n"
            b"Content-Type: multipart/form-data; boundary=x\r\n"
            b"Connection: close\r\n\r\n")
        self.assertEqual(status, 413)

    def test_security_headers_present(self):
        self.login()
        status, headers, _ = self.get("/")
        self.assertEqual(status, 200)
        lowered = {k.lower(): v for k, v in headers.items()}
        self.assertEqual(lowered.get("x-content-type-options"), "nosniff")
        self.assertEqual(lowered.get("x-frame-options"), "SAMEORIGIN")
        self.assertIn("default-src 'self'",
                      lowered.get("content-security-policy", ""))

    # -- B3 over HTTP ----------------------------------------------------
    def test_dev_session_killed_when_dev_login_off(self):
        self.login()
        self.assertIn("unit_session", self.cookies)
        status, _, body = self.get("/")
        self.assertIn(b"Commander dashboard", body)
        os.environ["UNIT_DEV_LOGIN"] = "0"
        try:
            status, _, body = self.get("/")
            self.assertEqual(status, 200)
            self.assertIn(b"Not signed in", body)
        finally:
            os.environ["UNIT_DEV_LOGIN"] = "1"

    # -- B5 over HTTP ----------------------------------------------------
    def test_deleted_event_download_404s(self):
        self.login()
        csrf = self.cookies["unit_csrf"]
        status, _, _ = self.post_form("/event/add", {
            "csrf": csrf, "title": "Doomed HTTP Event",
            "description": "", "event_date": "2027-06-01",
            "location": "Hangar"})
        self.assertEqual(status, 302)
        status, _, body = self.get("/events")
        match = re.search(rb'/event\?id=(\d+)">Doomed HTTP Event', body)
        self.assertIsNotNone(match)
        event_id = match.group(1).decode()
        status, _, _ = self.post_multipart(
            "/event/upload", {"csrf": self.cookies["unit_csrf"],
                              "event_id": event_id,
                              "description": "doomed file"},
            "file", "doomed.txt", b"doomed bytes", "text/plain")
        self.assertEqual(status, 302)
        status, _, body = self.get("/event?id=" + event_id)
        match = re.search(rb"/download\?id=(\d+)", body)
        self.assertIsNotNone(match)
        upload_id = match.group(1).decode()
        status, _, data = self.get("/download?id=" + upload_id)
        self.assertEqual(status, 200)
        self.assertEqual(data, b"doomed bytes")
        status, _, _ = self.post_form("/event/delete", {
            "csrf": self.cookies["unit_csrf"], "event_id": event_id})
        self.assertEqual(status, 302)
        status, _, _ = self.get("/download?id=" + upload_id)
        self.assertEqual(status, 404)

    # -- viewer-blocked mutations over HTTP ------------------------------
    def test_viewer_blocked_mutations(self):
        self.login("sample.viewer")
        csrf = self.cookies["unit_csrf"]
        status, _, _ = self.post_multipart(
            "/docs/upload", {"csrf": csrf, "description": "x"},
            "file", "x.txt", b"hello", "text/plain")
        self.assertEqual(status, 403)
        status, _, _ = self.post_form("/event/delete", {
            "csrf": csrf, "event_id": "1"})
        self.assertEqual(status, 403)
        status, _, _ = self.post_form("/settings/sp/map", {
            "csrf": csrf, "library_id": "d1", "library_name": "Docs",
            "domain": "documents", "status": "mapped"})
        self.assertEqual(status, 403)

    # -- S8 logout is POST-only ------------------------------------------
    def test_logout_requires_post(self):
        self.login()
        status, _, body = self.get("/logout")
        self.assertEqual(status, 200)
        self.assertIn(b"Log out", body)
        # A mere GET did not log us out.
        status, _, body = self.get("/")
        self.assertIn(b"Commander dashboard", body)
        # POST without CSRF is refused.
        status, _, _ = self.post_form("/logout", {})
        self.assertEqual(status, 403)
        # POST with CSRF logs out.
        status, headers, _ = self.post_form(
            "/logout", {"csrf": self.cookies["unit_csrf"]})
        self.assertEqual(status, 302)
        self.assertIn("unit_session=;", headers.get("Set-Cookie", ""))


if __name__ == "__main__":
    unittest.main()
