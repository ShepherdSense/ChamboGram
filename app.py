#!/usr/bin/env python3
"""ChamboGram — 18 ASOG Unit Hub: accountability + event planning, unit-internal web app.

Python 3 stdlib only (http.server + sqlite3). Zero third-party dependencies,
zero CDNs, zero external network requests at runtime for the built-in
features (the optional SharePoint backend, when configured, talks to the
unit's own Microsoft 365 tenant — see DEPLOY-NIPR.md).

Usage:
    python3 app.py [--port 8080] [--host 127.0.0.1] [--data-dir data]
                   [--reseed] [--dev-login]
    python3 app.py --add-admin <username> [--display-name NAME]
    python3 app.py --set-password <username>

  --host 127.0.0.1 is the default and the ONLY supported deployment
  shape: the app binds loopback and the CAC reverse proxy runs on the
  same host (see DEPLOY-NIPR.md Appendix A). --host 0.0.0.0 is an explicitly
  warned escape hatch only — never the normal path — because the app
  trusts X-Remote-User, and that header is trusted only from a
  loopback peer.
  --reseed wipes the database and re-seeds SAMPLE data.
  --dev-login is shorthand for UNIT_DEV_LOGIN=1 (dev login page, OFF by
  default, never on NIPR).
  --add-admin ensures a user exists as admin, then exits. This is the
  documented admin-recovery path for IT (see DEPLOY-NIPR.md). Unlike
  UNIT_BOOTSTRAP_ADMIN it may promote an existing user: it is an
  explicit, audited, local-host operator action. When the app runs in
  password mode (UNIT_AUTH_MODE=password) it also asks for a password
  for that admin, so the first admin can sign in right away.
  --set-password asks for a new password (typed twice, never shown,
  never stored in plain text) and sets it for an existing user, then
  exits. This is how the first admin's password is set, and how a
  locked-out or forgotten password is fixed from the host.

Environment:
  UNIT_DEV_LOGIN=1   enable the dev login page (default off)
  UNIT_AUTH_MODE=password  use username + password login instead of CAC
                     (default is CAC via the reverse proxy; see
                     DEPLOY-NIPR.md §3 for how to choose)
  UNIT_SECRET        session signing secret (else generated into data/)
  UNIT_BOOTSTRAP_ADMIN=<username>  ensure this user is an admin on startup
  UNIT_SP_*          SharePoint config (see config/sharepoint.example.json)
"""
import argparse
import getpass
import os
import secrets
import sys
import threading
import traceback
import types
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import auth
import db
import handlers
import powerbi
import sharepoint
import uploads as up

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if getattr(sys, "frozen", False):
    # PyInstaller onefile build: __file__ lives in the temp extraction
    # dir, which is deleted when the app exits. The database, uploads,
    # and session secret must persist, so they live next to the exe.
    # (Static files and templates stay in BASE_DIR — they are bundled
    # data and are extracted to the same temp dir at runtime.)
    DEFAULT_DATA_DIR = os.path.join(
        os.path.dirname(os.path.abspath(sys.executable)), "data")
else:
    DEFAULT_DATA_DIR = os.path.join(BASE_DIR, "data")

# Largest request body accepted (10 MB upload + multipart overhead).
# Enforced on Content-Length BEFORE any body bytes are read (see
# _read_body): an oversized request gets 413 without being buffered.
MAX_BODY_BYTES = 11 * 1024 * 1024


class _HttpError(Exception):
    """An error the server answers itself (400/413) instead of crashing."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


class AppState:
    def __init__(self, data_dir, reseed=False):
        self.data_dir = data_dir
        self.db_path = os.path.join(data_dir, "unit.db")
        self.upload_dir = os.path.join(data_dir, "uploads")
        os.makedirs(self.upload_dir, exist_ok=True)
        self.conn = db.init_db(data_dir, reseed=reseed)
        # Retained for compatibility; DB access is no longer serialized
        # through it (see _dispatch: per-request connections + WAL).
        self.db_lock = threading.Lock()
        self.secret = auth.load_secret(data_dir)
        # Optional SharePoint backend: None when unconfigured; the app runs
        # normally on the built-in library in that case. A broken config
        # file (bad JSON, half-configured) is NOT silent: load_client()
        # raises and the message is kept in sp_error so Settings can show
        # "configuration error" instead of "not configured".
        self.sp = None
        self.sp_error = None
        try:
            self.sp = sharepoint.load_client()
        except Exception as exc:
            self.sp_error = str(exc)
            print("SharePoint config error (%s); continuing with local "
                  "library only." % exc, file=sys.stderr)
        # Optional Power BI backend: same pattern, None when unconfigured.
        self.pbi = None
        self.pbi_error = None
        try:
            self.pbi = powerbi.load_client()
        except Exception as exc:
            self.pbi_error = str(exc)
            print("Power BI config error (%s); continuing without Power BI."
                  % exc, file=sys.stderr)
        # Admin bootstrap: create-if-missing ONLY (db.ensure_admin never
        # promotes an existing user unless asked). One-shot setup: remove
        # UNIT_BOOTSTRAP_ADMIN after first use (see DEPLOY-NIPR.md §6).
        bootstrap = os.environ.get("UNIT_BOOTSTRAP_ADMIN", "").strip()
        if bootstrap:
            changed = db.ensure_admin(self.conn, bootstrap)
            if changed:
                print("Bootstrap admin ensured: %s" % bootstrap)


def parse_cookies(header):
    cookies = {}
    for part in (header or "").split(";"):
        part = part.strip()
        if "=" in part:
            key, _, val = part.partition("=")
            cookies[key.strip()] = val.strip()
    return cookies


class Handler(BaseHTTPRequestHandler):
    server_version = "ChamboGram/1.0"
    protocol_version = "HTTP/1.1"

    # -- plumbing ------------------------------------------------------
    def log_message(self, fmt, *args):  # keep stdout clean; log to stderr
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _send(self, resp, extra_headers=None):
        body = resp.body
        self.send_response(resp.status)
        self.send_header("Content-Type", resp.content_type)
        self.send_header("Content-Length", str(len(body)))
        # Served content is the app's own pages/files only: never sniff a
        # MIME type, never frame the app from another origin, and never
        # load anything from outside this host.
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline'; img-src 'self'; "
            "object-src 'none'")
        for key, val in resp.headers.items():
            self.send_header(key, val)
        if extra_headers:
            for key, val in extra_headers.items():
                self.send_header(key, val)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _ensure_csrf_cookie(self, cookies):
        """Double-submit CSRF token cookie (random per browser)."""
        token = cookies.get("unit_csrf")
        if token:
            return None
        token = secrets.token_hex(16)
        return ("unit_csrf=%s; Path=/; SameSite=Lax" % token, token)

    def _read_body(self):
        raw = self.headers.get("Content-Length")
        if raw is None or raw.strip() == "":
            return b""
        try:
            length = int(raw.strip())
        except ValueError:
            raise _HttpError(400, "Bad Content-Length header.")
        if length < 0:
            raise _HttpError(400, "Bad Content-Length header.")
        if length > MAX_BODY_BYTES:
            # 413 BEFORE reading: a huge declared body is never buffered.
            raise _HttpError(
                413, "Request body too large (max %d MB)."
                % (MAX_BODY_BYTES // (1024 * 1024)))
        return self.rfile.read(length) if length else b""

    def _dispatch(self, method):
        # Top-level guard: no handler exception may ever drop the
        # connection with no response. Unexpected errors become a 500
        # page (and a traceback on stderr for IT); _HttpError (bad
        # Content-Length, oversized body) becomes its own status.
        try:
            resp, csrf_hdr = self._dispatch_inner(method)
        except _HttpError as exc:
            resp = handlers.Response(exc.status,
                                     exc.message.encode("utf-8"))
            csrf_hdr = None
        except Exception:
            traceback.print_exc()
            resp = handlers.Response(
                500,
                b"Internal server error. The failure has been logged on "
                b"the server; try again, and tell IT if it repeats.")
            csrf_hdr = None
        try:
            self._send(resp, self._csrf_extra(csrf_hdr))
        except (BrokenPipeError, ConnectionResetError):
            pass  # client went away mid-response; nothing left to do

    def _dispatch_inner(self, method):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        query = urllib.parse.parse_qs(parsed.query)
        cookies = parse_cookies(self.headers.get("Cookie"))
        csrf_hdr = self._ensure_csrf_cookie(cookies)
        if csrf_hdr:
            cookies["unit_csrf"] = csrf_hdr[1]

        fields, files = {}, {}
        if method == "POST":
            body = self._read_body()
            ctype = self.headers.get("Content-Type", "")
            if ctype.startswith("multipart/form-data"):
                boundary = ""
                for seg in ctype.split(";"):
                    seg = seg.strip()
                    if seg.startswith("boundary="):
                        boundary = seg[len("boundary="):].strip().strip('"')
                try:
                    fields, files = up.parse_multipart(body, boundary)
                except ValueError as exc:
                    return (handlers.Response(400, str(exc).encode()),
                            csrf_hdr)
            else:
                fields = {k: v[0] for k, v in
                          urllib.parse.parse_qs(
                              body.decode("utf-8", "replace")).items()}

        state = self.server.app_state
        # Per-request connection (WAL + busy timeout in db.connect):
        # the global db_lock used to be held across the whole dispatch,
        # so one hung SharePoint/Power BI network call stalled every
        # user for up to 30 s. Connector I/O now runs outside any DB
        # lock; SQLite serializes concurrent writers itself.
        conn = db.connect(state.db_path)
        try:
            user = auth.get_current_user(self, conn, state.secret)
            app_ns = types.SimpleNamespace(
                conn=conn, data_dir=state.data_dir,
                upload_dir=state.upload_dir, secret=state.secret,
                sp=state.sp, pbi=state.pbi, sp_error=state.sp_error,
                pbi_error=state.pbi_error, db_lock=state.db_lock)
            ctx = handlers.Ctx(app_ns, user, query, fields, files, cookies,
                               method)

            if path in self._STATIC_FILES:
                resp = self._static(path)
            elif method == "GET":
                fn = handlers.GET_ROUTES.get(path)
                resp = fn(ctx) if fn else handlers.Response(404, b"Not found.")
            elif method == "POST":
                fn = handlers.POST_ROUTES.get(path)
                resp = fn(ctx) if fn else handlers.Response(404, b"Not found.")
            else:
                resp = handlers.Response(405, b"Method not allowed.")
            return resp, csrf_hdr
        finally:
            conn.close()

    def _csrf_extra(self, csrf_hdr):
        if csrf_hdr:
            return {"Set-Cookie": csrf_hdr[0]}
        return None

    # Static files served by the app itself (no web server needed):
    # the stylesheet and the ChamboGram icon (favicon + header mark).
    # Allowlist only — anything else under /static/ is a 404, so a
    # crafted path can never read another file off disk.
    _STATIC_FILES = {
        "/static/style.css": ("style.css", "text/css"),
        "/static/chambogram-icon.png": ("chambogram-icon.png", "image/png"),
        "/favicon.ico": ("chambogram-icon.png", "image/png"),
    }

    def _static(self, path):
        name, ctype = self._STATIC_FILES[path]
        with open(os.path.join(BASE_DIR, "static", name), "rb") as fh:
            data = fh.read()
        return handlers.Response(200, data, content_type=ctype)

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")


def _prompt_new_password():
    """Ask for a new password twice (never echoed, never stored in
    plain text). Returns the password, or None when the operator
    aborts (Ctrl-C / closed input) or the entries do not match after
    three tries. The caller decides what "None" means: --set-password
    exits without changing anything; --add-admin keeps the admin
    without a password (set it later with --set-password).
    """
    for _ in range(3):
        try:
            first = getpass.getpass("New password (at least %d characters): "
                                    % db.MIN_PASSWORD_LENGTH)
            second = getpass.getpass("Type it again to confirm: ")
        except (EOFError, KeyboardInterrupt):
            print()
            return None
        if first != second:
            print("The two passwords did not match. Try again.")
            continue
        ok, msg = db.check_password(first)
        if not ok:
            print(msg + " Try again.")
            continue
        return first
    print("Too many tries — no password was set.")
    return None


def main(argv=None):
    parser = argparse.ArgumentParser(description="ChamboGram (18 ASOG Unit Hub)")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--data-dir", default=DEFAULT_DATA_DIR)
    parser.add_argument("--reseed", action="store_true",
                        help="wipe DB and re-seed SAMPLE data")
    parser.add_argument("--dev-login", action="store_true",
                        help="enable dev login page (never on NIPR)")
    parser.add_argument("--add-admin", metavar="USERNAME",
                        help="ensure USERNAME is an admin, then exit")
    parser.add_argument("--set-password", metavar="USERNAME",
                        help="set a password for USERNAME, then exit")
    parser.add_argument("--display-name", default="",
                        help="display name for --add-admin")
    args = parser.parse_args(argv)

    if args.dev_login:
        os.environ["UNIT_DEV_LOGIN"] = "1"

    data_dir = os.path.abspath(args.data_dir)
    if args.set_password:
        conn = db.init_db(data_dir)
        if not db.get_user(conn, args.set_password):
            print("No such user: %s. Add the user first (Users & roles "
                  "page, or --add-admin)." % args.set_password,
                  file=sys.stderr)
            return 1
        password = _prompt_new_password()
        if password is None:
            print("No password was set for %s." % args.set_password)
            return 1
        ok, msg = db.set_password(conn, "system", args.set_password,
                                  password)
        print(msg)
        return 0 if ok else 1
    if args.add_admin:
        conn = db.init_db(data_dir)
        # Explicit operator recovery: this path MAY promote an existing
        # user (unlike the UNIT_BOOTSTRAP_ADMIN boot path, which is
        # create-if-missing only). Local-host access only.
        changed = db.ensure_admin(conn, args.add_admin,
                                  args.display_name or None,
                                  promote_existing=True)
        print("Admin %s %s." % (args.add_admin,
                                "ensured" if changed else "already exists"))
        if auth.password_login_enabled():
            # First-admin setup in password mode: the admin needs a
            # password to sign in at all, so ask for one now. A skipped
            # password leaves the account usable only after an admin
            # sets one (Users & roles page, or --set-password).
            password = _prompt_new_password()
            if password is not None:
                ok, msg = db.set_password(conn, "system", args.add_admin,
                                          password)
                print(msg)
            else:
                if getattr(sys, "frozen", False):
                    how = ("chambogram.exe --set-password %s "
                           "(or set-admin-password-exe.bat)"
                           % args.add_admin)
                else:
                    how = ("python3 app.py --set-password %s"
                           % args.add_admin)
                print("No password set for %s — set one later with "
                      "%s or on the Users & roles page."
                      % (args.add_admin, how))
        else:
            # CAC mode: no password is asked for, and saying nothing
            # would leave the operator thinking one was set.
            print("Password login is off (CAC mode), so no password "
                  "was asked for. If the unit uses username + password "
                  "sign-in instead, run with UNIT_AUTH_MODE=password "
                  "and set the password then (Users & roles page, or "
                  "--set-password).")
        return 0

    if args.host not in ("127.0.0.1", "::1", "localhost"):
        print("WARNING: binding a non-loopback address (%s). The app "
              "trusts X-Remote-User only from a loopback peer, so a "
              "remote client still cannot impersonate a user — but the "
              "supported deployment is 127.0.0.1 with the CAC proxy on "
              "the same host. See DEPLOY-NIPR.md Appendix A."
              % args.host, file=sys.stderr)

    state = AppState(data_dir, reseed=args.reseed)
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    server.app_state = state
    print("ChamboGram listening on http://%s:%d" % (args.host, args.port))
    print("Data dir: %s" % data_dir)
    print("Auth mode: %s" % (
        "password — username + password login (CAC header ignored)"
        if auth.password_login_enabled() else
        "CAC — reverse proxy (password login disabled)"))
    print("Dev login: %s" % ("ENABLED (dev only)" if auth.dev_login_enabled()
                             else "disabled"))
    print("SharePoint: %s" % ("CONFIG ERROR: %s" % state.sp_error
                              if state.sp_error else
                              "configured" if state.sp else "not configured"))
    print("Power BI: %s" % ("CONFIG ERROR: %s" % state.pbi_error
                            if state.pbi_error else
                            "configured" if state.pbi else "not configured"))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
