"""Authentication seam.

Production auth is CAC login, which CANNOT be verified in this environment.
This module is the single seam where identity is established:

    get_current_user(request) -> user dict or None

Production path (default): a CAC-terminating reverse proxy on the SAME
host sits in front of the app and passes the authenticated identity in
the X-Remote-User header (DoD EDIPI / username). The app binds
127.0.0.1, so only that local proxy can reach it, and the header is
trusted only from a loopback TCP peer — a remote client that reaches
the app directly cannot impersonate anyone with a forged header.
The app looks that username up in the local users table for its role. An unknown proxy user is treated as a viewer (read-only)
rather than being denied outright -- see DEPLOY-NIPR.md.

Dev path: a dev-mode login page (username + role select) that is CLEARLY
labeled "DEV LOGIN - NOT FOR PRODUCTION" and is DISABLED unless the
UNIT_DEV_LOGIN=1 environment variable is set. Default OFF in any packaged
config. Never enable it on NIPR.

Local-password path (UNIT_AUTH_MODE=password): a production login page
(username + password) for units that cannot use CAC. Passwords are
stored hashed only (stdlib scrypt, per-user salt — see db.py); there is
no default password anywhere. Which mode is active is chosen EXPLICITLY
by configuration, never by auto-detection:

    UNIT_AUTH_MODE=cac       (default) CAC via the reverse proxy only.
                             The password login page is disabled and
                             password sessions are ignored.
    UNIT_AUTH_MODE=password  Username + password login only. The CAC
                             proxy header is IGNORED entirely, so a
                             forged header cannot bypass the password.

The two modes never mix: in CAC mode the password login cannot become a
back door around CAC, and in password mode the proxy header cannot
become a back door around the password. The dev login page is a
separate testing-only path (UNIT_DEV_LOGIN=1) and works in either mode
while it is on; it must stay OFF on NIPR.

Sessions: simple HMAC-signed cookie (stdlib hmac). The secret comes from
the UNIT_SECRET environment variable, or is generated once and stored in
data/secret.key (mode 0600) on first run. Every session carries its
source ("dev" or "password") in the signed payload, and is re-validated
against the users table on every request: the role comes from the DB,
never from the signed payload, a session for a removed or DISABLED user
is rejected, and a session is only honoured in the mode that issued it.

Roles are enforced server-side on every mutating endpoint (see handlers.py).
Viewer = read-only.
"""
import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from datetime import datetime, timedelta, timezone

import db

SESSION_COOKIE = "unit_session"
SESSION_TTL_SECONDS = 12 * 3600
PROXY_USER_HEADER = "X-Remote-User"


def dev_login_enabled():
    return os.environ.get("UNIT_DEV_LOGIN", "").strip() == "1"


def auth_mode():
    """Active auth mode: 'password' or 'cac'.

    Explicit only: UNIT_AUTH_MODE=password selects local password
    login; anything else (unset, empty, or any other value) is CAC.
    There is no auto-detection and no fallback — a misconfigured
    value lands on CAC, never on an unintended password login.
    """
    return ("password"
            if os.environ.get("UNIT_AUTH_MODE", "").strip().lower()
            == "password" else "cac")


def password_login_enabled():
    return auth_mode() == "password"


def load_secret(data_dir):
    """Secret from env, else a generated file in the data dir (0600)."""
    env = os.environ.get("UNIT_SECRET", "").strip()
    if env:
        return env.encode("utf-8")
    os.makedirs(data_dir, exist_ok=True)
    path = os.path.join(data_dir, "secret.key")
    if os.path.exists(path):
        with open(path, "rb") as fh:
            data = fh.read().strip()
        if data:
            return data
        # Empty file (e.g. created by a failed write): regenerate below
        # instead of returning an empty secret that signs nothing.
    secret = secrets.token_hex(32).encode("utf-8")
    with open(path, "wb") as fh:
        fh.write(secret)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return secret


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def make_session(secret, username, role, display_name="", source="dev"):
    """Sign a session. ``source`` is 'dev' (dev login page) or
    'password' (local password login); it is part of the signed
    payload, and get_current_user only honours a session in the mode
    that issued it. Default 'dev' keeps existing callers working.
    """
    payload = {
        "u": username,
        "r": role,
        "d": display_name,
        "s": source,
        "csrf": secrets.token_hex(16),
        "exp": int(time.time()) + SESSION_TTL_SECONDS,
    }
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    sig = hmac.new(secret, raw, hashlib.sha256).digest()
    return _b64(raw) + "." + _b64(sig)


def parse_session(secret, cookie_value):
    """Return the session payload dict, or None if invalid/expired."""
    if not cookie_value:
        return None
    try:
        raw_b64, sig_b64 = cookie_value.split(".", 1)
        raw = _unb64(raw_b64)
        sig = _unb64(sig_b64)
    except Exception:
        return None
    expected = hmac.new(secret, raw, hashlib.sha256).digest()
    if not hmac.compare_digest(expected, sig):
        return None
    try:
        payload = json.loads(raw.decode("utf-8"))
    except Exception:
        return None
    if not isinstance(payload, dict):
        # A validly-signed non-dict JSON payload (list, string, number)
        # must be rejected, not crash on payload.get(...).
        return None
    if payload.get("exp", 0) < int(time.time()):
        return None
    if payload.get("r") not in db.ROLES:
        return None
    # Sessions issued before the source field existed carry no "s";
    # they are dev sessions (password sessions never existed then).
    if payload.get("s", "dev") not in ("dev", "password"):
        return None
    return payload


def _peer_is_loopback(handler):
    """True when the TCP peer is the local host (or unknown, e.g. tests).

    The CAC proxy runs on the same host as the app (see DEPLOY-NIPR.md),
    so X-Remote-User is only trusted from a loopback peer. A remote peer
    that reaches the app directly (mis-bound to 0.0.0.0, proxy bypassed)
    cannot impersonate anyone with a forged header.
    """
    addr = getattr(handler, "client_address", None)
    if not addr:
        return True
    return addr[0] in ("127.0.0.1", "::1")


def get_current_user(handler, conn, secret):
    """Resolve the current user for a request.

    handler: the BaseHTTPRequestHandler (gives .headers and .headers Cookie).
    Returns {"username", "display_name", "role", "source", "csrf"} or None.

    Mode precedence (explicit, never mixed):
    - Password mode (UNIT_AUTH_MODE=password): only password sessions
      count. The CAC proxy header is IGNORED entirely — a forged
      header cannot bypass the password login.
    - CAC mode (default): only the CAC proxy header counts, plus dev
      sessions while dev login is on. Password sessions are ignored,
      so the password login cannot become a back door around CAC.
    - Dev sessions (UNIT_DEV_LOGIN=1, testing only) work in either
      mode while dev login is on; turning it off kills them at once.

    Every session is re-validated against the users table on every
    request: the role comes from the DB, never from the signed payload,
    and a session for a removed or DISABLED user is rejected. A CAC
    identity for a disabled user is likewise rejected (never a viewer).
    """
    # 1. Session cookie. Only honoured when it belongs to the active
    # mode (or to dev login, while that testing flag is on).
    cookie = _cookie_value(handler.headers.get("Cookie") or "", SESSION_COOKIE)
    payload = parse_session(secret, cookie)
    if payload:
        source = payload.get("s", "dev")
        if source == "password" and password_login_enabled():
            row = db.get_user(conn, payload["u"])
            if row is None or db.is_disabled(row):
                # Removed or disabled: session is dead. Do not fall
                # through to the proxy header.
                return None
            return {
                "username": row["username"],
                "display_name": row["display_name"],
                "role": row["role"],
                "source": "password",
                "csrf": payload.get("csrf", ""),
            }
        if source == "dev" and dev_login_enabled():
            row = db.get_user(conn, payload["u"])
            if row is None or db.is_disabled(row):
                # User was removed (or disabled): session is dead.
                # Do not fall through to the proxy header.
                return None
            return {
                "username": row["username"],
                "display_name": row["display_name"],
                "role": row["role"],
                "source": "dev",
                "csrf": payload.get("csrf", ""),
            }
        if password_login_enabled():
            # Password mode and this session is not a password session:
            # dead. There is no proxy path to fall through to.
            return None
        # CAC mode: a session that does not apply (e.g. a password
        # session, or a dev session while dev login is off) is ignored
        # and we fall through to the proxy header (production path).
    # 2. Password mode: no proxy path at all.
    if password_login_enabled():
        return None
    # 3. CAC reverse-proxy header (production path). Trusted only from a
    # loopback peer — the proxy runs on this host; see _peer_is_loopback.
    if not _peer_is_loopback(handler):
        return None
    remote = (handler.headers.get(PROXY_USER_HEADER) or "").strip()
    if remote:
        row = db.get_user(conn, remote)
        if row:
            if db.is_disabled(row):
                # A disabled account cannot sign in by any path — not
                # even as a viewer.
                return None
            return {"username": row["username"],
                    "display_name": row["display_name"],
                    "role": row["role"], "source": "proxy", "csrf": ""}
        # Unknown proxy identity: read-only viewer, never an error page.
        return {"username": remote, "display_name": remote,
                "role": "viewer", "source": "proxy", "csrf": ""}
    return None


def _cookie_value(cookie_header, name):
    for part in cookie_header.split(";"):
        part = part.strip()
        if part.startswith(name + "="):
            return part[len(name) + 1:]
    return ""


def session_expiry_header():
    exp = datetime.now(timezone.utc) + timedelta(seconds=SESSION_TTL_SECONDS)
    return exp.strftime("%a, %d %b %Y %H:%M:%S GMT")
