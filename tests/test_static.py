"""Static test: served HTML/CSS must never reference an external URL.

Fails if any file under templates/ or static/ contains http://, https://,
or protocol-relative //cdn references. Docs (README/DEPLOY-NIPR.md) may
mention URLs, but served pages must be fully self-contained (no internet).
The connector modules (sharepoint.py, powerbi.py) hold the only external
API endpoints in the codebase, and they are contacted only when the
connector is configured — they are not served pages, so they are out of
scope for this test.

Binary assets (the ChamboGram icon PNG) are skipped: only text files
(.html/.css) are read here.
"""
import os
import re
import unittest

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXTERNAL = re.compile(r"https?://|//cdn|//fonts\.|//ajax\.")
TEXT_EXTS = (".html", ".css", ".js", ".svg")


class StaticCase(unittest.TestCase):
    def test_no_external_urls_in_served_files(self):
        offenders = []
        for sub in ("templates", "static"):
            root = os.path.join(BASE, sub)
            for dirpath, _, files in os.walk(root):
                for name in files:
                    if not name.endswith(TEXT_EXTS):
                        continue
                    path = os.path.join(dirpath, name)
                    with open(path, encoding="utf-8") as fh:
                        for lineno, line in enumerate(fh, start=1):
                            if EXTERNAL.search(line):
                                offenders.append("%s:%d: %s" %
                                                 (path, lineno, line.strip()))
        self.assertEqual(offenders, [])

    def test_no_external_script_or_link_tags(self):
        for sub in ("templates", "static"):
            root = os.path.join(BASE, sub)
            for dirpath, _, files in os.walk(root):
                for name in files:
                    if not name.endswith(TEXT_EXTS):
                        continue
                    path = os.path.join(dirpath, name)
                    with open(path, encoding="utf-8") as fh:
                        content = fh.read()
                    self.assertNotIn("<script src=", content, path)
                    self.assertNotIn("@import", content, path)


if __name__ == "__main__":
    unittest.main()
