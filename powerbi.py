"""Power BI connector seam (optional, UNVERIFIED).

Status: UNVERIFIED-ON-LIVE-POWER-BI. Written against the public Power BI
REST API documentation. NEVER run against a real tenant from here (no
access); tests only mock the HTTP layer. Do not claim the connection is
proven until unit IT runs it against the real Army 365 / Power BI tenant.
Never invent workspace or report IDs — IT supplies them.

Design (same pattern as sharepoint.py):
- Built-in data fills the dashboard cards first. Power BI tiles light up
  only when IT configures this connector; until then the dashboard slot
  shows "Power BI not connected".
- Configuration lives ONLY in a config file (config/powerbi.json) and
  environment variables. The client secret comes from the
  UNIT_PBI_CLIENT_SECRET environment variable only -- never a committed file.
- Auth: OAuth 2.0 client-credentials flow against the app registration IT
  creates in Azure AD (see DEPLOY-NIPR.md). Least privilege: the app needs
  to read reports/dashboards in the named workspace(s) — Report.Read.All
  (or Dashboard.Read.All for tiles) scoped to the app registration, plus
  Workspace.Read.All to enumerate workspaces. What breaks if a permission
  is missing is documented in DEPLOY-NIPR.md. (No embed tokens are
  generated: tiles link out to the Power BI service, they are not
  embedded in-app.)
- The HTTP transport is injectable (``transport`` callable) so tests can
  mock the API without any network. Production transport is stdlib
  urllib.request only.
- Dashboard tiles are links out to the Power BI service (embedUrl);
  the app does not embed reports in-page (that would need the Power BI
  JavaScript SDK from a CDN, which this self-contained app does not
  load). Viewing a tile requires at least viewer role; the dashboard
  no longer audit-logs every render (see handlers.py) — there is no
  tile-open endpoint to log against.
- list_reports is wired into the Settings page (admin), which lists the
  live reports in each configured workspace next to the tile list.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

PBI_BASE = "https://api.powerbi.com/v1.0/myorg"
# NOTE: the two URLs below are the only external URLs in this module and are
# only contacted when Power BI is configured AND an admin uses the dashboard
# slot or the tile list. They never appear in templates/static.

def _base_dir():
    # PyInstaller onefile build: __file__ lives in the temp extraction
    # dir, which is deleted when the app exits. A config file the unit
    # drops next to the exe must be found there, not in the temp dir.
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


CONFIG_PATH = os.path.join(_base_dir(), "config", "powerbi.json")


class PowerBIError(Exception):
    """Raised when the Power BI API returns an error or config is incomplete."""


class PowerBIConfig:
    """Workspace/report configuration. Secret is env-only, never stored."""

    def __init__(self, tenant_id, client_id, client_secret=None, tiles=None):
        self.tenant_id = tenant_id
        self.client_id = client_id
        self.client_secret = client_secret
        # tiles: list of {"workspace_id", "report_id", "title"}
        self.tiles = tiles or []

    @classmethod
    def from_env_and_file(cls, config_path=CONFIG_PATH):
        """Load from config file + env vars. Env vars override the file."""
        data = {}
        if os.path.exists(config_path):
            with open(config_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        tenant_id = os.environ.get("UNIT_PBI_TENANT_ID") or data.get("tenant_id")
        client_id = os.environ.get("UNIT_PBI_CLIENT_ID") or data.get("client_id")
        secret = os.environ.get("UNIT_PBI_CLIENT_SECRET")
        tiles = data.get("tiles", [])
        env_tiles = os.environ.get("UNIT_PBI_TILES")
        if env_tiles:
            try:
                tiles = json.loads(env_tiles)
            except json.JSONDecodeError:
                pass
        return cls(tenant_id, client_id, secret, tiles)

    def is_complete(self):
        return bool(self.tenant_id and self.client_id and self.client_secret
                    and self.tiles)

    def missing(self):
        fields = [("tenant_id", self.tenant_id), ("client_id", self.client_id),
                  ("client_secret (env UNIT_PBI_CLIENT_SECRET)",
                   self.client_secret),
                  ("tiles (at least one configured report)",
                   self.tiles)]
        return [name for name, val in fields if not val]


def _default_transport(method, url, headers, body):
    req = urllib.request.Request(url, data=body, method=method)
    for key, val in headers.items():
        req.add_header(key, val)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read()
            ctype = resp.headers.get("Content-Type", "")
            if "application/json" in ctype:
                return resp.status, json.loads(raw.decode("utf-8"))
            return resp.status, raw
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            payload = json.loads(raw.decode("utf-8"))
        except Exception:
            payload = {"error": {"message": raw.decode("utf-8", "replace")}}
        raise PowerBIError(
            "Power BI %s %s failed (%d): %s"
            % (method, url, exc.code,
               payload.get("error", {}).get("message", payload)))


class PowerBIClient:
    """Minimal Power BI REST client. ``transport`` is injectable for tests."""

    def __init__(self, config, transport=None):
        self.config = config
        self.transport = transport or _default_transport
        self._token = None
        self._token_expires = 0
        self.last_tile_errors = []

    def get_token(self):
        if self._token and time.time() < self._token_expires - 60:
            return self._token
        if not self.config.tenant_id or not self.config.client_id \
                or not self.config.client_secret:
            raise PowerBIError(
                "Power BI is not configured. Missing: %s"
                % ", ".join(self.config.missing()))
        url = ("https://login.microsoftonline.com/%s/oauth2/v2.0/token"
               % urllib.parse.quote(self.config.tenant_id, safe=""))
        body = urllib.parse.urlencode({
            "client_id": self.config.client_id,
            "client_secret": self.config.client_secret,
            "scope": "https://analysis.windows.net/powerbi/api/.default",
            "grant_type": "client_credentials",
        }).encode("utf-8")
        status, payload = self.transport(
            "POST", url, {"Content-Type": "application/x-www-form-urlencoded"},
            body)
        if status != 200 or "access_token" not in payload:
            raise PowerBIError(
                "Token request failed (%s): %s"
                % (status, payload.get("error_description",
                                       payload.get("error", payload))))
        self._token = payload["access_token"]
        self._token_expires = time.time() + int(payload.get("expires_in", 3600))
        return self._token

    def _call(self, method, path):
        token = self.get_token()
        headers = {"Authorization": "Bearer " + token,
                   "Accept": "application/json"}
        status, payload = self.transport(method, PBI_BASE + path, headers,
                                         None)
        if status >= 400:
            raise PowerBIError("Power BI %s %s failed (%d): %s"
                               % (method, path, status, payload))
        return payload

    def _paged(self, path):
        """GET a collection, following @odata.nextLink (bounded: 10 pages)."""
        items = []
        url = PBI_BASE + path
        for _ in range(10):
            token = self.get_token()
            headers = {"Authorization": "Bearer " + token,
                       "Accept": "application/json"}
            status, payload = self.transport("GET", url, headers, None)
            if status >= 400:
                raise PowerBIError("Power BI GET %s failed (%d): %s"
                                   % (url, status, payload))
            items.extend(payload.get("value", []))
            url = payload.get("@odata.nextLink")
            if not url:
                break
            if not url.startswith("http"):
                url = PBI_BASE + url
        return items

    def list_reports(self, workspace_id):
        """List reports in a workspace."""
        return self._paged(
            "/groups/%s/reports"
            % urllib.parse.quote(workspace_id, safe=""))

    def get_report(self, workspace_id, report_id):
        """Fetch one report's metadata (name, embedUrl, datasetId)."""
        return self._call(
            "GET", "/groups/%s/reports/%s"
            % (urllib.parse.quote(workspace_id, safe=""),
               urllib.parse.quote(report_id, safe="")))

    def list_configured_tiles(self):
        """Resolve each configured tile to its live report metadata.

        Returns [{"title", "workspace_id", "report_id", "embedUrl", "name"}].
        A tile that cannot be resolved is SKIPPED (not fatal to the whole
        slot): the failure is recorded in self.last_tile_errors so the
        dashboard can say which tile failed while showing the good ones.
        """
        tiles = []
        self.last_tile_errors = []
        for tile in self.config.tiles:
            try:
                report = self.get_report(tile["workspace_id"],
                                         tile["report_id"])
            except Exception as exc:
                self.last_tile_errors.append({
                    "title": tile.get("title") or tile.get("report_id", "?"),
                    "error": str(exc),
                })
                continue
            tiles.append({
                "title": tile.get("title") or report.get("name", "Report"),
                "workspace_id": tile["workspace_id"],
                "report_id": tile["report_id"],
                "embedUrl": report.get("embedUrl", ""),
                "name": report.get("name", ""),
            })
        return tiles


def load_client():
    """Build a PowerBIClient from config/env, or None when unconfigured.
    The app runs normally without Power BI.

    A HALF-configured setup raises PowerBIError instead of returning a
    client that would misreport "unavailable": AppState turns the raise
    into a "configuration error" state surfaced in Settings.
    """
    config = PowerBIConfig.from_env_and_file()
    if not any([config.tenant_id, config.client_id, config.client_secret,
                config.tiles]):
        return None
    if not config.is_complete():
        raise PowerBIError(
            "Power BI is incompletely configured. Missing: %s"
            % ", ".join(config.missing()))
    return PowerBIClient(config)
