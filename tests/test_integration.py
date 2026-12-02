"""Integration test: boots the real server on a temp port with a temp data
dir and exercises the main flows over HTTP (dev login only — CAC/proxy
path is not testable here by design)."""
import http.client
import os
import re
import sys
import tempfile
import threading
import unittest
import urllib.parse
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as app_module


class ServerCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        os.environ["UNIT_DEV_LOGIN"] = "1"
        os.environ["UNIT_SECRET"] = "integration-test-secret"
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
        # Fresh (empty) cookie jar per test: no session leaks between tests.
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
        # http.client collapses multiple Set-Cookie headers; use getheaders.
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

    # -- flows ----------------------------------------------------------
    def test_full_flow(self):
        # 1. Anonymous home shows the not-signed-in page.
        status, _, body = self.get("/")
        self.assertEqual(status, 200)
        self.assertIn(b"Not signed in", body)

        # 2. Dev login as the seed admin.
        self.login()

        # 3. Dashboard renders with all cards.
        status, _, body = self.get("/")
        self.assertEqual(status, 200)
        for marker in (b"Commander dashboard", b"Readiness", b"Accountability",
                       b"Taskers", b"Vehicles", b"Equipment",
                       b"Recent documents", b"Power BI"):
            self.assertIn(marker, body)

        # 4. Muster: change Sam Sample (id 6) from UNACCOUNTED to PRESENT.
        status, _, body = self.get("/muster")
        self.assertEqual(status, 200)
        self.assertIn(b"Sam Sample", body)
        status, _, _ = self.post_form("/muster/set", {
            "csrf": self.cookies["unit_csrf"], "person_id": "6",
            "status": "PRESENT"})
        self.assertEqual(status, 302)
        status, _, body = self.get("/muster")
        self.assertIn(b"0 unaccounted", body)

        # 5. Create an event + a tasking.
        status, _, _ = self.post_form("/event/add", {
            "csrf": self.cookies["unit_csrf"], "title": "Integration Event",
            "description": "created by the integration test",
            "event_date": "2027-06-01", "location": "Hangar"})
        self.assertEqual(status, 302)
        status, _, body = self.get("/events")
        self.assertIn(b"Integration Event", body)
        match = re.search(rb'/event\?id=(\d+)">Integration Event', body)
        self.assertIsNotNone(match)
        event_id = match.group(1).decode()
        status, _, _ = self.post_form("/event/tasking/add", {
            "csrf": self.cookies["unit_csrf"], "event_id": event_id,
            "title": "Integration tasking", "owner_id": "1",
            "due_date": "2027-05-01"})
        self.assertEqual(status, 302)
        status, _, body = self.get("/event?id=" + event_id)
        self.assertIn(b"Integration tasking", body)

        # 6. Upload a small file to the document library, then download it.
        payload = b"hello integration test"
        status, _, _ = self.post_multipart(
            "/docs/upload", {"csrf": self.cookies["unit_csrf"],
                             "description": "integration doc"},
            "file", "hello.txt", payload, "text/plain")
        self.assertEqual(status, 302)
        status, _, body = self.get("/docs?q=integration")
        self.assertEqual(status, 200)
        self.assertIn(b"hello.txt", body)
        match = re.search(rb"/download\?id=(\d+)", body)
        self.assertIsNotNone(match)
        upload_id = match.group(1).decode()
        status, _, data = self.get("/download?id=" + upload_id)
        self.assertEqual(status, 200)
        self.assertEqual(data, payload)

        # 7. Vehicles + equipment pages work.
        status, _, _ = self.post_form("/vehicles/add", {
            "csrf": self.cookies["unit_csrf"], "identifier": "INT-1",
            "vtype": "HMMWV", "status": "available", "assignee_id": "",
            "notes": ""})
        self.assertEqual(status, 302)
        status, _, body = self.get("/vehicles")
        self.assertIn(b"INT-1", body)
        status, _, _ = self.post_form("/equipment/add", {
            "csrf": self.cookies["unit_csrf"], "item": "Integration radio",
            "quantity": "2", "status": "available", "location": "Shop"})
        self.assertEqual(status, 302)
        status, _, body = self.get("/equipment")
        self.assertIn(b"Integration radio", body)

        # 8. Audit log shows the changes.
        status, _, body = self.get("/audit")
        self.assertEqual(status, 200)
        for marker in (b"person.status", b"event.add", b"tasking.add",
                       b"upload.add", b"vehicle.add", b"equipment.add"):
            self.assertIn(marker, body)

    def test_admin_handover_over_http(self):
        self.login()
        csrf = self.cookies["unit_csrf"]
        # Add a second admin.
        status, _, _ = self.post_form("/admin/users/add", {
            "csrf": csrf, "username": "jane.admin",
            "display_name": "Jane Admin", "role": "admin"})
        self.assertEqual(status, 302)
        # Log in AS the new admin, then remove the original admin
        # (handover). Must succeed — the app stays administrable.
        self.cookies.pop("unit_session", None)
        self.login("jane.admin")
        status, headers, _ = self.post_form("/admin/users/remove", {
            "csrf": self.cookies["unit_csrf"], "username": "jeremy.davis"})
        self.assertEqual(status, 302)
        self.assertNotIn("last%20admin", headers.get("Location", ""))
        # Admin pages still work under the new admin.
        status, _, body = self.get("/admin/users")
        self.assertEqual(status, 200)
        self.assertIn(b"Jane Admin", body)
        self.assertNotIn(b"jeremy.davis", body)
        # Last-admin guard over HTTP: demoting the only admin is refused.
        status, headers, _ = self.post_form("/admin/users/role", {
            "csrf": self.cookies["unit_csrf"], "username": "jane.admin",
            "role": "viewer"})
        self.assertEqual(status, 302)
        self.assertIn("last%20admin", headers.get("Location", ""))
        status, _, body = self.get("/admin/users")
        self.assertIn(b"Jane Admin", body)
        # Restore the seed admin for other tests.
        self.post_form("/admin/users/add", {
            "csrf": self.cookies["unit_csrf"], "username": "jeremy.davis",
            "display_name": "Jeremy Davis", "role": "admin"})


if __name__ == "__main__":
    unittest.main()
