"""SharePoint / Microsoft Graph document backend (optional, UNVERIFIED).

Status: UNVERIFIED-ON-LIVE-SHAREPOINT. This module was written against the
public Microsoft Graph API documentation. It has NEVER been run against a
real government tenant from here (no access), and its tests only mock the
Graph HTTP layer -- they never touch graph.microsoft.com. Do not claim the
connection is proven until unit IT runs it against the real Army 365 tenant.

Design:
- The built-in local document library (db.uploads + data/uploads/) is the
  DEFAULT and works with zero configuration. SharePoint is an opt-in upgrade
  IT enables later; the app starts and serves the local library normally
  when SharePoint is unconfigured.
- Configuration lives ONLY in a config file (config/sharepoint.json) and
  environment variables. No tenant, site, library, or credential is ever
  hardcoded. The client secret comes from the UNIT_SP_CLIENT_SECRET
  environment variable only -- never from a committed file.
- Auth: OAuth 2.0 client-credentials flow against the app registration IT
  creates in Azure AD (see DEPLOY-NIPR.md for the exact permissions and
  setup steps). Least privilege: Files.ReadWrite.All and
  Sites.ReadWrite.All, scoped to the chosen site where the tenant allows
  it. What breaks if a permission is missing is documented in
  DEPLOY-NIPR.md.
- The HTTP transport is injectable (``transport`` callable) so tests can
  mock Graph without any network. Production transport is stdlib
  urllib.request only -- no third-party packages.
- All SharePoint operations go through the app's existing role checks and
  audit log (handlers.py audits upload/download/search the same way as
  local documents).
"""
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

GRAPH_BASE = "https://graph.microsoft.com/v1.0"
# NOTE: the two URLs below are the only external URLs in the served code
# base, and they live in this backend module (never in templates/static).
# They are only contacted when SharePoint is configured AND an admin/editor
# uses the SharePoint section of the document library.

def _base_dir():
    # PyInstaller onefile build: __file__ lives in the temp extraction
    # dir, which is deleted when the app exits. A config file the unit
    # drops next to the exe must be found there, not in the temp dir.
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


CONFIG_PATH = os.path.join(_base_dir(), "config", "sharepoint.json")
EXAMPLE_CONFIG_PATH = os.path.join(_base_dir(),
                                   "config", "sharepoint.example.json")


class SharePointError(Exception):
    """Raised when Graph returns an error or the config is incomplete."""


class SharePointConfig:
    """Tenant/site/library configuration. Secret is env-only, never stored."""

    def __init__(self, tenant_id, client_id, site_id, drive_id,
                 client_secret=None, task_list_id=None):
        self.tenant_id = tenant_id
        self.client_id = client_id
        self.site_id = site_id
        self.drive_id = drive_id
        self.client_secret = client_secret
        # Optional: SharePoint list holding taskers (title/owner/due/status).
        # Without it the dashboard's SharePoint tasker slot shows
        # "not connected"; built-in taskings still feed the summary.
        self.task_list_id = task_list_id

    @classmethod
    def from_env_and_file(cls, config_path=CONFIG_PATH):
        """Load from config file (tenant/client/site/drive) + env vars.

        Env vars override the file. Secret comes ONLY from the
        UNIT_SP_CLIENT_SECRET environment variable.
        """
        data = {}
        if os.path.exists(config_path):
            with open(config_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        tenant_id = os.environ.get("UNIT_SP_TENANT_ID") or data.get("tenant_id")
        client_id = os.environ.get("UNIT_SP_CLIENT_ID") or data.get("client_id")
        site_id = os.environ.get("UNIT_SP_SITE_ID") or data.get("site_id")
        drive_id = os.environ.get("UNIT_SP_DRIVE_ID") or data.get("drive_id")
        secret = os.environ.get("UNIT_SP_CLIENT_SECRET")
        task_list_id = (os.environ.get("UNIT_SP_TASK_LIST_ID")
                        or data.get("task_list_id"))
        return cls(tenant_id, client_id, site_id, drive_id, secret,
                   task_list_id)

    def is_complete(self):
        return bool(self.tenant_id and self.client_id and self.site_id
                    and self.drive_id and self.client_secret)

    def missing(self):
        fields = [("tenant_id", self.tenant_id), ("client_id", self.client_id),
                  ("site_id", self.site_id), ("drive_id", self.drive_id),
                  ("client_secret (env UNIT_SP_CLIENT_SECRET)",
                   self.client_secret)]
        return [name for name, val in fields if not val]


def _default_transport(method, url, headers, body):
    """Stdlib urllib transport. Returns (status, parsed_json_or_bytes)."""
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
        raise SharePointError(
            "Graph %s %s failed (%d): %s" %
            (method, url, exc.code,
             payload.get("error", {}).get("message", payload)))


class GraphClient:
    """Minimal Microsoft Graph client for one site's document library.

    ``transport`` is a callable (method, url, headers, body) -> (status,
    payload) used by tests to simulate Graph. Pass None for the real
    urllib transport.
    """

    def __init__(self, config, transport=None):
        self.config = config
        self.transport = transport or _default_transport
        self._token = None
        self._token_expires = 0

    # ------------------------------------------------------------ auth
    def get_token(self):
        if self._token and time.time() < self._token_expires - 60:
            return self._token
        if not self.config.is_complete():
            raise SharePointError(
                "SharePoint is not configured. Missing: %s"
                % ", ".join(self.config.missing()))
        url = ("https://login.microsoftonline.com/%s/oauth2/v2.0/token"
               % urllib.parse.quote(self.config.tenant_id, safe=""))
        body = urllib.parse.urlencode({
            "client_id": self.config.client_id,
            "client_secret": self.config.client_secret,
            "scope": "https://graph.microsoft.com/.default",
            "grant_type": "client_credentials",
        }).encode("utf-8")
        status, payload = self.transport(
            "POST", url, {"Content-Type": "application/x-www-form-urlencoded"},
            body)
        if status != 200 or "access_token" not in payload:
            raise SharePointError(
                "Token request failed (%s): %s"
                % (status, payload.get("error_description",
                                       payload.get("error", payload))))
        self._token = payload["access_token"]
        self._token_expires = time.time() + int(
            payload.get("expires_in", 3600))
        return self._token

    # ------------------------------------------------------------ calls
    def _call(self, method, path, body=None, raw=False):
        return self._call_url(method, GRAPH_BASE + path, body=body, raw=raw)

    def _call_url(self, method, url, body=None, raw=False):
        token = self.get_token()
        headers = {"Authorization": "Bearer " + token,
                   "Accept": "application/json"}
        if body is not None and not raw:
            headers["Content-Type"] = "application/json"
            body = json.dumps(body).encode("utf-8")
        status, payload = self.transport(method, url, headers, body)
        if status >= 400:
            raise SharePointError("Graph %s %s failed (%d): %s"
                                  % (method, url, status, payload))
        return payload

    def _paged(self, path):
        """GET a collection, following @odata.nextLink (bounded: 10 pages).

        Graph pages collection responses; taking only the first page
        silently dropped everything past the first ~100-200 items.
        """
        items = []
        url = GRAPH_BASE + path
        for _ in range(10):
            payload = self._call_url("GET", url)
            items.extend(payload.get("value", []))
            url = payload.get("@odata.nextLink")
            if not url:
                break
            if not url.startswith("http"):
                url = GRAPH_BASE + url
        return items

    def _drive(self):
        return "/sites/%s/drives/%s" % (
            urllib.parse.quote(self.config.site_id, safe=""),
            urllib.parse.quote(self.config.drive_id, safe=""))

    def list_libraries(self):
        """List document libraries (drives) on the configured site."""
        return self._paged(
            "/sites/%s/drives"
            % urllib.parse.quote(self.config.site_id, safe=""))

    def list_items(self, folder_id="root"):
        """List files/folders in a drive folder (default: root)."""
        if folder_id == "root":
            path = self._drive() + "/root/children"
        else:
            path = (self._drive() + "/items/%s/children"
                    % urllib.parse.quote(folder_id, safe=""))
        return self._paged(path)

    def search(self, query):
        """Search the configured drive by name/content.

        OData string literals escape a single quote by doubling it
        (''), and the quote is left literal in the URL (safe="'") — the
        old code percent-encoded it to %27 inside the literal, which
        broke every query containing an apostrophe (e.g. "Commander's").
        """
        escaped = (query or "").replace("'", "''")
        path = (self._drive() + "/root/search(q='%s')"
                % urllib.parse.quote(escaped, safe="'"))
        return self._paged(path)

    def download(self, item_id):
        """Download a file's bytes. Returns bytes."""
        token = self.get_token()
        url = (GRAPH_BASE + self._drive() + "/items/%s/content"
               % urllib.parse.quote(item_id, safe=""))
        status, payload = self.transport(
            "GET", url, {"Authorization": "Bearer " + token}, None)
        if status >= 400:
            raise SharePointError("Graph download failed (%d): %s"
                                  % (status, payload))
        if isinstance(payload, (bytes, bytearray)):
            return bytes(payload)
        return json.dumps(payload).encode("utf-8")

    def upload(self, filename, data, folder_id="root"):
        """Upload a file (up to the app's 10 MB limit) via an upload session.

        Uses a resumable upload session so files over the 4 MB simple-upload
        limit work. Returns the created driveItem dict.
        """
        if folder_id == "root":
            path = (self._drive()
                    + "/root:/%s:/createUploadSession"
                    % urllib.parse.quote(filename, safe=""))
        else:
            path = (self._drive() + "/items/%s:/%s:/createUploadSession"
                    % (urllib.parse.quote(folder_id, safe=""),
                       urllib.parse.quote(filename, safe="")))
        session = self._call("POST", path, {"item": {"@microsoft.graph.conflictBehavior": "rename"}})
        upload_url = session.get("uploadUrl")
        if not upload_url:
            raise SharePointError("Graph did not return an uploadUrl.")
        headers = {
            "Content-Length": str(len(data)),
            "Content-Range": "bytes 0-%d/%d" % (len(data) - 1, len(data)),
        }
        status, payload = self.transport("PUT", upload_url, headers, data)
        if status >= 400:
            raise SharePointError("Graph upload failed (%d): %s"
                                  % (status, payload))
        return payload

    # ------------------------------------------------------------ taskers
    # A SharePoint tasker is a tasking from the SharePoint source. Same
    # shape as a built-in event tasking so the dashboard merges both into
    # the same open / due-soon / overdue buckets, labeled by source.
    # Shape: {"title", "owner", "due_date", "done", "source": "sharepoint",
    #         "event": ""}. Read from a SharePoint list whose columns are
    # Title, Owner (text), DueDate (date), Status (text: Completed/Done).
    @staticmethod
    def normalize_tasker(item):
        """Normalize one Graph list item into the shared tasker shape."""
        fields = item.get("fields", {}) or {}
        status = str(fields.get("Status", "")).strip().lower()
        due = str(fields.get("DueDate", "") or "")[:10]
        return {
            "title": fields.get("Title", item.get("name", "Untitled tasker")),
            "owner": fields.get("Owner", "") or "",
            "due_date": due,
            "done": status in ("completed", "done", "complete"),
            "source": "sharepoint",
            "event": "",
        }

    def list_taskers(self):
        """Return normalized SharePoint taskers, or [] when no task list is
        configured (dashboard then shows the slot as 'not connected')."""
        if not self.config.task_list_id:
            return []
        path = ("/sites/%s/lists/%s/items?$expand=fields"
                % (urllib.parse.quote(self.config.site_id, safe=""),
                   urllib.parse.quote(self.config.task_list_id, safe="")))
        return [self.normalize_tasker(it) for it in self._paged(path)]

    # ------------------------------------------------------------ discovery
    def discover_libraries(self):
        """Enumerate the site's libraries (drives). Returns a list of
        {"id", "name"} dicts. Part of the seam; mocked in tests."""
        return [{"id": d.get("id", ""), "name": d.get("name", "")}
                for d in self.list_libraries()]


# ------------------------------------------------------------ auto-mapping
# Simple name matching: a library whose name contains a keyword maps to a
# dashboard domain. Unknown/unmapped libraries are listed for review and
# never forced into a card. Admin corrections persist in the local
# sp_mappings table (see db.upsert_sp_mapping).
DOMAIN_KEYWORDS = [
    ("task", "taskers"),
    ("document", "documents"),
    ("doc", "documents"),
    ("vehicle", "vehicles"),
    ("equipment", "equipment"),
    ("announce", "announcements"),
    ("news", "announcements"),
    ("people", "people"),
    ("roster", "people"),
]


def auto_map_library(name):
    """Map a library name to a dashboard domain by keyword, or '' if unknown."""
    lowered = (name or "").lower()
    for keyword, domain in DOMAIN_KEYWORDS:
        if keyword in lowered:
            return domain
    return ""


def apply_discovery(conn, actor, client):
    """Run discovery and store mappings. New libraries get the auto-mapped
    domain (or '' = unmapped, listed for review). Libraries an admin has
    already mapped keep their admin-set domain -- discovery never overwrites
    a correction; it only refreshes the stored library name.
    Returns (discovered_list, newly_mapped_count)."""
    import db as _db
    discovered = client.discover_libraries()
    existing = {m["library_id"]: m for m in _db.list_sp_mappings(conn)}
    new_count = 0
    for lib in discovered:
        if lib["id"] in existing:
            if existing[lib["id"]]["library_name"] != lib["name"]:
                _db.upsert_sp_mapping(
                    conn, actor, lib["id"], lib["name"],
                    existing[lib["id"]]["domain"],
                    existing[lib["id"]]["status"])
        else:
            domain = auto_map_library(lib["name"])
            _db.upsert_sp_mapping(conn, actor, lib["id"], lib["name"],
                                  domain, "mapped")
            new_count += 1
    return discovered, new_count


def load_client():
    """Build a GraphClient from config/env, or return None if unconfigured
    (missing file fields AND missing env vars). The app runs normally on
    the local library when this returns None.

    A HALF-configured setup (some fields set, required ones missing)
    raises SharePointError instead of returning a client that would
    misreport "unavailable" at runtime: AppState turns the raise into a
    "configuration error" state surfaced in Settings.
    """
    config = SharePointConfig.from_env_and_file()
    if not any([config.tenant_id, config.client_id, config.site_id,
                config.drive_id, config.client_secret]):
        return None
    if not config.is_complete():
        raise SharePointError(
            "SharePoint is incompletely configured. Missing: %s"
            % ", ".join(config.missing()))
    return GraphClient(config)
