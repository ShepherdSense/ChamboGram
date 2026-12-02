"""Tests for the ChamboGram rename + badge icon.

Covers: the icon file is a real PNG of the themed 18 ASOG emblem,
served correctly as favicon and header mark (and /favicon.ico);
unknown static paths stay 404 (no path traversal through the
allowlist); pages brand themselves ChamboGram, with the unit's
"18 ASOG Unit Hub" line only as a subtitle; no file in the repo
still uses the old app name as its name.
"""
import http.client
import os
import struct
import sys
import tempfile
import threading
import unittest
import zlib
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as app_module
import db

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ICON = os.path.join(BASE, "static", "chambogram-icon.png")


def read_png_size(path):
    with open(path, "rb") as fh:
        data = fh.read(33)
    assert data[:8] == b"\x89PNG\r\n\x1a\n", "not a PNG"
    width, height = struct.unpack(">II", data[16:24])
    return width, height, data


class IconFileCase(unittest.TestCase):
    def test_icon_exists_and_is_square_png(self):
        self.assertTrue(os.path.isfile(ICON), "static/chambogram-icon.png missing")
        width, height, _ = read_png_size(ICON)
        self.assertEqual(width, height)
        self.assertGreaterEqual(width, 512)

    def test_icon_is_the_pinned_file(self):
        # The icon is PINNED by the coordinator (Dec 2): the themed
        # 18 ASOG badge at 1600x1600, RGB (no alpha channel — the
        # rounded tile is baked into the image). If this md5 ever
        # changes, the shipped icon changed: update the pin
        # deliberately, never silently.
        with open(ICON, "rb") as fh:
            raw = fh.read()
        self.assertGreater(len(raw), 1_000_000)
        # PNG colour type 2 (RGB) at byte 25 of the IHDR chunk.
        self.assertEqual(raw[25], 2, "pinned icon should be RGB")
        import hashlib
        self.assertEqual(
            hashlib.md5(raw).hexdigest(),
            "08fdeaf6fa0bc22b27dcbd2ce3eb7a92",
            "pinned icon bytes changed")

    def test_icon_png_chunks_crc_ok(self):
        with open(ICON, "rb") as fh:
            raw = fh.read()
        pos = 8
        while pos < len(raw):
            length = struct.unpack(">I", raw[pos:pos + 4])[0]
            ctype = raw[pos + 4:pos + 8]
            chunk = raw[pos + 8:pos + 8 + length]
            crc_stored = struct.unpack(">I", raw[pos + 8 + length:pos + 12 + length])[0]
            crc_calc = zlib.crc32(ctype + chunk) & 0xFFFFFFFF
            self.assertEqual(crc_stored, crc_calc, "bad CRC in %s chunk" % ctype)
            pos += 12 + length


class IconHttpCase(unittest.TestCase):
    """Boots the real server and checks the icon + branding over HTTP."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls._saved = {k: os.environ.get(k) for k in
                      ("UNIT_AUTH_MODE", "UNIT_DEV_LOGIN", "UNIT_SECRET")}
        os.environ["UNIT_AUTH_MODE"] = "password"
        os.environ.pop("UNIT_DEV_LOGIN", None)
        os.environ["UNIT_SECRET"] = "branding-http-test-secret"
        cls.state = app_module.AppState(cls.tmp.name)
        db.set_password(cls.state.conn, "system", "jeremy.davis",
                        "correct-horse-1")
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

    def test_icon_served_as_png(self):
        status, hdrs, body = self.get("/static/chambogram-icon.png")
        self.assertEqual(status, 200)
        self.assertIn("image/png", hdrs.get("Content-Type", ""))
        self.assertEqual(body[:8], b"\x89PNG\r\n\x1a\n")
        self.assertGreater(len(body), 50_000)

    def test_favicon_serves_the_icon(self):
        status, hdrs, body = self.get("/favicon.ico")
        self.assertEqual(status, 200)
        self.assertIn("image/png", hdrs.get("Content-Type", ""))
        self.assertEqual(body[:8], b"\x89PNG\r\n\x1a\n")

    def test_unknown_static_path_is_404(self):
        for path in ("/static/app.py", "/static/../app.py",
                     "/static/%2e%2e/app.py", "/static/secret.txt"):
            status, _, _ = self.get(path)
            self.assertEqual(status, 404, path)

    def test_stylesheet_still_served(self):
        status, hdrs, body = self.get("/static/style.css")
        self.assertEqual(status, 200)
        self.assertIn("text/css", hdrs.get("Content-Type", ""))
        self.assertIn(b"ChamboGram", body)

    def test_pages_carry_the_brand_and_icon(self):
        status, _, body = self.get("/login")
        self.assertEqual(status, 200)
        self.assertIn(b"ChamboGram", body)
        self.assertIn(b"chambogram-icon.png", body)
        self.assertIn(b'<span class="brand-chambo">Chambo</span>', body)
        self.assertIn(b'<span class="brand-gram">Gram</span>', body)
        self.assertNotIn(b"18 ASOG Unit Hub", body)  # subtitle removed
        self.assertIn(b"<title>Sign in \xe2\x80\x94 ChamboGram</title>", body)
        self.assertNotIn(b"Sign in to Unit Hub", body)
        self.assertNotIn(b"UnitHub/1.0", body)


class RenameCompletenessCase(unittest.TestCase):
    """No repo file still uses the old app name (subtitle uses of
    the "18 ASOG ..." line are allowed and listed, not asserted on)."""

    def test_no_old_app_name_in_repo_text(self):
        offenders = []
        exts = (".py", ".md", ".html", ".css", ".sh", ".bat", ".json")
        # This file itself is skipped: it legitimately mentions the
        # old strings in its own negative assertions and checker.
        self_file = os.path.abspath(__file__)
        for dirpath, dirnames, files in os.walk(BASE):
            dirnames[:] = [d for d in dirnames
                           if d not in (".git", "__pycache__")]
            for name in files:
                if not name.endswith(exts):
                    continue
                path = os.path.join(dirpath, name)
                if os.path.abspath(path) == self_file:
                    continue
                with open(path, encoding="utf-8", errors="strict") as fh:
                    for lineno, line in enumerate(fh, start=1):
                        stripped = line.replace("18 ASOG Unit Hub", "")
                        if ("Unit Hub" in stripped or "UnitHub" in stripped
                                or "unithub" in stripped.lower()):
                            offenders.append("%s:%d: %s" %
                                             (path, lineno, line.strip()))
        self.assertEqual(offenders, [])


if __name__ == "__main__":
    unittest.main()
