"""Dashboard tests: built-in-only counts, SharePoint merge, graceful
degradation when SharePoint is unconfigured or errors."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import db
import handlers


class FakeApp:
    def __init__(self, conn, sp=None, pbi=None):
        self.conn = conn
        self.sp = sp
        self.pbi = pbi
        self.data_dir = ""
        self.upload_dir = ""
        self.secret = b"test"


class FakeSP:
    def __init__(self, taskers=None, docs=None, fail=False):
        self._taskers = taskers or []
        self._docs = docs or []
        self._fail = fail

        class Cfg:
            task_list_id = "list-1"
        self.config = Cfg()

    def list_taskers(self):
        if self._fail:
            raise RuntimeError("Graph is down")
        return self._taskers

    def list_items(self):
        if self._fail:
            raise RuntimeError("Graph is down")
        return self._docs


def make_ctx(app, role="admin"):
    user = {"username": "jeremy.davis", "display_name": "Jeremy Davis",
            "role": role, "source": "dev", "csrf": "x"}
    return handlers.Ctx(app, user, {}, {}, {}, {"unit_csrf": "x"}, "GET")


class DashboardCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.init_db(self.tmp.name)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_builtin_only_renders_correct_counts(self):
        ctx = make_ctx(FakeApp(self.conn))
        resp = handlers.home(ctx)
        self.assertEqual(resp.status, 200)
        html = resp.body.decode("utf-8")
        # Seed: 6 people, 1 unaccounted -> 5 accounted.
        self.assertIn("5 <small>accounted</small>", html)
        self.assertIn("1 unaccounted", html)
        # Seed taskings: 2 open, 0 overdue, 0 due soon (due 2027).
        self.assertIn("2 <small>open</small>", html)
        self.assertIn("0 overdue", html)
        # Readiness card present with the documented formula numbers.
        self.assertIn("Readiness", html)
        self.assertIn("83.3%", html)  # accounted
        # Vehicles + equipment cards have real built-in data.
        self.assertIn("Vehicles", html)
        self.assertIn("Equipment", html)
        self.assertIn("SAMPLE-01", html)
        # SharePoint + Power BI slots show not connected, nothing breaks.
        self.assertIn("SharePoint taskers: not connected", html)
        self.assertIn("Power BI: <strong>not connected</strong>", html)
        self.assertIn("SharePoint documents: not connected", html)

    def test_sharepoint_mocked_merges_counts(self):
        sp = FakeSP(
            taskers=[
                {"title": "SP overdue", "owner": "Jane", "due_date": "2026-11-01",
                 "done": False, "source": "sharepoint", "event": ""},
                {"title": "SP done", "owner": "John", "due_date": "2026-11-01",
                 "done": True, "source": "sharepoint", "event": ""},
            ],
            docs=[{"id": "d1", "name": "sp-doc.pdf"}])
        ctx = make_ctx(FakeApp(self.conn, sp=sp))
        resp = handlers.home(ctx)
        html = resp.body.decode("utf-8")
        # Built-in 2 open + SP 1 open = 3 open; SP 1 overdue; SP 1 done.
        self.assertIn("3 <small>open</small>", html)
        self.assertIn("1 overdue", html)
        self.assertIn("1 done", html)
        self.assertIn("SP overdue", html)
        self.assertIn("sharepoint", html)
        self.assertIn("SharePoint: 1 open, 0 due soon, 1 overdue, 1 done.",
                      html)
        self.assertIn("SharePoint documents: 1 files", html)

    def test_sharepoint_error_degrades_gracefully(self):
        sp = FakeSP(fail=True)
        ctx = make_ctx(FakeApp(self.conn, sp=sp))
        resp = handlers.home(ctx)
        self.assertEqual(resp.status, 200)
        html = resp.body.decode("utf-8")
        # Built-in numbers intact.
        self.assertIn("5 <small>accounted</small>", html)
        self.assertIn("2 <small>open</small>", html)
        # SharePoint slots marked unavailable, not a crash.
        self.assertIn("SharePoint taskers: unavailable", html)
        self.assertIn("SharePoint documents: unavailable", html)

    def test_many_overdue_items_do_not_hide_future_items(self):
        # Re-review nit: the old code prepended the overdue rows and
        # then truncated the WHOLE "Big things coming up" list to 8,
        # so with 9+ overdue items no future item showed at all.
        # Overdue and future rows are now capped separately (8 each),
        # with an overflow count pointing at the calendar.
        from datetime import date, timedelta
        today = date.today()
        past = (today - timedelta(days=30)).isoformat()
        soon = (today + timedelta(days=10)).isoformat()
        ev, _ = db.add_event(self.conn, "admin", "Overdue host",
                             "", soon, "")
        for i in range(9):
            db.add_tasking(self.conn, "admin", ev,
                           "Overdue tasker %d" % i, None, past)
        db.add_event(self.conn, "admin", "Future FTX — must still show",
                     "", soon, "")
        ctx = make_ctx(FakeApp(self.conn))
        resp = handlers.home(ctx)
        html = resp.body.decode("utf-8")
        # The future event survives 9 overdue rows.
        self.assertIn("Future FTX", html)
        # And the cap is visible, not silent.
        self.assertIn("1 more overdue", html)
        self.assertIn("see the calendar", html)

    def test_sharepoint_no_task_list_shows_not_connected(self):
        class Cfg:
            task_list_id = None
        sp = FakeSP()
        sp.config = Cfg()
        ctx = make_ctx(FakeApp(self.conn, sp=sp))
        resp = handlers.home(ctx)
        html = resp.body.decode("utf-8")
        self.assertIn("not connected (no task list configured)", html)


if __name__ == "__main__":
    unittest.main()
