"""Tests for the PyInstaller onefile path fix (GitHub distribution).

In a onefile build, __file__ lives in the temp extraction dir, which is
deleted when the app exits. The database, uploads, session secret, and
the SharePoint/Power BI config files must therefore resolve next to the
exe when frozen, while static files and templates stay in the bundle.
These tests simulate frozen mode by setting sys.frozen/sys.executable
and reloading the modules — no real PyInstaller build is needed.
"""
import importlib
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as app_module
import powerbi
import sharepoint

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAKE_EXE = os.path.join(os.sep, "tmp", "fakebin", "chambogram.exe")


class FrozenPathsCase(unittest.TestCase):
    def setUp(self):
        self._saved_frozen = getattr(sys, "frozen", None)
        self._had_frozen = hasattr(sys, "frozen")
        self._saved_executable = sys.executable

    def tearDown(self):
        if self._had_frozen:
            sys.frozen = self._saved_frozen
        elif hasattr(sys, "frozen"):
            delattr(sys, "frozen")
        sys.executable = self._saved_executable
        # Restore the unfrozen paths for any test that runs after us.
        importlib.reload(sharepoint)
        importlib.reload(powerbi)
        importlib.reload(app_module)

    def _freeze(self):
        sys.frozen = True
        sys.executable = FAKE_EXE
        importlib.reload(sharepoint)
        importlib.reload(powerbi)
        importlib.reload(app_module)

    def test_unfrozen_data_dir_is_next_to_source(self):
        self.assertEqual(app_module.DEFAULT_DATA_DIR,
                         os.path.join(BASE, "data"))
        self.assertEqual(sharepoint.CONFIG_PATH,
                         os.path.join(BASE, "config", "sharepoint.json"))
        self.assertEqual(powerbi.CONFIG_PATH,
                         os.path.join(BASE, "config", "powerbi.json"))

    def test_frozen_data_dir_is_next_to_exe(self):
        self._freeze()
        self.assertEqual(app_module.DEFAULT_DATA_DIR,
                         os.path.join(os.sep, "tmp", "fakebin", "data"))

    def test_frozen_config_paths_are_next_to_exe(self):
        self._freeze()
        self.assertEqual(sharepoint.CONFIG_PATH,
                         os.path.join(os.sep, "tmp", "fakebin",
                                      "config", "sharepoint.json"))
        self.assertEqual(sharepoint.EXAMPLE_CONFIG_PATH,
                         os.path.join(os.sep, "tmp", "fakebin",
                                      "config", "sharepoint.example.json"))
        self.assertEqual(powerbi.CONFIG_PATH,
                         os.path.join(os.sep, "tmp", "fakebin",
                                      "config", "powerbi.json"))

    def test_frozen_static_and_templates_stay_in_bundle(self):
        # Static files and templates are bundled data: they must keep
        # resolving under BASE_DIR (the extraction dir at runtime),
        # not move next to the exe. NOTE: under this fake freeze
        # __file__ still points at the repo, so this test only guards
        # against a future code change that would move them — the
        # real proof that static/templates resolve inside a onefile
        # build is the live PyInstaller smoke (Linux binary serving
        # /static/* over HTTP), not this test.
        self._freeze()
        self.assertEqual(app_module.BASE_DIR, BASE)
        self.assertTrue(os.path.isfile(
            os.path.join(app_module.BASE_DIR, "static", "style.css")))


if __name__ == "__main__":
    unittest.main()
