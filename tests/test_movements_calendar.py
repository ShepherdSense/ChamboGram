"""Tests for in/out-processing + TDY movements and the calendar page.

Movements: submitting the form updates the person's accountability
status (existing statuses only), validates dates, writes audit rows,
and flags overdue returns on the muster view and dashboard.
Calendar: a view over db.calendar_items — events, movement ranges,
and open tasker due dates appear on the right days, with overdue
taskers flagged. The dashboard's coming-up card draws from the same
calendar data.
"""
import http.client
import os
import sys
import tempfile
import threading
import unittest
import urllib.parse
from datetime import date as _date, timedelta as _td
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as app_module
import db
import handlers


def make_ctx(conn, role="admin", fields=None, query=None, method="POST"):
    class App:
        pass
    app = App()
    app.conn = conn
    app.sp = None
    app.pbi = None
    app.sp_error = None
    app.pbi_error = None
    app.data_dir = ""
    app.upload_dir = ""
    app.secret = b"test-secret"
    user = {"username": "test.%s" % role, "display_name": "Test",
            "role": role, "source": "dev", "csrf": "x"}
    return handlers.Ctx(app, user, query or {}, fields or {},
                        {}, {"unit_csrf": "x"}, method)


class MovementCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.init_db(self.tmp.name)
        self.today = _date.today()
        self.today_s = self.today.isoformat()

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def _move(self, person_id=6, mtype="tdy", departed="__today__",
              return_date="", **kw):
        if departed == "__today__":
            departed = self.today_s
        return db.add_movement(
            self.conn, "admin", person_id, mtype, departed, return_date,
            kw.get("gov", False), kw.get("reachable", False),
            kw.get("contact", ""), kw.get("destination", ""),
            kw.get("notes", ""))

    def test_status_mapping_all_four_types(self):
        # Seed person 6 (Sam Sample) starts UNACCOUNTED.
        cases = (("in", "PRESENT"), ("out", "ACCOUNTED-ELSEWHERE"),
                 ("tdy", "TDY"), ("leave", "ON LEAVE"))
        for mtype, status in cases:
            mid, msg = self._move(mtype=mtype)
            self.assertIsNotNone(mid, msg)
            self.assertEqual(db.get_person(self.conn, 6)["status"], status)
            self.assertIn(db.STATUS_LABELS[status], msg)

    def test_movement_row_and_audit(self):
        mid, _ = self._move(mtype="tdy", return_date="2026-12-20",
                            gov=True, reachable=True,
                            contact="555-0100",
                            destination="Fort Bragg, NC",
                            notes="Range week")
        row = self.conn.execute(
            "SELECT * FROM movements WHERE id = ?", (mid,)).fetchone()
        self.assertEqual(row["mtype"], "tdy")
        self.assertEqual(row["return_date"], "2026-12-20")
        self.assertEqual(row["gov"], 1)
        self.assertEqual(row["reachable"], 1)
        self.assertEqual(row["contact"], "555-0100")
        self.assertEqual(row["destination"], "Fort Bragg, NC")
        actions = [a["action"] for a in db.list_audit(self.conn)]
        self.assertIn("movement.add", actions)
        self.assertIn("person.status", actions)

    def test_validation_rejects_bad_input_without_changing_status(self):
        before = db.get_person(self.conn, 6)["status"]
        cases = [
            dict(mtype="vacation"),                       # unknown type
            dict(departed=""),                            # missing departed
            dict(departed="2026-13-40"),                  # not a real date
            dict(departed="2026-02-30"),                  # not a real date
            dict(departed="2026-12-10", return_date="2026-12-09"),
            dict(departed="2026-12-10", return_date="not-a-date"),
            dict(person_id=99999),                        # unknown person
        ]
        for kwargs in cases:
            mid, msg = self._move(**kwargs)
            self.assertIsNone(mid, kwargs)
            self.assertTrue(msg)
        self.assertEqual(db.get_person(self.conn, 6)["status"], before)
        self.assertEqual(len(db.list_movements(self.conn, 6)), 0)

    def test_return_date_equal_to_departed_is_allowed(self):
        mid, _ = self._move(departed="2026-12-10", return_date="2026-12-10")
        self.assertIsNotNone(mid)

    def test_return_date_optional(self):
        mid, _ = self._move(mtype="out", return_date="")
        self.assertIsNotNone(mid)
        self.assertEqual(db.get_person(self.conn, 6)["status"],
                         "ACCOUNTED-ELSEWHERE")

    def test_latest_movement_and_history_order(self):
        self._move(mtype="leave", departed="2026-11-01",
                   return_date="2026-11-05")
        self._move(mtype="tdy", departed="2026-12-02",
                   return_date="2026-12-20")
        rows = db.list_movements(self.conn, 6)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["mtype"], "tdy")  # newest first
        self.assertEqual(db.latest_movement(self.conn, 6)["mtype"], "tdy")

    def test_overdue_returns(self):
        # Due back yesterday: overdue.
        self._move(person_id=6, mtype="tdy",
                   departed=(self.today - _td(days=5)).isoformat(),
                   return_date=(self.today - _td(days=1)).isoformat())
        # Due back tomorrow: not overdue.
        self._move(person_id=5, mtype="leave",
                   departed=self.today_s,
                   return_date=(self.today + _td(days=1)).isoformat())
        # No return date: never overdue.
        self._move(person_id=4, mtype="out",
                   departed=self.today_s, return_date="")
        overdue = db.overdue_returns(self.conn, self.today_s)
        self.assertEqual(len(overdue), 1)
        self.assertEqual(overdue[0][0]["id"], 6)
        # An in-processing (PRESENT) whose trip ended yesterday is back:
        # not overdue, not in the away list at all.
        self._move(person_id=6, mtype="in",
                   departed=(self.today - _td(days=5)).isoformat(),
                   return_date=(self.today - _td(days=1)).isoformat())
        self.assertEqual(db.overdue_returns(self.conn, self.today_s), [])

    def test_people_out_includes_hand_set_status_without_movement(self):
        db.set_status(self.conn, "admin", 6, "TDY")
        out = db.people_out(self.conn, self.today_s)
        # Seed already has 3 people away (ON LEAVE / TDY /
        # ACCOUNTED-ELSEWHERE); person 6 joins them, with no movement.
        mine = [entry for entry in out if entry[0]["id"] == 6]
        self.assertEqual(len(mine), 1)
        person, movement, overdue = mine[0]
        self.assertEqual(person["id"], 6)
        self.assertIsNone(movement)
        self.assertFalse(overdue)


class CalendarDataCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.init_db(self.tmp.name)
        self.today = _date.today()
        self.today_s = self.today.isoformat()

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def _items(self, start, end):
        return db.calendar_items(self.conn, start, end, self.today_s)

    def test_event_appears_on_its_day(self):
        items = self._items("2027-03-01", "2027-03-31")
        ev = [i for i in items if i["kind"] == "event"]
        self.assertEqual(len(ev), 1)
        self.assertEqual(ev[0]["title"], "Sample Dining-Out")
        self.assertEqual(ev[0]["date"], "2027-03-15")
        self.assertEqual(ev[0]["url"], "/event?id=1")

    def test_movement_range_spans_each_day(self):
        db.add_movement(self.conn, "admin", 6, "tdy", "2026-12-10",
                        "2026-12-12", False, False, "", "Fort Bragg", "")
        items = self._items("2026-12-01", "2026-12-31")
        mv = [i for i in items if i["kind"] == "movement"]
        self.assertEqual(len(mv), 1)
        self.assertEqual(mv[0]["date"], "2026-12-10")
        self.assertEqual(mv[0]["end_date"], "2026-12-12")
        self.assertEqual(mv[0]["url"], "/person?id=6")

    def test_movement_without_return_is_a_single_day(self):
        db.add_movement(self.conn, "admin", 6, "out", "2026-12-10", "",
                        False, False, "", "", "")
        items = self._items("2026-12-01", "2026-12-31")
        mv = [i for i in items if i["kind"] == "movement"]
        self.assertEqual(mv[0]["date"], "2026-12-10")
        self.assertEqual(mv[0]["end_date"], "2026-12-10")

    def test_in_processing_is_a_single_day_not_a_range(self):
        # Regression (reviewer S3): an in-processing with a return
        # date written on the form used to span departed→return as a
        # range ("Due back …"). An arrival is a single day.
        db.add_movement(self.conn, "admin", 6, "in", "2026-12-02",
                        "2026-12-05", False, False, "", "", "")
        items = self._items("2026-12-01", "2026-12-31")
        mv = [i for i in items if i["kind"] == "movement"]
        self.assertEqual(len(mv), 1)
        self.assertEqual(mv[0]["date"], "2026-12-02")
        self.assertEqual(mv[0]["end_date"], "2026-12-02")

    def test_marked_back_trip_stops_showing(self):
        # Regression (reviewer S4): a TDY range used to render even
        # after the person was marked back, showing the old trip on
        # future days. A trip filed in advance still shows.
        db.add_movement(
            self.conn, "admin", 6, "tdy",
            (self.today - _td(days=7)).isoformat(),
            (self.today + _td(days=18)).isoformat(),
            False, False, "", "Fort Bragg", "")
        self.assertEqual(len([i for i in
                              self._items("2026-12-01", "2026-12-31")
                              if i["kind"] == "movement"]), 1)
        db.set_status(self.conn, "admin", 6, "PRESENT")  # returned early
        self.assertEqual([i for i in
                          self._items("2026-12-01", "2026-12-31")
                          if i["kind"] == "movement"], [])
        # A trip filed in advance (departed date still ahead) renders
        # even while the person is PRESENT.
        db.add_movement(self.conn, "admin", 6, "tdy", "2027-01-05",
                        "2027-01-09", False, False, "", "", "")
        db.set_status(self.conn, "admin", 6, "PRESENT")
        items = self._items("2027-01-01", "2027-01-31")
        self.assertEqual(len([i for i in items
                              if i["kind"] == "movement"]), 1)

    def test_tasker_due_date_and_overdue_flag(self):
        eid, _ = db.add_event(self.conn, "admin", "E", "", "2027-01-01", "")
        db.add_tasking(self.conn, "admin", eid, "Overdue task",
                       None, (self.today - _td(days=2)).isoformat())
        db.add_tasking(self.conn, "admin", eid, "Future task",
                       None, (self.today + _td(days=3)).isoformat())
        tid, _ = db.add_tasking(self.conn, "admin", eid, "Done task",
                                None, (self.today - _td(days=1)).isoformat())
        db.toggle_tasking(self.conn, "admin", tid)
        items = self._items((self.today - _td(days=7)).isoformat(),
                            (self.today + _td(days=7)).isoformat())
        tk = {i["title"]: i for i in items if i["kind"] == "tasker"}
        self.assertIn("Overdue task (E)", tk)
        self.assertTrue(tk["Overdue task (E)"]["overdue"])
        self.assertIn("Future task (E)", tk)
        self.assertFalse(tk["Future task (E)"]["overdue"])
        self.assertNotIn("Done task (E)", tk)  # done: off the calendar
        self.assertEqual(tk["Overdue task (E)"]["url"],
                         "/event?id=%d" % eid)

    def test_items_outside_window_excluded_and_sorted(self):
        items = self._items("2027-03-01", "2027-03-31")
        self.assertTrue(all("2027-03-01" <= i["date"] <= "2027-03-31"
                            for i in items))
        dates = [i["date"] for i in items]
        self.assertEqual(dates, sorted(dates))


class MovementHandlerCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.init_db(self.tmp.name)
        self.today_s = _date.today().isoformat()

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def _post(self, role, fields):
        return handlers.person_movement(
            make_ctx(self.conn, role=role, fields=fields))

    def test_editor_submits_tdy_and_status_updates(self):
        resp = self._post("editor", {
            "csrf": "x", "person_id": "6", "mtype": "tdy",
            "departed_date": self.today_s,
            "return_date": "2027-01-10", "gov": "1", "reachable": "1",
            "contact": "555-0100", "destination": "Fort Bragg",
            "notes": ""})
        self.assertEqual(resp.status, 302)
        self.assertIn("/person?id=6", resp.headers["Location"])
        self.assertEqual(db.get_person(self.conn, 6)["status"], "TDY")
        self.assertEqual(len(db.list_movements(self.conn, 6)), 1)

    def test_viewer_blocked_cleanly(self):
        resp = self._post("viewer", {
            "csrf": "x", "person_id": "6", "mtype": "tdy",
            "departed_date": self.today_s, "return_date": ""})
        self.assertEqual(resp.status, 403)
        self.assertEqual(db.get_person(self.conn, 6)["status"],
                         "UNACCOUNTED")
        self.assertEqual(len(db.list_movements(self.conn, 6)), 0)

    def test_bad_dates_rejected_with_message_no_row(self):
        resp = self._post("editor", {
            "csrf": "x", "person_id": "6", "mtype": "tdy",
            "departed_date": "2026-12-10", "return_date": "2026-12-09"})
        self.assertEqual(resp.status, 302)
        self.assertIn("before", resp.headers["Location"])
        self.assertEqual(len(db.list_movements(self.conn, 6)), 0)
        self.assertEqual(db.get_person(self.conn, 6)["status"],
                         "UNACCOUNTED")

    def test_person_page_form_only_for_editors(self):
        ctx = make_ctx(self.conn, role="editor",
                       query={"id": ["6"]}, method="GET")
        resp = handlers.person(ctx)
        self.assertIn(b"Record movement", resp.body)
        self.assertIn(b"In / out-processing", resp.body)
        ctx = make_ctx(self.conn, role="viewer",
                       query={"id": ["6"]}, method="GET")
        resp = handlers.person(ctx)
        self.assertNotIn(b'action="/person/movement"', resp.body)
        # Viewers still see the history table (read-only info).
        self.assertIn(b"Movements (in / out-processing", resp.body)

    def test_muster_shows_due_back_and_overdue(self):
        db.add_movement(self.conn, "admin", 6, "tdy",
                        (_date.today() - _td(days=5)).isoformat(),
                        (_date.today() - _td(days=1)).isoformat(),
                        False, False, "", "Fort Bragg", "")
        db.add_movement(self.conn, "admin", 5, "leave",
                        self.today_s,
                        (_date.today() + _td(days=2)).isoformat(),
                        False, False, "", "", "")
        ctx = make_ctx(self.conn, role="viewer", method="GET")
        resp = handlers.muster(ctx)
        html = resp.body.decode("utf-8")
        self.assertIn("OVERDUE", html)
        self.assertIn("1 overdue return", html)
        self.assertIn("Due back", html)
        self.assertIn("Sam Sample", html)

    def test_dashboard_shows_overdue_and_coming_movement(self):
        db.add_movement(self.conn, "admin", 6, "tdy",
                        (_date.today() - _td(days=5)).isoformat(),
                        (_date.today() - _td(days=1)).isoformat(),
                        False, False, "", "Fort Bragg", "")
        db.add_movement(self.conn, "admin", 5, "leave",
                        self.today_s,
                        (_date.today() + _td(days=2)).isoformat(),
                        False, False, "", "", "")
        ctx = make_ctx(self.conn, role="admin", method="GET")
        resp = handlers.home(ctx)
        html = resp.body.decode("utf-8")
        self.assertIn("1 overdue return", html)
        self.assertIn("Sam Sample", html)
        # Coming-up card draws from the same calendar data: the leave
        # starting today shows up there.
        self.assertIn("Leave — Pat Sample", html)

    def test_dashboard_coming_up_includes_overdue_items(self):
        # Regression (reviewer S5): overdue taskers and movements
        # never appeared in the coming-up card (its window started
        # today), contradicting the README. They now lead the card,
        # flagged overdue.
        db.add_movement(self.conn, "admin", 6, "tdy",
                        (_date.today() - _td(days=5)).isoformat(),
                        (_date.today() - _td(days=1)).isoformat(),
                        False, False, "", "Fort Bragg", "")
        eid, _ = db.add_event(self.conn, "admin", "E", "", "2027-06-01", "")
        db.add_tasking(self.conn, "admin", eid, "Late task", None,
                       (_date.today() - _td(days=2)).isoformat())
        ctx = make_ctx(self.conn, role="admin", method="GET")
        resp = handlers.home(ctx)
        html = resp.body.decode("utf-8")
        # The coming-up card formats an overdue tasker as
        # "Late task (E)" — the taskers card shows the bare title.
        self.assertIn("Late task (E)", html)
        # Both overdue rows are flagged in the coming-up card.
        self.assertGreaterEqual(html.count("Overdue</strong>"), 2)


class CalendarHandlerCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.init_db(self.tmp.name)
        self.today = _date.today()

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def _get(self, query=None):
        ctx = make_ctx(self.conn, role="viewer", query=query or {},
                       method="GET")
        return handlers.calendar(ctx)

    def test_current_month_renders_with_nav(self):
        resp = self._get()
        self.assertEqual(resp.status, 200)
        html = resp.body.decode("utf-8")
        self.assertIn("<h1>Calendar</h1>", html)
        self.assertIn(self.today.strftime("%B"), html)
        self.assertIn("Sun</th><th>Mon", html)
        self.assertIn("Today</a>", html)

    def test_seed_event_on_its_day(self):
        resp = self._get({"year": ["2027"], "month": ["3"],
                          "day": ["2027-03-15"]})
        html = resp.body.decode("utf-8")
        self.assertIn("Sample Dining-Out", html)
        self.assertIn("/event?id=1", html)
        self.assertIn("Monday, March 15, 2027", html)

    def test_tdy_range_visible_on_each_day(self):
        db.add_movement(self.conn, "admin", 6, "tdy", "2027-03-10",
                        "2027-03-12", False, False, "", "Fort Bragg", "")
        for day in ("2027-03-10", "2027-03-11", "2027-03-12"):
            resp = self._get({"day": [day]})
            html = resp.body.decode("utf-8")
            self.assertIn("TDY — Sam Sample", html, day)
            self.assertIn("/person?id=6", html)
        resp = self._get({"day": ["2027-03-13"]})
        # The 13th itself has nothing — the grid still shows the range
        # on the 10th–12th, which is correct; only the day detail must
        # be empty.
        self.assertIn(b"Nothing on this day.", resp.body)

    def test_overdue_tasker_flagged_on_calendar(self):
        eid, _ = db.add_event(self.conn, "admin", "Cal Event", "",
                              "2027-06-01", "")
        db.add_tasking(self.conn, "admin", eid, "Late task", None,
                       (self.today - _td(days=2)).isoformat())
        resp = self._get({"day": [(self.today - _td(days=2)).isoformat()]})
        html = resp.body.decode("utf-8")
        self.assertIn("Late task", html)
        self.assertIn("Overdue", html)

    def test_invalid_params_fall_back_safely(self):
        for query in ({"year": ["banana"], "month": ["13"]},
                      {"year": ["1999"], "month": ["0"]},
                      {"day": ["not-a-date"]},
                      {"day": ["2027-02-30"]}):
            resp = self._get(query)
            self.assertEqual(resp.status, 200, query)
            self.assertIn(b"Calendar", resp.body)

    def test_day_links_select_that_day(self):
        resp = self._get({"year": ["2027"], "month": ["3"]})
        html = resp.body.decode("utf-8")
        self.assertIn("/calendar?day=2027-03-15", html)


class MovementCalendarHttpCase(unittest.TestCase):
    """Boots the real server (dev login) and drives the movement form
    plus the calendar end to end over HTTP."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls._saved = {k: os.environ.get(k) for k in
                      ("UNIT_AUTH_MODE", "UNIT_DEV_LOGIN", "UNIT_SECRET")}
        os.environ.pop("UNIT_AUTH_MODE", None)
        os.environ["UNIT_DEV_LOGIN"] = "1"
        os.environ["UNIT_SECRET"] = "movement-http-test-secret"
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

    def login(self, username="jeremy.davis"):
        status, _, _ = self.get("/login")
        self.assertEqual(status, 200)
        csrf = self.cookies.get("unit_csrf")
        self.assertTrue(csrf)
        status, _, _ = self.post_form("/login", {
            "csrf": csrf, "username": username, "role": "admin"})
        self.assertEqual(status, 302)
        self.assertIn("unit_session", self.cookies)

    def test_movement_form_roundtrip_over_http(self):
        self.login()
        csrf = self.cookies["unit_csrf"]
        today = _date.today()
        ret = (today + _td(days=10)).isoformat()
        status, _, body = self.get("/person?id=6")
        self.assertEqual(status, 200)
        self.assertIn(b"Record movement", body)
        status, _, _ = self.post_form("/person/movement", {
            "csrf": csrf, "person_id": "6", "mtype": "tdy",
            "departed_date": today.isoformat(), "return_date": ret,
            "gov": "1", "reachable": "1", "contact": "555-0100",
            "destination": "Fort Bragg", "notes": "Range week"})
        self.assertEqual(status, 302)
        status, _, body = self.get("/person?id=6")
        self.assertIn(b"TDY", body)
        self.assertIn(b"Fort Bragg", body)
        # Muster shows the due-back date; calendar shows the range.
        status, _, body = self.get("/muster")
        self.assertIn(("Due back %s" % ret).encode(), body)
        status, _, body = self.get("/calendar?day=%s" % ret)
        self.assertEqual(status, 200)
        self.assertIn(b"TDY", body)
        # Dashboard coming-up card lists it too (same calendar data).
        status, _, body = self.get("/")
        self.assertIn(b"TDY", body)


if __name__ == "__main__":
    unittest.main()
