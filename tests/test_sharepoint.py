"""SharePoint seam tests: mocked Graph HTTP layer only.

These tests NEVER touch graph.microsoft.com or login.microsoftonline.com:
every test injects a fake transport and asserts on the requests it records.
"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import db
import sharepoint


class FakeTransport:
    """Records requests; returns canned Graph-style payloads."""

    def __init__(self, fail_with=None):
        self.calls = []
        self.fail_with = fail_with  # exception to raise on any call

    def __call__(self, method, url, headers, body):
        self.calls.append((method, url, headers, body))
        if self.fail_with is not None:
            raise self.fail_with
        if "oauth2/v2.0/token" in url:
            return 200, {"access_token": "fake-token",
                         "expires_in": 3600, "token_type": "Bearer"}
        if url.endswith("/drives"):
            return 200, {"value": [
                {"id": "drive-tasks", "name": "Taskers"},
                {"id": "drive-docs", "name": "Documents"},
                {"id": "drive-misc", "name": "Random Stuff"},
            ]}
        if "children" in url:
            return 200, {"value": [
                {"id": "item-1", "name": "ops-plan.pdf", "size": 2048,
                 "file": {}},
                {"id": "item-2", "name": "folder-a", "folder": {}},
            ]}
        if "/search(q=" in url:
            return 200, {"value": [
                {"id": "item-9", "name": "ops-plan.pdf", "size": 2048,
                 "file": {}},
            ]}
        if "/items" in url and "fields" in url:
            return 200, {"value": [
                {"id": "t1", "fields": {"Title": "SP tasker one",
                                        "Owner": "Jane Sample",
                                        "DueDate": "2026-12-04",
                                        "Status": "In Progress"}},
                {"id": "t2", "fields": {"Title": "SP tasker done",
                                        "Owner": "John Sample",
                                        "DueDate": "2026-11-01",
                                        "Status": "Completed"}},
            ]}
        if "createUploadSession" in url:
            return 201, {"uploadUrl": "https://upload.example/session-1"}
        if url.startswith("https://upload.example/"):
            return 200, {"id": "item-new", "name": "uploaded.pdf"}
        if url.endswith("/content"):
            return 200, b"fake file bytes"
        raise AssertionError("Unexpected URL in fake transport: %s" % url)


def make_client(transport=None, task_list_id="list-1"):
    config = sharepoint.SharePointConfig(
        tenant_id="tenant-x", client_id="client-x", site_id="site-x",
        drive_id="drive-docs", client_secret="secret-x",
        task_list_id=task_list_id)
    return sharepoint.GraphClient(config, transport=transport or FakeTransport())


class SharePointCase(unittest.TestCase):
    def test_token_flow_and_caching(self):
        transport = FakeTransport()
        client = make_client(transport)
        token = client.get_token()
        self.assertEqual(token, "fake-token")
        client.get_token()  # cached: no second token call
        token_calls = [c for c in transport.calls if "oauth2" in c[1]]
        self.assertEqual(len(token_calls), 1)

    def test_token_request_uses_client_credentials(self):
        transport = FakeTransport()
        client = make_client(transport)
        client.get_token()
        method, url, headers, body = transport.calls[0]
        self.assertEqual(method, "POST")
        self.assertIn("tenant-x", url)
        self.assertIn(b"grant_type=client_credentials", body)
        self.assertIn(b"scope=https%3A%2F%2Fgraph.microsoft.com%2F.default",
                      body)

    def test_list_libraries(self):
        client = make_client()
        libs = client.list_libraries()
        self.assertEqual([l["name"] for l in libs],
                         ["Taskers", "Documents", "Random Stuff"])

    def test_list_items_and_search(self):
        client = make_client()
        items = client.list_items()
        self.assertEqual(items[0]["name"], "ops-plan.pdf")
        results = client.search("ops")
        self.assertEqual(len(results), 1)

    def test_search_apostrophe_escaped(self):
        # "Commander's" must reach Graph as q='Commander''s' (OData
        # doubling), not with the apostrophe percent-encoded to %27
        # inside the literal.
        transport = FakeTransport()
        client = make_client(transport)
        client.search("Commander's brief")
        urls = [c[1] for c in transport.calls if "/search(q=" in c[1]]
        self.assertEqual(len(urls), 1)
        self.assertIn("Commander''s", urls[0])
        self.assertNotIn("%27", urls[0])

    def test_list_items_follows_nextlink(self):
        # Two pages: the first carries @odata.nextLink, the second does
        # not. Both pages' items must come back.
        calls = []

        def paged(method, url, headers, body):
            calls.append(url)
            if "oauth2/v2.0/token" in url:
                return 200, {"access_token": "fake-token",
                             "expires_in": 3600}
            if "children" in url and "page=2" not in url:
                return 200, {"value": [
                    {"id": "item-1", "name": "first.pdf", "file": {}}],
                    "@odata.nextLink":
                        "https://graph.microsoft.com/v1.0/next?page=2"}
            if "page=2" in url:
                return 200, {"value": [
                    {"id": "item-2", "name": "second.pdf", "file": {}}]}
            raise AssertionError("Unexpected URL: %s" % url)

        client = make_client(paged)
        items = client.list_items()
        self.assertEqual([i["name"] for i in items],
                         ["first.pdf", "second.pdf"])
        client = make_client()
        data = client.download("item-1")
        self.assertEqual(data, b"fake file bytes")

    def test_upload_uses_upload_session(self):
        transport = FakeTransport()
        client = make_client(transport)
        result = client.upload("uploaded.pdf", b"hello")
        self.assertEqual(result["id"], "item-new")
        urls = [c[1] for c in transport.calls]
        self.assertTrue(any("createUploadSession" in u for u in urls))
        self.assertTrue(any(u.startswith("https://upload.example/") for u in urls))

    def test_incomplete_config_raises(self):
        config = sharepoint.SharePointConfig(None, None, None, None, None)
        client = sharepoint.GraphClient(config, transport=FakeTransport())
        with self.assertRaises(sharepoint.SharePointError):
            client.get_token()

    def test_no_real_network(self):
        # Proof of no real network: the client under test uses ONLY the
        # injected fake transport. The token URL appears only as a string
        # argument passed to the mock — no socket is ever opened. If the
        # client ever called the real urllib transport, this test's fake
        # would not have recorded the calls.
        transport = FakeTransport()
        client = make_client(transport)
        self.assertIs(client.transport, transport)
        client.list_libraries()
        client.search("x")
        client.download("item-1")
        self.assertEqual(len(transport.calls), 4)  # token + 3 Graph calls
        self.assertTrue(all(isinstance(c[1], str) for c in transport.calls))

    # -- tasker shape ---------------------------------------------------
    def test_normalize_tasker(self):
        item = {"id": "t1", "fields": {"Title": "Do it", "Owner": "Jane",
                                       "DueDate": "2026-12-10T00:00:00Z",
                                       "Status": "Completed"}}
        tasker = sharepoint.GraphClient.normalize_tasker(item)
        self.assertEqual(tasker, {"title": "Do it", "owner": "Jane",
                                  "due_date": "2026-12-10", "done": True,
                                  "source": "sharepoint", "event": ""})

    def test_list_taskers(self):
        client = make_client()
        taskers = client.list_taskers()
        self.assertEqual(len(taskers), 2)
        self.assertEqual(taskers[0]["source"], "sharepoint")
        self.assertFalse(taskers[0]["done"])
        self.assertTrue(taskers[1]["done"])

    def test_list_taskers_no_list_configured(self):
        client = make_client(task_list_id=None)
        self.assertEqual(client.list_taskers(), [])

    def test_tasker_merge_buckets(self):
        client = make_client()
        sp_taskers = client.list_taskers()
        merged = db.summarize_taskers(
            [{"title": "built-in", "done": 0, "due_date": "2027-01-01",
              "owner_name": "A", "source": "built-in"}] + sp_taskers,
            "2026-12-02")
        # SP tasker 1 due 2026-12-04 (due soon), SP tasker 2 done.
        self.assertEqual(merged["total"], 3)
        self.assertEqual(merged["done"], 1)
        self.assertEqual(merged["due_soon"], 1)
        self.assertEqual(merged["open"], 2)

    # -- discovery + auto-mapping ---------------------------------------
    def test_auto_map_library(self):
        self.assertEqual(sharepoint.auto_map_library("Taskers"), "taskers")
        self.assertEqual(sharepoint.auto_map_library("Unit Documents"),
                         "documents")
        self.assertEqual(sharepoint.auto_map_library("Vehicle Pool"),
                         "vehicles")
        self.assertEqual(sharepoint.auto_map_library("Random Stuff"), "")

    def test_apply_discovery_persists_mappings(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = db.init_db(tmp)
            try:
                client = make_client()
                discovered, new_count = sharepoint.apply_discovery(
                    conn, "admin", client)
                self.assertEqual(len(discovered), 3)
                self.assertEqual(new_count, 3)
                mappings = {m["library_id"]: m for m in db.list_sp_mappings(conn)}
                self.assertEqual(mappings["drive-tasks"]["domain"], "taskers")
                self.assertEqual(mappings["drive-docs"]["domain"], "documents")
                # Unknown library is stored unmapped, listed for review.
                self.assertEqual(mappings["drive-misc"]["domain"], "")
            finally:
                # Close before the temp dir is deleted: on Windows an
                # open sqlite handle locks unit.db and
                # TemporaryDirectory cleanup fails with a permission
                # error — including on the assertion-failure path, so
                # a FAIL does not turn into a masking cleanup ERROR.
                conn.close()

    def test_apply_discovery_never_overwrites_admin_correction(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = db.init_db(tmp)
            try:
                db.upsert_sp_mapping(conn, "admin", "drive-tasks", "Taskers",
                                     "equipment")
                client = make_client()
                sharepoint.apply_discovery(conn, "admin", client)
                mappings = {m["library_id"]: m for m in db.list_sp_mappings(conn)}
                self.assertEqual(mappings["drive-tasks"]["domain"], "equipment")
            finally:
                # Close before the temp dir is deleted (Windows file
                # lock) — including on the assertion-failure path.
                conn.close()

    def test_discovery_error_propagates(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = db.init_db(tmp)
            try:
                client = make_client(
                    FakeTransport(fail_with=sharepoint.SharePointError("boom")))
                with self.assertRaises(sharepoint.SharePointError):
                    sharepoint.apply_discovery(conn, "admin", client)
            finally:
                # Close even on the error path, or the temp-dir
                # cleanup fails on Windows (open sqlite handle).
                conn.close()


if __name__ == "__main__":
    unittest.main()
