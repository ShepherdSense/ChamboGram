"""Unit tests: roster/muster, CSV import, audit, events/taskings, documents,
admin handover + last-admin guard, vehicles/equipment, readiness, mappings."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import db


class DbCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.init_db(self.tmp.name)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    # -- muster ---------------------------------------------------------
    def test_status_transition_and_muster_counts(self):
        counts = db.muster_counts(self.conn)
        self.assertEqual(counts["TOTAL"], 6)
        self.assertEqual(counts["UNACCOUNTED"], 1)
        ok, msg = db.set_status(self.conn, "jeremy.davis", 6, "PRESENT")
        self.assertTrue(ok)
        counts = db.muster_counts(self.conn)
        self.assertEqual(counts["UNACCOUNTED"], 0)
        self.assertEqual(counts["PRESENT"], 3)
        ok, msg = db.set_status(self.conn, "jeremy.davis", 6, "BOGUS")
        self.assertFalse(ok)
        ok, msg = db.set_status(self.conn, "jeremy.davis", 999, "PRESENT")
        self.assertFalse(ok)

    def test_add_person_defaults_unaccounted(self):
        pid, _ = db.add_person(self.conn, "admin", "New Person", "A1C",
                               "Operations", "")
        person = db.get_person(self.conn, pid)
        self.assertEqual(person["status"], "UNACCOUNTED")

    # -- CSV import -----------------------------------------------------
    def test_csv_import_good(self):
        text = ("name,rank,section,contact\n"
                "Test One,SrA,Operations,t1@example.local\n"
                "Test Two,SSgt,Support,t2@example.local\n")
        imported, errors = db.import_roster_csv(self.conn, "admin", text)
        self.assertEqual(imported, 2)
        self.assertEqual(errors, [])
        self.assertEqual(db.muster_counts(self.conn)["TOTAL"], 8)

    def test_csv_import_malformed_rows(self):
        text = ("name,rank,section,contact\n"
                "Good Person,SrA,Operations,g@example.local\n"
                ",SSgt,Support,noname@example.local\n"
                "Also Good,A1C,Support,a@example.local\n")
        imported, errors = db.import_roster_csv(self.conn, "admin", text)
        self.assertEqual(imported, 2)
        self.assertEqual(len(errors), 1)
        self.assertIn("Row 3", errors[0])
        self.assertEqual(db.muster_counts(self.conn)["TOTAL"], 8)

    def test_csv_import_no_header_positional(self):
        text = "Pos One,SrA,Operations,p1@example.local\n"
        imported, errors = db.import_roster_csv(self.conn, "admin", text)
        self.assertEqual(imported, 1)
        self.assertEqual(errors, [])

    def test_csv_import_empty(self):
        imported, errors = db.import_roster_csv(self.conn, "admin", "")
        self.assertEqual(imported, 0)
        self.assertTrue(errors)

    # -- audit ----------------------------------------------------------
    def test_audit_log_writes(self):
        before = len(db.list_audit(self.conn))
        db.set_status(self.conn, "jeremy.davis", 1, "TDY")
        db.add_event(self.conn, "jeremy.davis", "Audit Event", "", "2027-05-01", "")
        rows = db.list_audit(self.conn)
        self.assertGreater(len(rows), before)
        actions = [r["action"] for r in rows]
        self.assertIn("person.status", actions)
        self.assertIn("event.add", actions)
        self.assertEqual(rows[0]["actor"], "jeremy.davis")

    # -- events / taskings ----------------------------------------------
    def test_event_tasking_crud(self):
        eid, _ = db.add_event(self.conn, "admin", "Test Event", "desc",
                              "2027-04-01", "Hangar")
        self.assertIsNotNone(eid)
        mid, _ = db.add_milestone(self.conn, "admin", eid, "Milestone 1",
                                  "2027-03-01")
        ok, _ = db.toggle_milestone(self.conn, "admin", mid)
        self.assertTrue(ok)
        self.assertEqual(db.list_milestones(self.conn, eid)[0]["done"], 1)
        tid, _ = db.add_tasking(self.conn, "admin", eid, "Do the thing", 1,
                                "2027-03-15")
        self.assertIsNotNone(tid)
        ok, _ = db.toggle_tasking(self.conn, "admin", tid)
        self.assertTrue(ok)
        self.assertEqual(db.list_taskings(self.conn, eid)[0]["done"], 1)
        ok, _ = db.delete_event(self.conn, "admin", eid)
        self.assertTrue(ok)
        self.assertIsNone(db.get_event(self.conn, eid))
        self.assertEqual(db.list_taskings(self.conn, eid), [])

    def test_tasker_buckets(self):
        items = [
            {"title": "done one", "done": 1, "due_date": "2026-12-01",
             "owner_name": "A", "source": "built-in"},
            {"title": "overdue", "done": 0, "due_date": "2026-11-01",
             "owner_name": "B", "source": "built-in"},
            {"title": "due soon", "done": 0, "due_date": "2026-12-05",
             "owner_name": "C", "source": "sharepoint"},
            {"title": "later", "done": 0, "due_date": "2027-06-01",
             "owner_name": "D", "source": "built-in"},
            {"title": "no date", "done": 0, "due_date": "",
             "owner_name": "E", "source": "built-in"},
        ]
        out = db.summarize_taskers(items, "2026-12-02")
        self.assertEqual(out["done"], 1)
        self.assertEqual(out["overdue"], 1)
        self.assertEqual(out["due_soon"], 1)
        self.assertEqual(out["open"], 4)
        self.assertEqual(out["total"], 5)

    # -- documents ------------------------------------------------------
    def test_document_search(self):
        db.add_upload(self.conn, "admin", "1_a.pdf", "a.pdf",
                      "application/pdf", 100, "document", None, None,
                      "flight manual")
        db.add_upload(self.conn, "admin", "2_b.txt", "b.txt", "text/plain",
                      50, "document", None, None, "meal roster")
        results = db.list_documents(self.conn, "manual")
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["original_name"], "a.pdf")
        results = db.list_documents(self.conn, "roster")
        self.assertEqual(len(results), 1)
        self.assertEqual(len(db.list_documents(self.conn)), 2)

    # -- admin handover + last-admin guard ------------------------------
    def test_admin_handover(self):
        # Seed has exactly one admin: jeremy.davis.
        self.assertEqual(db.count_admins(self.conn), 1)
        ok, msg = db.add_user(self.conn, "jeremy.davis", "jane.admin",
                              "Jane Admin", "admin")
        self.assertTrue(ok)
        self.assertEqual(db.count_admins(self.conn), 2)
        # Transfer: remove the original admin; app must stay administrable.
        ok, msg = db.remove_user(self.conn, "jane.admin", "jeremy.davis")
        self.assertTrue(ok, msg)
        self.assertEqual(db.count_admins(self.conn), 1)
        self.assertIsNotNone(db.get_user(self.conn, "jane.admin"))
        self.assertEqual(db.get_user(self.conn, "jane.admin")["role"], "admin")
        # The remaining admin can still change roles (admin pages work).
        ok, msg = db.set_user_role(self.conn, "jane.admin", "sample.editor",
                                   "admin")
        self.assertTrue(ok, msg)
        self.assertEqual(db.count_admins(self.conn), 2)

    def test_last_admin_guard_remove(self):
        self.assertEqual(db.count_admins(self.conn), 1)
        ok, msg = db.remove_user(self.conn, "jeremy.davis", "jeremy.davis")
        self.assertFalse(ok)
        self.assertIn("last admin", msg)
        self.assertIsNotNone(db.get_user(self.conn, "jeremy.davis"))

    def test_last_admin_guard_demote(self):
        ok, msg = db.set_user_role(self.conn, "jeremy.davis", "jeremy.davis",
                                   "viewer")
        self.assertFalse(ok)
        self.assertIn("last admin", msg)
        self.assertEqual(db.get_user(self.conn, "jeremy.davis")["role"],
                         "admin")

    def test_disabled_admin_can_be_removed_and_demoted(self):
        # Re-review nit: removing or demoting an ALREADY-DISABLED admin
        # cannot strand the unit — the enabled-admin count is unchanged
        # — so the last-admin guard must not trap cleanup of a disabled
        # ex-admin (before this fix, with 1 enabled + 1 disabled admin,
        # removing the disabled one was refused).
        db.add_user(self.conn, "admin", "second.admin", "Second", "admin")
        ok, _ = db.set_user_disabled(self.conn, "admin", "second.admin",
                                     True)
        self.assertTrue(ok)
        self.assertEqual(db.count_admins(self.conn), 1)
        ok, msg = db.set_user_role(self.conn, "admin", "second.admin",
                                   "viewer")
        self.assertTrue(ok, msg)
        self.assertEqual(db.get_user(self.conn, "second.admin")["role"],
                         "viewer")
        self.assertEqual(db.count_admins(self.conn), 1)
        # Same for removal: re-add as a disabled admin, then remove.
        db.add_user(self.conn, "admin", "third.admin", "Third", "admin")
        ok, _ = db.set_user_disabled(self.conn, "admin", "third.admin",
                                     True)
        self.assertTrue(ok)
        ok, msg = db.remove_user(self.conn, "admin", "third.admin")
        self.assertTrue(ok, msg)
        self.assertIsNone(db.get_user(self.conn, "third.admin"))
        self.assertEqual(db.count_admins(self.conn), 1)
        # The last ENABLED admin is still guarded, both ways.
        ok, msg = db.remove_user(self.conn, "admin", "jeremy.davis")
        self.assertFalse(ok)
        self.assertIn("last admin", msg)
        ok, msg = db.set_user_role(self.conn, "admin", "jeremy.davis",
                                   "viewer")
        self.assertFalse(ok)
        self.assertIn("last admin", msg)

    def test_ensure_admin_recovery(self):
        # Bootstrap path (default): create-if-missing ONLY. It must never
        # promote an existing user, so it cannot undo a handover on
        # restart.
        changed = db.ensure_admin(self.conn, "sample.viewer")
        self.assertFalse(changed)
        self.assertEqual(db.get_user(self.conn, "sample.viewer")["role"],
                         "viewer")
        # ...but it creates a missing user as admin.
        changed = db.ensure_admin(self.conn, "recovery.admin",
                                  "Recovery Admin")
        self.assertTrue(changed)
        self.assertEqual(db.get_user(self.conn, "recovery.admin")["role"],
                         "admin")
        self.assertEqual(db.count_admins(self.conn), 2)
        # Already an admin: no change.
        changed = db.ensure_admin(self.conn, "jeremy.davis")
        self.assertFalse(changed)
        # Explicit recovery path (--add-admin): promote_existing=True MAY
        # promote an existing user. That is the only promote path.
        changed = db.ensure_admin(self.conn, "sample.viewer",
                                  promote_existing=True)
        self.assertTrue(changed)
        self.assertEqual(db.get_user(self.conn, "sample.viewer")["role"],
                         "admin")
        self.assertEqual(db.count_admins(self.conn), 3)

    # -- vehicles / equipment -------------------------------------------
    def test_vehicle_crud(self):
        counts = db.vehicle_counts(self.conn)
        self.assertEqual(counts["TOTAL"], 3)
        self.assertEqual(counts["available"], 1)
        vid, _ = db.add_vehicle(self.conn, "admin", "TEST-9", "HMMWV",
                                "available", 1, "")
        self.assertIsNotNone(vid)
        ok, _ = db.set_vehicle_status(self.conn, "admin", vid, "maintenance")
        self.assertTrue(ok)
        self.assertEqual(db.get_vehicle(self.conn, vid)["status"],
                         "maintenance")
        ok, _ = db.delete_vehicle(self.conn, "admin", vid)
        self.assertTrue(ok)
        self.assertIsNone(db.get_vehicle(self.conn, vid))

    def test_equipment_crud(self):
        counts = db.equipment_counts(self.conn)
        self.assertEqual(counts["TOTAL"], 3)
        eid, _ = db.add_equipment(self.conn, "admin", "Test item", 4,
                                  "available", "Room 1")
        self.assertIsNotNone(eid)
        ok, _ = db.set_equipment_status(self.conn, "admin", eid, "shortage")
        self.assertTrue(ok)
        self.assertEqual(db.get_equipment(self.conn, eid)["status"], "shortage")
        ok, _ = db.delete_equipment(self.conn, "admin", eid)
        self.assertTrue(ok)

    # -- readiness ------------------------------------------------------
    def test_readiness_formula(self):
        # Seed: 6 people, 1 unaccounted -> 83.3% accounted.
        # Seed taskings: 2 open, none overdue (due 2027) -> 100% on-track.
        # Seed vehicles: 1 of 3 available -> 33.3%.
        # Overall = mean(83.3, 100, 33.3) = 72.2.
        ready = db.readiness(self.conn, "2026-12-02")
        self.assertAlmostEqual(ready["accounted_pct"], 83.3, places=1)
        self.assertEqual(ready["taskers_pct"], 100.0)
        self.assertAlmostEqual(ready["vehicles_pct"], 33.3, places=1)
        self.assertAlmostEqual(ready["overall"], 72.2, places=1)

    def test_readiness_empty_domains_excluded(self):
        self.conn.execute("DELETE FROM people")
        self.conn.execute("DELETE FROM taskings")
        self.conn.execute("DELETE FROM vehicles")
        self.conn.commit()
        ready = db.readiness(self.conn, "2026-12-02")
        self.assertIsNone(ready["accounted_pct"])
        self.assertIsNone(ready["taskers_pct"])
        self.assertIsNone(ready["vehicles_pct"])
        self.assertIsNone(ready["overall"])

    # -- SharePoint mappings --------------------------------------------
    def test_sp_mapping_upsert_and_list(self):
        ok, _ = db.upsert_sp_mapping(self.conn, "admin", "drive-1",
                                     "Taskers", "taskers")
        self.assertTrue(ok)
        ok, _ = db.upsert_sp_mapping(self.conn, "admin", "drive-1",
                                     "Taskers", "documents")
        self.assertTrue(ok)  # admin correction overwrites
        mappings = db.list_sp_mappings(self.conn)
        self.assertEqual(len(mappings), 1)
        self.assertEqual(mappings[0]["domain"], "documents")
        ok, msg = db.upsert_sp_mapping(self.conn, "admin", "drive-2",
                                       "Weird", "bogus-domain")
        self.assertFalse(ok)


if __name__ == "__main__":
    unittest.main()
