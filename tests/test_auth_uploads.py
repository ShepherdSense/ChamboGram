"""Unit tests: upload validation, safe filenames, auth sessions, role checks."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import auth
import db
import handlers
import uploads as up


class UploadValidationCase(unittest.TestCase):
    def test_allowed_types(self):
        for ext in ("pdf", "png", "jpg", "jpeg", "gif", "txt", "docx",
                    "xlsx", "pptx", "csv"):
            ok, err = up.validate_upload("file." + ext, 100)
            self.assertTrue(ok, ext)

    def test_rejected_types(self):
        for name in ("run.exe", "script.bat", "page.html", "code.py",
                     "archive.zip", "evil.sh", "file", "file.PDF.exe"):
            ok, err = up.validate_upload(name, 100)
            self.assertFalse(ok, name)

    def test_size_limits(self):
        ok, _ = up.validate_upload("a.pdf", 10 * 1024 * 1024)
        self.assertTrue(ok)
        ok, err = up.validate_upload("a.pdf", 10 * 1024 * 1024 + 1)
        self.assertFalse(ok)
        self.assertIn("too large", err)
        ok, _ = up.validate_upload("a.pdf", 0)
        self.assertFalse(ok)

    def test_safe_filename(self):
        self.assertEqual(up.safe_filename("../../etc/passwd"), "passwd")
        self.assertEqual(up.safe_filename("my file (1).pdf"), "my_file_1_.pdf")
        self.assertEqual(up.safe_filename(""), "file")

    def test_store_upload_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            stored = up.store_upload(tmp, 7, "report.pdf", b"%PDF-1.4")
            self.assertTrue(stored.startswith("7_"))
            with open(os.path.join(tmp, stored), "rb") as fh:
                self.assertEqual(fh.read(), b"%PDF-1.4")


class AuthCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.secret = auth.load_secret(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_session_roundtrip(self):
        value = auth.make_session(self.secret, "jeremy.davis", "admin",
                                  "Jeremy Davis")
        payload = auth.parse_session(self.secret, value)
        self.assertIsNotNone(payload)
        self.assertEqual(payload["u"], "jeremy.davis")
        self.assertEqual(payload["r"], "admin")

    def test_session_tamper_rejected(self):
        value = auth.make_session(self.secret, "jeremy.davis", "admin")
        tampered = value[:-2] + ("AA" if value[-2:] != "AA" else "BB")
        self.assertIsNone(auth.parse_session(self.secret, tampered))

    def test_session_wrong_secret_rejected(self):
        value = auth.make_session(self.secret, "jeremy.davis", "admin")
        self.assertIsNone(auth.parse_session(b"other-secret", value))

    def test_session_bad_role_rejected(self):
        value = auth.make_session(self.secret, "mallory", "superuser")
        self.assertIsNone(auth.parse_session(self.secret, value))

    def test_secret_persists_in_data_dir(self):
        secret2 = auth.load_secret(self.tmp.name)
        self.assertEqual(secret2, self.secret)


class FakeHandler:
    """Minimal stand-in for BaseHTTPRequestHandler for get_current_user."""
    def __init__(self, headers):
        self.headers = headers


class RoleEnforcementCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.init_db(self.tmp.name)
        self.secret = auth.load_secret(self.tmp.name)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def _ctx(self, role):
        class App:
            pass
        app = App()
        app.conn = self.conn
        app.sp = None
        app.pbi = None
        user = {"username": "test.%s" % role, "display_name": "Test",
                "role": role, "source": "dev", "csrf": "x"}
        return handlers.Ctx(app, user, {}, {}, {}, {"unit_csrf": "x"}, "POST")

    def test_viewer_blocked_from_mutations(self):
        ctx = self._ctx("viewer")
        ctx.fields = {"csrf": "x", "person_id": "6", "status": "PRESENT"}
        resp = handlers.muster_set(ctx)
        self.assertEqual(resp.status, 403)
        # Status must be unchanged (seed: person 6 is UNACCOUNTED).
        self.assertEqual(db.get_person(self.conn, 6)["status"], "UNACCOUNTED")

    def test_editor_can_muster_but_not_admin_pages(self):
        ctx = self._ctx("editor")
        ctx.fields = {"csrf": "x", "person_id": "6", "status": "PRESENT"}
        resp = handlers.muster_set(ctx)
        self.assertEqual(resp.status, 302)
        self.assertEqual(db.get_person(self.conn, 6)["status"], "PRESENT")
        resp = handlers.admin_users(self._ctx("editor"))
        self.assertEqual(resp.status, 403)

    def test_admin_can_open_admin_pages(self):
        resp = handlers.admin_users(self._ctx("admin"))
        self.assertEqual(resp.status, 200)
        self.assertIn(b"Users", resp.body)

    def test_anonymous_blocked(self):
        class App:
            pass
        app = App()
        app.conn = self.conn
        app.sp = None
        app.pbi = None
        ctx = handlers.Ctx(app, None, {}, {}, {}, {}, "GET")
        resp = handlers.home(ctx)
        self.assertEqual(resp.status, 200)
        self.assertIn(b"Not signed in", resp.body)

    def test_proxy_header_user_resolution(self):
        conn = self.conn
        handler = FakeHandler({"X-Remote-User": "jeremy.davis"})
        user = auth.get_current_user(handler, conn, self.secret)
        self.assertEqual(user["role"], "admin")
        self.assertEqual(user["source"], "proxy")
        handler = FakeHandler({"X-Remote-User": "unknown.person"})
        user = auth.get_current_user(handler, conn, self.secret)
        self.assertEqual(user["role"], "viewer")


if __name__ == "__main__":
    unittest.main()
