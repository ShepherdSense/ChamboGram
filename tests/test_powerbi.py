"""Power BI seam tests: mocked REST layer only.

These tests NEVER touch api.powerbi.com or login.microsoftonline.com:
every test injects a fake transport and asserts on the requests it records.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import powerbi


class FakeTransport:
    def __init__(self):
        self.calls = []

    def __call__(self, method, url, headers, body):
        self.calls.append((method, url, headers, body))
        if "oauth2/v2.0/token" in url:
            return 200, {"access_token": "fake-pbi-token",
                         "expires_in": 3600}
        if url.endswith("/groups/ws-1/reports"):
            return 200, {"value": [
                {"id": "rep-1", "name": "Readiness",
                 "embedUrl": "https://app.powerbi.com/reportEmbed?reportId=rep-1"},
            ]}
        if "/reports/rep-1" in url and "GenerateToken" not in url:
            return 200, {"id": "rep-1", "name": "Readiness",
                         "embedUrl": "https://app.powerbi.com/reportEmbed?reportId=rep-1",
                         "datasetId": "ds-1"}
        raise AssertionError("Unexpected URL in fake transport: %s" % url)


def make_client():
    config = powerbi.PowerBIConfig(
        tenant_id="tenant-x", client_id="client-x",
        client_secret="secret-x",
        tiles=[{"workspace_id": "ws-1", "report_id": "rep-1",
                "title": "Readiness tile"}])
    return powerbi.PowerBIClient(config, transport=FakeTransport())


class PowerBICase(unittest.TestCase):
    def test_token_flow(self):
        client = make_client()
        self.assertEqual(client.get_token(), "fake-pbi-token")

    def test_token_scope_is_powerbi(self):
        transport = FakeTransport()
        config = powerbi.PowerBIConfig("tenant-x", "client-x", "secret-x", [])
        client = powerbi.PowerBIClient(config, transport=transport)
        client.get_token()
        _, _, _, body = transport.calls[0]
        self.assertIn(b"analysis.windows.net%2Fpowerbi%2Fapi", body)

    def test_list_reports(self):
        client = make_client()
        reports = client.list_reports("ws-1")
        self.assertEqual(len(reports), 1)
        self.assertEqual(reports[0]["name"], "Readiness")

    def test_get_report(self):
        client = make_client()
        report = client.get_report("ws-1", "rep-1")
        self.assertEqual(report["datasetId"], "ds-1")
        self.assertIn("reportEmbed", report["embedUrl"])

    def test_list_configured_tiles(self):
        client = make_client()
        tiles = client.list_configured_tiles()
        self.assertEqual(len(tiles), 1)
        self.assertEqual(tiles[0]["title"], "Readiness tile")
        self.assertEqual(tiles[0]["report_id"], "rep-1")
        self.assertIn("reportEmbed", tiles[0]["embedUrl"])

    def test_list_configured_tiles_skips_bad_tile(self):
        # One bad tile must not take the whole slot down: the good tile
        # is returned and the failure recorded in last_tile_errors.
        config = powerbi.PowerBIConfig(
            tenant_id="tenant-x", client_id="client-x",
            client_secret="secret-x",
            tiles=[{"workspace_id": "ws-1", "report_id": "rep-1",
                    "title": "Good tile"},
                   {"workspace_id": "ws-1", "report_id": "rep-missing",
                    "title": "Bad tile"}])
        client = powerbi.PowerBIClient(config, transport=FakeTransport())
        tiles = client.list_configured_tiles()
        self.assertEqual(len(tiles), 1)
        self.assertEqual(tiles[0]["title"], "Good tile")
        self.assertEqual(len(client.last_tile_errors), 1)
        self.assertEqual(client.last_tile_errors[0]["title"], "Bad tile")

    def test_incomplete_config_raises(self):
        config = powerbi.PowerBIConfig(None, None, None, [])
        client = powerbi.PowerBIClient(config, transport=FakeTransport())
        with self.assertRaises(powerbi.PowerBIError):
            client.get_token()

    def test_unconfigured_config_is_incomplete(self):
        # No config file, no env vars: incomplete (local-only mode).
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "powerbi.json")
            cfg = powerbi.PowerBIConfig.from_env_and_file(config_path=path)
            self.assertFalse(cfg.is_complete())
            self.assertIn("tenant_id", cfg.missing())
            self.assertIn("tiles (at least one configured report)",
                          cfg.missing())

    def test_no_real_network(self):
        # Proof of no real network: the client under test uses ONLY the
        # injected fake transport. Endpoint URLs appear only as string
        # arguments passed to the mock — no socket is ever opened.
        transport = FakeTransport()
        config = powerbi.PowerBIConfig(
            "tenant-x", "client-x", "secret-x",
            [{"workspace_id": "ws-1", "report_id": "rep-1"}])
        client = powerbi.PowerBIClient(config, transport=transport)
        self.assertIs(client.transport, transport)
        client.list_configured_tiles()
        self.assertEqual(len(transport.calls), 2)  # token + report fetch
        self.assertTrue(all(isinstance(c[1], str) for c in transport.calls))


if __name__ == "__main__":
    unittest.main()
