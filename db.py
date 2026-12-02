"""Database layer: SQLite schema, seeding, queries, audit log.

Stdlib only. All data lives in a single SQLite file under the data dir.
Every mutating operation in this module writes an audit row.
"""
import csv
import hashlib
import hmac
import io
import os
import re
import secrets
import sqlite3
import time
from datetime import date as _date, datetime, timezone

STATUSES = ["PRESENT", "ACCOUNTED-ELSEWHERE", "UNACCOUNTED", "ON LEAVE", "TDY"]
STATUS_LABELS = {
    "PRESENT": "Present",
    "ACCOUNTED-ELSEWHERE": "Accounted elsewhere",
    "UNACCOUNTED": "Unaccounted",
    "ON LEAVE": "On leave",
    "TDY": "TDY",
}
ROLES = ["admin", "editor", "viewer"]
ROLE_LABELS = {"admin": "Admin", "editor": "Editor", "viewer": "Viewer"}

ALLOWED_EXTS = {"pdf", "png", "jpg", "jpeg", "gif", "txt", "docx", "xlsx", "pptx", "csv"}
MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MB

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT UNIQUE NOT NULL,
    display_name TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('admin','editor','viewer')),
    created_at TEXT NOT NULL,
    password_hash TEXT NOT NULL DEFAULT '',
    disabled INTEGER NOT NULL DEFAULT 0,
    failed_attempts INTEGER NOT NULL DEFAULT 0,
    locked_until INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS people (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    rank TEXT NOT NULL DEFAULT '',
    section TEXT NOT NULL DEFAULT '',
    contact TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'UNACCOUNTED'
        CHECK (status IN ('PRESENT','ACCOUNTED-ELSEWHERE','UNACCOUNTED','ON LEAVE','TDY')),
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    event_date TEXT NOT NULL,
    location TEXT NOT NULL DEFAULT '',
    created_by TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS milestones (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    due_date TEXT NOT NULL DEFAULT '',
    done INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS taskings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    owner_id INTEGER REFERENCES people(id) ON DELETE SET NULL,
    due_date TEXT NOT NULL DEFAULT '',
    done INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS announcements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    body TEXT NOT NULL DEFAULT '',
    date TEXT NOT NULL,
    author TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS uploads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    stored_name TEXT NOT NULL,
    original_name TEXT NOT NULL,
    mime TEXT NOT NULL DEFAULT 'application/octet-stream',
    size INTEGER NOT NULL DEFAULT 0,
    kind TEXT NOT NULL DEFAULT 'document'
        CHECK (kind IN ('document','attachment')),
    owner_type TEXT CHECK (owner_type IN ('person','event')),
    owner_id INTEGER,
    uploader TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS vehicles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    identifier TEXT NOT NULL UNIQUE,
    vtype TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'available'
        CHECK (status IN ('available','maintenance','deployed')),
    assignee_id INTEGER REFERENCES people(id) ON DELETE SET NULL,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS equipment (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item TEXT NOT NULL,
    quantity INTEGER NOT NULL DEFAULT 1 CHECK (quantity >= 0),
    status TEXT NOT NULL DEFAULT 'available'
        CHECK (status IN ('available','maintenance','deployed','shortage')),
    location TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
-- SharePoint auto-discovery mapping: which discovered library feeds which
-- dashboard domain. Admin corrections persist here. domain '' = unmapped
-- (listed for review, never forced into a card); ignored = hidden.
CREATE TABLE IF NOT EXISTS sp_mappings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    library_id TEXT NOT NULL,
    library_name TEXT NOT NULL,
    domain TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'mapped'
        CHECK (status IN ('mapped','ignored')),
    updated_at TEXT NOT NULL,
    UNIQUE(library_id)
);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    target_type TEXT NOT NULL DEFAULT '',
    target_id INTEGER,
    details TEXT NOT NULL DEFAULT ''
);
-- In / out-processing + TDY movements: one row per form submission on a
-- person's record. Submitting a movement also updates that person's
-- accountability status (see MOVEMENT_STATUS below). The latest row
-- per person is what the muster view and dashboard show as "due back".
CREATE TABLE IF NOT EXISTS movements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    person_id INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    mtype TEXT NOT NULL
        CHECK (mtype IN ('in','out','tdy','leave')),
    departed_date TEXT NOT NULL,
    return_date TEXT NOT NULL DEFAULT '',
    gov INTEGER NOT NULL DEFAULT 0,
    reachable INTEGER NOT NULL DEFAULT 0,
    contact TEXT NOT NULL DEFAULT '',
    destination TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    created_by TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
"""


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(db_path):
    # check_same_thread=False because the ThreadingHTTPServer serves each
    # request on its own thread. Each request gets its own connection
    # (see app.py); WAL + a busy timeout let concurrent readers/writers
    # serialize in SQLite instead of stalling on one global lock.
    conn = sqlite3.connect(db_path, check_same_thread=False, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def valid_date(value):
    """True only for a real calendar date in strict YYYY-MM-DD form."""
    if not isinstance(value, str) or not _DATE_RE.match(value):
        return False
    try:
        _date.fromisoformat(value)
    except ValueError:
        return False
    return True


def init_db(data_dir, reseed=False):
    """Create data dir + DB; seed with SAMPLE data on first run or --reseed."""
    os.makedirs(data_dir, exist_ok=True)
    db_path = os.path.join(data_dir, "unit.db")
    fresh = reseed or not os.path.exists(db_path)
    if reseed and os.path.exists(db_path):
        os.remove(db_path)
    conn = connect(db_path)
    conn.executescript(SCHEMA)
    # Existing databases (created before password login) lack the new
    # users columns: add them in place. Fresh DBs already have them via
    # SCHEMA, so this is a no-op there. Old rows keep working — the new
    # columns default to "no password set / enabled / never locked".
    _migrate_users(conn)
    if fresh:
        seed(conn)
    conn.commit()
    return conn


# Columns added for local password login (see _migrate_users). The
# CREATE TABLE in SCHEMA carries them for fresh DBs; this map is the
# migration for DBs created by an earlier version.
_USER_COLUMNS = {
    "password_hash": "TEXT NOT NULL DEFAULT ''",
    "disabled": "INTEGER NOT NULL DEFAULT 0",
    "failed_attempts": "INTEGER NOT NULL DEFAULT 0",
    "locked_until": "INTEGER NOT NULL DEFAULT 0",
}


def _migrate_users(conn):
    existing = {row[1] for row in
                conn.execute("PRAGMA table_info(users)")}
    for column, decl in _USER_COLUMNS.items():
        if column not in existing:
            conn.execute("ALTER TABLE users ADD COLUMN %s %s"
                         % (column, decl))
    conn.commit()


def seed(conn):
    """Clearly-marked SAMPLE data only. Fake names; wipe before real use."""
    ts = now_iso()
    # --- Users. Jeremy Davis is the initial administrator (seed, replaceable
    # by IT at setup). Multiple admins are supported by design. ---
    users = [
        ("jeremy.davis", "Jeremy Davis", "admin"),
        ("sample.editor", "Sample Editor", "editor"),
        ("sample.viewer", "Sample Viewer", "viewer"),
    ]
    for username, display, role in users:
        conn.execute(
            "INSERT OR IGNORE INTO users (username, display_name, role, created_at)"
            " VALUES (?,?,?,?)",
            (username, display, role, ts),
        )
    # --- Roster (fake names, sample sections) ---
    people = [
        ("Sample Airman", "SrA", "Operations", "sample.airman@example.local", "PRESENT"),
        ("Jane Sample", "SSgt", "Operations", "jane.sample@example.local", "PRESENT"),
        ("John Sample", "TSgt", "Support", "john.sample@example.local", "ON LEAVE"),
        ("Alex Sample", "A1C", "Support", "alex.sample@example.local", "TDY"),
        ("Pat Sample", "MSgt", "Leadership", "pat.sample@example.local", "ACCOUNTED-ELSEWHERE"),
        ("Sam Sample", "Amn", "Operations", "sam.sample@example.local", "UNACCOUNTED"),
    ]
    for name, rank, section, contact, status in people:
        conn.execute(
            "INSERT INTO people (name, rank, section, contact, status, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?)",
            (name, rank, section, contact, status, ts, ts),
        )
    # --- Events ---
    events = [
        ("Sample Dining-Out", "Sample annual dining-out event.",
         "2027-03-15", "Base Club", "jeremy.davis"),
        ("Sample Change of Command", "Sample change of command ceremony.",
         "2027-02-01", "Parade Field", "jeremy.davis"),
    ]
    event_ids = []
    for title, desc, date, loc, by in events:
        cur = conn.execute(
            "INSERT INTO events (title, description, event_date, location, created_by, created_at)"
            " VALUES (?,?,?,?,?,?)",
            (title, desc, date, loc, by, ts),
        )
        event_ids.append(cur.lastrowid)
    conn.execute(
        "INSERT INTO milestones (event_id, title, due_date, done) VALUES (?,?,?,?)",
        (event_ids[0], "Book the venue", "2027-01-15", 1),
    )
    conn.execute(
        "INSERT INTO milestones (event_id, title, due_date, done) VALUES (?,?,?,?)",
        (event_ids[0], "Finalize guest list", "2027-02-15", 0),
    )
    conn.execute(
        "INSERT INTO taskings (event_id, title, owner_id, due_date, done)"
        " VALUES (?,?,?,?,?)",
        (event_ids[0], "Coordinate catering", 2, "2027-02-01", 0),
    )
    conn.execute(
        "INSERT INTO taskings (event_id, title, owner_id, due_date, done)"
        " VALUES (?,?,?,?,?)",
        (event_ids[1], "Draft ceremony script", 3, "2027-01-10", 0),
    )
    # --- Announcements ---
    announcements = [
        ("Sample announcement: PT test window",
         "Sample: the next PT test window opens in February. See your section lead.",
         "2026-12-02", "Jeremy Davis"),
        ("Sample announcement: holiday schedule",
         "Sample: holiday schedule will be posted by the end of the week.",
         "2026-12-01", "Jeremy Davis"),
    ]
    for title, body, date, author in announcements:
        conn.execute(
            "INSERT INTO announcements (title, body, date, author, created_at)"
            " VALUES (?,?,?,?,?)",
            (title, body, date, author, ts),
        )
    # --- Vehicles (sample) ---
    vehicles = [
        ("SAMPLE-01", "HMMWV", "available", None),
        ("SAMPLE-02", "LMTV", "maintenance", None),
        ("SAMPLE-03", "Pickup", "deployed", 2),
    ]
    for ident, vtype, status, assignee in vehicles:
        conn.execute(
            "INSERT INTO vehicles (identifier, vtype, status, assignee_id,"
            " notes, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
            (ident, vtype, status, assignee, "Sample vehicle.", ts, ts),
        )
    # --- Equipment (sample) ---
    equipment = [
        ("Sample radio set", 12, "available", "Supply room"),
        ("Sample generator", 2, "maintenance", "Motor pool"),
        ("Sample tent", 8, "available", "Supply room"),
    ]
    for item, qty, status, loc in equipment:
        conn.execute(
            "INSERT INTO equipment (item, quantity, status, location,"
            " created_at, updated_at) VALUES (?,?,?,?,?,?)",
            (item, qty, status, loc, ts, ts),
        )
    conn.commit()


# ---------------------------------------------------------------- audit
def audit(conn, actor, action, target_type="", target_id=None, details=""):
    conn.execute(
        "INSERT INTO audit (ts, actor, action, target_type, target_id, details)"
        " VALUES (?,?,?,?,?,?)",
        (now_iso(), actor, action, target_type, target_id, details),
    )
    conn.commit()


# ---------------------------------------------------------------- users / roles
def list_users(conn):
    return conn.execute("SELECT * FROM users ORDER BY role, display_name").fetchall()


def get_user(conn, username):
    return conn.execute(
        "SELECT * FROM users WHERE username = ?", (username,)
    ).fetchone()


def count_admins(conn):
    """Number of ENABLED admins.

    Disabled admins do not count: the last-admin guard (remove,
    demote, disable) must never strand the unit with zero admins who
    can actually sign in. A disabled admin is not an admin for this
    purpose — counting them is what let two admins be disabled one
    after the other until none were left.
    """
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM users"
        " WHERE role = 'admin' AND disabled = 0"
    ).fetchone()
    return row["n"]


def add_user(conn, actor, username, display_name, role, password=None):
    """Add a user. Returns (ok, message).

    ``password`` is optional: when given it is validated and stored
    hashed (see set_password); a user added without one cannot log in
    with a password until an admin sets one for them.
    """
    if role not in ROLES:
        return False, "Invalid role."
    username = username.strip()
    if not username:
        return False, "Username is required."
    if get_user(conn, username):
        return False, "User already exists."
    if password:
        ok, msg = check_password(password)
        if not ok:
            return False, msg
    conn.execute(
        "INSERT INTO users (username, display_name, role, created_at,"
        " password_hash) VALUES (?,?,?,?,?)",
        (username, display_name.strip() or username, role, now_iso(),
         hash_password(password) if password else ""),
    )
    audit(conn, actor, "user.add", "user", None,
          "Added user %s (%s) as %s%s" % (username, display_name, role,
                                          " with a password" if password
                                          else ""))
    conn.commit()
    return True, "User %s added as %s." % (username, role)


def set_user_role(conn, actor, username, new_role):
    """Change a user's role. Refuses to demote the LAST ENABLED admin.

    A disabled admin is exempt: demoting one cannot strand the unit
    (the enabled-admin count is unchanged), so the guard must not
    trap cleanup of a disabled ex-admin."""
    if new_role not in ROLES:
        return False, "Invalid role."
    user = get_user(conn, username)
    if not user:
        return False, "User not found."
    if (user["role"] == "admin" and new_role != "admin"
            and not is_disabled(user) and count_admins(conn) <= 1):
        return False, ("Refused: %s is the last admin. Add another admin first, "
                       "then demote." % username)
    conn.execute("UPDATE users SET role = ? WHERE username = ?",
                 (new_role, username))
    audit(conn, actor, "user.role", "user", user["id"],
          "Changed role of %s from %s to %s" % (username, user["role"], new_role))
    conn.commit()
    return True, "Role of %s changed to %s." % (username, new_role)


def remove_user(conn, actor, username):
    """Remove a user. Refuses to remove the LAST ENABLED admin.

    A disabled admin is exempt: removing one cannot strand the unit
    (the enabled-admin count is unchanged)."""
    user = get_user(conn, username)
    if not user:
        return False, "User not found."
    if (user["role"] == "admin" and not is_disabled(user)
            and count_admins(conn) <= 1):
        return False, ("Refused: %s is the last admin. Add another admin first, "
                       "then remove." % username)
    conn.execute("DELETE FROM users WHERE username = ?", (username,))
    audit(conn, actor, "user.remove", "user", user["id"],
          "Removed user %s (%s)" % (username, user["role"]))
    conn.commit()
    return True, "User %s removed." % username


def ensure_admin(conn, username, display_name=None, promote_existing=False):
    """Ensure a user is an admin.

    Default (bootstrap path, UNIT_BOOTSTRAP_ADMIN / AppState): create the
    user as an admin ONLY if they do not exist yet — an existing user is
    never promoted. That makes the env-var bootstrap one-shot setup: it
    cannot silently undo a handover by re-promoting a demoted admin on
    every restart. Remove the variable after first use (DEPLOY-NIPR.md).

    The explicit recovery path (``python3 app.py --add-admin``) passes
    promote_existing=True: a deliberate, audited, local-host operator
    action that may promote an existing user. That is the only promote
    path. Returns True if a change was made.
    """
    user = get_user(conn, username)
    if user and user["role"] == "admin":
        return False
    if user:
        if not promote_existing:
            return False
        conn.execute("UPDATE users SET role = 'admin' WHERE username = ?",
                     (username,))
    else:
        conn.execute(
            "INSERT INTO users (username, display_name, role, created_at)"
            " VALUES (?,?, 'admin', ?)",
            (username, display_name or username, now_iso()),
        )
    audit(conn, "system", "user.admin.ensure", "user", None,
          "Ensured admin rights for %s" % username)
    conn.commit()
    return True


# ---------------------------------------------------------------- passwords
# Local password login (UNIT_AUTH_MODE=password). Hashed only, stdlib
# hashlib.scrypt with a per-user random salt. Passwords are never stored
# in plaintext, never reversible, never written to the audit log or any
# other log — audit rows record only that a password was set/reset.
MIN_PASSWORD_LENGTH = 8
MAX_FAILED_LOGINS = 5
LOCKOUT_SECONDS = 15 * 60
_SCRYPT_N = 16384
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 32


def hash_password(password):
    """Hash a password: 'scrypt$n$r$p$<salt hex>$<hash hex>'."""
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt,
                        n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P,
                        dklen=_SCRYPT_DKLEN)
    return "scrypt$%d$%d$%d$%s$%s" % (
        _SCRYPT_N, _SCRYPT_R, _SCRYPT_P,
        salt.hex(), dk.hex())


def verify_password(password, stored):
    """True only if password matches the stored scrypt hash.

    Constant-time comparison; any malformed/empty stored value (e.g. a
    user with no password set) simply fails. Never raises on bad input.
    """
    if not password or not stored:
        return False
    try:
        kind, n, r, p, salt_hex, hash_hex = stored.split("$")
        if kind != "scrypt":
            return False
        dk = hashlib.scrypt(password.encode("utf-8"),
                            salt=bytes.fromhex(salt_hex),
                            n=int(n), r=int(r), p=int(p),
                            dklen=len(bytes.fromhex(hash_hex)))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(dk.hex(), hash_hex)


def check_password(password):
    """Password policy: at least MIN_PASSWORD_LENGTH characters.

    Deliberately short: this is a unit-internal app, not a public
    service. Returns (ok, message).
    """
    if not password or len(password) < MIN_PASSWORD_LENGTH:
        return False, ("Password must be at least %d characters long."
                       % MIN_PASSWORD_LENGTH)
    return True, ""


def set_password(conn, actor, username, password):
    """Set (or reset) a user's password. Clears any lockout, so a reset
    by an admin also unlocks the account. Returns (ok, message)."""
    user = get_user(conn, username)
    if not user:
        return False, "User not found."
    ok, msg = check_password(password)
    if not ok:
        return False, msg
    conn.execute(
        "UPDATE users SET password_hash = ?, failed_attempts = 0,"
        " locked_until = 0 WHERE username = ?",
        (hash_password(password), username))
    audit(conn, actor, "user.password.set", "user", user["id"],
          "Password set for %s" % username)
    conn.commit()
    return True, "Password set for %s." % username


def account_locked(row):
    """True when the row's lockout is still in effect."""
    if row is None or "locked_until" not in row.keys():
        return False
    return (row["locked_until"] or 0) > int(time.time())


def record_failed_login(conn, username):
    """Count a failed password attempt. At MAX_FAILED_LOGINS the account
    locks for LOCKOUT_SECONDS. Returns True when the account is now
    locked. Unknown usernames have no row to count against: nothing
    is recorded for them (the caller still shows the generic error).

    A previous lockout that has already EXPIRED does not carry over:
    the count restarts at 0, so one wrong password after the 15
    minutes does not re-lock the account at once.
    """
    row = get_user(conn, username)
    if not row:
        return False
    now = int(time.time())
    locked_until = row["locked_until"] or 0
    if locked_until and locked_until <= now:
        # Expired lockout: start the count over.
        attempts = 0
        locked_until = 0
    else:
        attempts = (row["failed_attempts"] or 0)
    attempts += 1
    if attempts >= MAX_FAILED_LOGINS:
        locked_until = now + LOCKOUT_SECONDS
    conn.execute(
        "UPDATE users SET failed_attempts = ?, locked_until = ?"
        " WHERE username = ?",
        (attempts, locked_until, username))
    conn.commit()
    return locked_until > now


def record_successful_login(conn, username):
    """A good login clears the failure count and any lockout."""
    conn.execute(
        "UPDATE users SET failed_attempts = 0, locked_until = 0"
        " WHERE username = ?",
        (username,))
    conn.commit()


def is_disabled(row):
    """True when the users row is flagged disabled (tolerates rows from
    a pre-migration database that lack the column)."""
    if row is None or "disabled" not in row.keys():
        return False
    return bool(row["disabled"])


def set_user_disabled(conn, actor, username, disabled):
    """Disable or re-enable an account. A disabled account cannot log
    in, and any live session dies on the next request (sessions are
    re-validated against the users table every request). Refuses to
    disable the LAST admin, same as remove/demote. Re-enabling also
    clears any lockout. Returns (ok, message)."""
    user = get_user(conn, username)
    if not user:
        return False, "User not found."
    if is_disabled(user) == bool(disabled):
        # Already in the requested state: a no-op, not a refusal.
        # (Without this, re-disabling an already-disabled admin would
        # trip the last-admin guard below for no reason.)
        return True, "Account %s is already %s." % (
            username, "disabled" if disabled else "enabled")
    if disabled and user["role"] == "admin" and count_admins(conn) <= 1:
        return False, ("Refused: %s is the last admin. Add another admin first, "
                       "then disable." % username)
    conn.execute(
        "UPDATE users SET disabled = ?, failed_attempts = 0,"
        " locked_until = 0 WHERE username = ?",
        (1 if disabled else 0, username))
    audit(conn, actor, "user.disabled" if disabled else "user.enabled",
          "user", user["id"],
          "%s account %s" % ("Disabled" if disabled else "Enabled", username))
    conn.commit()
    return True, "Account %s %s." % (
        username, "disabled" if disabled else "enabled")


# ---------------------------------------------------------------- movements
# In / out-processing + TDY form (one row per submission on a person's
# record). Submitting a movement updates the person's accountability
# status automatically — the app's EXISTING statuses only, never new
# ones. The latest movement per person is what the muster view and
# dashboard show as "due back".
MOVEMENT_TYPES = ["in", "out", "tdy", "leave"]
MOVEMENT_LABELS = {"in": "In-processing", "out": "Out-processing",
                   "tdy": "TDY", "leave": "Leave"}
MOVEMENT_STATUS = {"in": "PRESENT", "out": "ACCOUNTED-ELSEWHERE",
                   "tdy": "TDY", "leave": "ON LEAVE"}
# Statuses that mean "this person is away": their latest movement's
# return date is what the muster view watches for overdue returns.
AWAY_STATUSES = ("TDY", "ON LEAVE", "ACCOUNTED-ELSEWHERE")


def add_movement(conn, actor, person_id, mtype, departed_date,
                 return_date, gov, reachable, contact, destination,
                 notes):
    """Record a movement and update the person's status to match.

    Required: a real person, a known type, a real departed date.
    Return date is optional; when given it must be a real date on or
    after the departed date. Returns (movement_id, message) or
    (None, message) on failure. Writes two audit rows: person.status
    (via set_status) and movement.add.
    """
    person = get_person(conn, person_id)
    if not person:
        return None, "Person not found."
    if mtype not in MOVEMENT_TYPES:
        return None, "Unknown movement type."
    departed_date = (departed_date or "").strip()
    if not valid_date(departed_date):
        return None, "Departed date is required (a real date, YYYY-MM-DD)."
    return_date = (return_date or "").strip()
    if return_date:
        if not valid_date(return_date):
            return None, "Return date must be a real date (YYYY-MM-DD)."
        if return_date < departed_date:
            return None, ("Return date cannot be before the departed date.")
    new_status = MOVEMENT_STATUS[mtype]
    cur = conn.execute(
        "INSERT INTO movements (person_id, mtype, departed_date,"
        " return_date, gov, reachable, contact, destination, notes,"
        " created_by, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (person_id, mtype, departed_date, return_date,
         1 if gov else 0, 1 if reachable else 0,
         (contact or "").strip(), (destination or "").strip(),
         (notes or "").strip(), actor, now_iso()),
    )
    audit(conn, actor, "movement.add", "movement", cur.lastrowid,
          "%s: %s, departed %s%s%s" % (
              person["name"], MOVEMENT_LABELS[mtype], departed_date,
              (", due back %s" % return_date) if return_date else "",
              (", destination %s" % destination.strip())
              if destination.strip() else ""))
    ok, status_msg = set_status(conn, actor, person_id, new_status)
    conn.commit()
    return cur.lastrowid, "Recorded %s for %s — status set to %s." % (
        MOVEMENT_LABELS[mtype], person["name"],
        STATUS_LABELS[new_status])


def list_movements(conn, person_id):
    """All movements for one person, newest first."""
    return conn.execute(
        "SELECT * FROM movements WHERE person_id = ?"
        " ORDER BY departed_date DESC, id DESC",
        (person_id,),
    ).fetchall()


def latest_movement(conn, person_id):
    """The person's most recent movement, or None."""
    return conn.execute(
        "SELECT * FROM movements WHERE person_id = ?"
        " ORDER BY departed_date DESC, id DESC LIMIT 1",
        (person_id,),
    ).fetchone()


def people_out(conn, today):
    """Everyone currently away, with their latest movement.

    Returns a list of (person, movement_or_None, overdue) for every
    person whose status is an away status. Overdue means the latest
    movement has a return date that has already passed — the person
    was due back and has not been marked back. A person with no
    movement (status set by hand on the muster page) has no return
    date and is never flagged overdue.
    """
    out = []
    for p in list_people(conn):
        if p["status"] not in AWAY_STATUSES:
            continue
        m = latest_movement(conn, p["id"])
        overdue = bool(m and m["return_date"] and m["return_date"] < today)
        out.append((p, m, overdue))
    return out


def overdue_returns(conn, today):
    """[(person, movement)] for everyone past their due-back date."""
    return [(p, m) for (p, m, overdue) in people_out(conn, today)
            if overdue]


# ---------------------------------------------------------------- people / muster
def list_people(conn):
    return conn.execute("SELECT * FROM people ORDER BY section, rank, name").fetchall()


def get_person(conn, person_id):
    return conn.execute(
        "SELECT * FROM people WHERE id = ?", (person_id,)
    ).fetchone()


def muster_counts(conn):
    rows = conn.execute(
        "SELECT status, COUNT(*) AS n FROM people GROUP BY status"
    ).fetchall()
    counts = {s: 0 for s in STATUSES}
    for row in rows:
        counts[row["status"]] = row["n"]
    counts["TOTAL"] = sum(counts.values())
    return counts


def set_status(conn, actor, person_id, new_status):
    """Set one person's accountability status. Returns (ok, message)."""
    if new_status not in STATUSES:
        return False, "Invalid status."
    person = get_person(conn, person_id)
    if not person:
        return False, "Person not found."
    old = person["status"]
    conn.execute(
        "UPDATE people SET status = ?, updated_at = ? WHERE id = ?",
        (new_status, now_iso(), person_id),
    )
    audit(conn, actor, "person.status", "person", person_id,
          "%s: %s -> %s" % (person["name"], old, new_status))
    conn.commit()
    return True, "%s marked %s." % (person["name"], STATUS_LABELS[new_status])


def add_person(conn, actor, name, rank, section, contact, status="UNACCOUNTED"):
    if not name.strip():
        return None, "Name is required."
    if status not in STATUSES:
        status = "UNACCOUNTED"
    ts = now_iso()
    cur = conn.execute(
        "INSERT INTO people (name, rank, section, contact, status, created_at, updated_at)"
        " VALUES (?,?,?,?,?,?,?)",
        (name.strip(), rank.strip(), section.strip(), contact.strip(),
         status, ts, ts),
    )
    audit(conn, actor, "person.add", "person", cur.lastrowid,
          "Added %s (%s, %s)" % (name.strip(), rank.strip(), section.strip()))
    conn.commit()
    return cur.lastrowid, "Added %s." % name.strip()


def _delete_owner_uploads(conn, owner_type, owner_id, upload_dir=None):
    """Delete an owner's attachment rows; return their stored filenames.

    The caller removes the files from disk after the DB commit (same
    pattern docs_delete uses). Files are only removed when upload_dir is
    given; without it the rows are still deleted.
    """
    rows = list_attachments(conn, owner_type, owner_id)
    stored = [r["stored_name"] for r in rows if r["stored_name"]]
    conn.execute(
        "DELETE FROM uploads WHERE kind = 'attachment' AND owner_type = ?"
        " AND owner_id = ?",
        (owner_type, owner_id),
    )
    return stored


def _remove_upload_files(upload_dir, stored_names):
    if not upload_dir:
        return
    for name in stored_names:
        if not name or name != os.path.basename(name):
            continue
        path = os.path.join(upload_dir, name)
        try:
            if os.path.exists(path):
                os.remove(path)
        except OSError:
            pass


def delete_person(conn, actor, person_id, upload_dir=None):
    person = get_person(conn, person_id)
    if not person:
        return False, "Person not found."
    stored = _delete_owner_uploads(conn, "person", person_id, upload_dir)
    conn.execute("DELETE FROM people WHERE id = ?", (person_id,))
    audit(conn, actor, "person.delete", "person", person_id,
          "Removed %s" % person["name"])
    conn.commit()
    _remove_upload_files(upload_dir, stored)
    return True, "Removed %s." % person["name"]


def import_roster_csv(conn, actor, text):
    """Import roster rows from CSV text.

    Columns (header row, case-insensitive): name, rank, section, contact.
    Status is NOT imported (documented limitation): new people default
    to UNACCOUNTED. A header row is detected when the first row contains
    'name'. Without a header, columns are positional in that order. Rows
    with no name are rejected and reported; the rest import. A UTF-8 BOM
    (Excel exports) is stripped so the header is not read as a person.
    Re-imports are de-duplicated on (name, section): a row matching an
    existing person (or an earlier row in the same file) is skipped and
    reported. Returns (imported, errors).
    """
    # Strip a UTF-8 BOM so an Excel-exported file does not import a
    # phantom person literally named "\ufeffname".
    if text.startswith("\ufeff"):
        text = text[1:]
    reader = csv.reader(io.StringIO(text))
    rows = [r for r in reader if any(c.strip() for c in r)]
    if not rows:
        return 0, ["CSV file is empty."]
    header = [c.strip().lower() for c in rows[0]]
    if "name" in header:
        idx = {name: header.index(name) for name in
               ("name", "rank", "section", "contact") if name in header}
        data_rows = rows[1:]
    else:
        idx = {"name": 0, "rank": 1, "section": 2, "contact": 3}
        data_rows = rows

    def pick(row, key):
        i = idx.get(key)
        return row[i].strip() if i is not None and i < len(row) else ""

    imported, errors = 0, []
    existing = {(r["name"].strip().lower(), r["section"].strip().lower())
                for r in list_people(conn)}
    seen = set(existing)
    for lineno, row in enumerate(data_rows, start=2 if "name" in header else 1):
        name = pick(row, "name")
        if not name:
            errors.append("Row %d: missing name, skipped." % lineno)
            continue
        key = (name.strip().lower(), pick(row, "section").strip().lower())
        if key in seen:
            errors.append("Row %d: duplicate of an existing person, skipped."
                          % lineno)
            continue
        pid, msg = add_person(conn, actor, name, pick(row, "rank"),
                              pick(row, "section"), pick(row, "contact"))
        if pid is None:
            errors.append("Row %d: %s" % (lineno, msg))
            continue
        seen.add(key)
        imported += 1
    if imported:
        audit(conn, actor, "roster.import", "roster", None,
              "Imported %d people from CSV (%d errors)" % (imported, len(errors)))
    return imported, errors


# ---------------------------------------------------------------- events
def list_events(conn):
    return conn.execute(
        "SELECT * FROM events ORDER BY event_date"
    ).fetchall()


def upcoming_events(conn, limit=20):
    # Server-LOCAL date, not SQLite date('now') (UTC): near midnight an
    # event could otherwise drop off the board a day early/late for a
    # US-local unit.
    today = datetime.now().date().isoformat()
    return conn.execute(
        "SELECT * FROM events WHERE event_date >= ?"
        " ORDER BY event_date LIMIT ?",
        (today, limit),
    ).fetchall()


def get_event(conn, event_id):
    return conn.execute(
        "SELECT * FROM events WHERE id = ?", (event_id,)
    ).fetchone()


def add_event(conn, actor, title, description, event_date, location):
    if not title.strip():
        return None, "Title is required."
    if not event_date.strip():
        return None, "Date is required."
    if not valid_date(event_date.strip()):
        return None, "Date must be a real date in YYYY-MM-DD format."
    ts = now_iso()
    cur = conn.execute(
        "INSERT INTO events (title, description, event_date, location, created_by, created_at)"
        " VALUES (?,?,?,?,?,?)",
        (title.strip(), description.strip(), event_date.strip(),
         location.strip(), actor, ts),
    )
    audit(conn, actor, "event.add", "event", cur.lastrowid,
          "Created event %s (%s)" % (title.strip(), event_date.strip()))
    conn.commit()
    return cur.lastrowid, "Event created."


def delete_event(conn, actor, event_id, upload_dir=None):
    event = get_event(conn, event_id)
    if not event:
        return False, "Event not found."
    stored = _delete_owner_uploads(conn, "event", event_id, upload_dir)
    conn.execute("DELETE FROM milestones WHERE event_id = ?", (event_id,))
    conn.execute("DELETE FROM taskings WHERE event_id = ?", (event_id,))
    conn.execute("DELETE FROM events WHERE id = ?", (event_id,))
    audit(conn, actor, "event.delete", "event", event_id,
          "Deleted event %s" % event["title"])
    conn.commit()
    _remove_upload_files(upload_dir, stored)
    return True, "Event deleted."


def list_milestones(conn, event_id):
    return conn.execute(
        "SELECT * FROM milestones WHERE event_id = ? ORDER BY due_date, id",
        (event_id,),
    ).fetchall()


def add_milestone(conn, actor, event_id, title, due_date):
    if not title.strip():
        return None, "Title is required."
    if not get_event(conn, event_id):
        return None, "Event not found."
    if due_date.strip() and not valid_date(due_date.strip()):
        return None, "Due date must be a real date in YYYY-MM-DD format."
    cur = conn.execute(
        "INSERT INTO milestones (event_id, title, due_date, done) VALUES (?,?,?,0)",
        (event_id, title.strip(), due_date.strip()),
    )
    audit(conn, actor, "milestone.add", "milestone", cur.lastrowid,
          "Event %d: added milestone %s" % (event_id, title.strip()))
    conn.commit()
    return cur.lastrowid, "Milestone added."


def toggle_milestone(conn, actor, milestone_id):
    row = conn.execute(
        "SELECT * FROM milestones WHERE id = ?", (milestone_id,)
    ).fetchone()
    if not row:
        return False, "Milestone not found."
    new = 0 if row["done"] else 1
    conn.execute("UPDATE milestones SET done = ? WHERE id = ?", (new, milestone_id))
    audit(conn, actor, "milestone.toggle", "milestone", milestone_id,
          "Milestone '%s' marked %s" % (row["title"], "done" if new else "open"))
    conn.commit()
    return True, "Milestone updated."


def list_taskings(conn, event_id):
    return conn.execute(
        "SELECT t.*, p.name AS owner_name, p.rank AS owner_rank FROM taskings t"
        " LEFT JOIN people p ON p.id = t.owner_id"
        " WHERE t.event_id = ? ORDER BY due_date, t.id",
        (event_id,),
    ).fetchall()


def add_tasking(conn, actor, event_id, title, owner_id, due_date):
    if not title.strip():
        return None, "Title is required."
    if not get_event(conn, event_id):
        return None, "Event not found."
    if due_date.strip() and not valid_date(due_date.strip()):
        return None, "Due date must be a real date in YYYY-MM-DD format."
    owner = None
    if owner_id:
        owner = get_person(conn, owner_id)
        if not owner:
            return None, "Owner not found."
    cur = conn.execute(
        "INSERT INTO taskings (event_id, title, owner_id, due_date, done)"
        " VALUES (?,?,?,?,0)",
        (event_id, title.strip(), owner_id if owner else None, due_date.strip()),
    )
    audit(conn, actor, "tasking.add", "tasking", cur.lastrowid,
          "Event %d: added tasking %s (owner %s)" %
          (event_id, title.strip(), owner["name"] if owner else "none"))
    conn.commit()
    return cur.lastrowid, "Tasking added."


def toggle_tasking(conn, actor, tasking_id):
    row = conn.execute(
        "SELECT * FROM taskings WHERE id = ?", (tasking_id,)
    ).fetchone()
    if not row:
        return False, "Tasking not found."
    new = 0 if row["done"] else 1
    conn.execute("UPDATE taskings SET done = ? WHERE id = ?", (new, tasking_id))
    audit(conn, actor, "tasking.toggle", "tasking", tasking_id,
          "Tasking '%s' marked %s" % (row["title"], "done" if new else "open"))
    conn.commit()
    return True, "Tasking updated."


def list_all_taskings(conn):
    """Every tasking across events, for the commander dashboard."""
    return conn.execute(
        "SELECT t.*, e.title AS event_title, p.name AS owner_name,"
        " p.rank AS owner_rank FROM taskings t"
        " JOIN events e ON e.id = t.event_id"
        " LEFT JOIN people p ON p.id = t.owner_id"
        " ORDER BY t.due_date, t.id"
    ).fetchall()


def summarize_taskers(items, today):
    """Bucket taskers into open / due-soon / overdue / done.

    ``items`` are dict-likes with ``done`` (0/1 or bool) and ``due_date``
    ('YYYY-MM-DD' or ''). ``today`` is a 'YYYY-MM-DD' string. Built-in
    event taskings and SharePoint taskers share this shape, so both sources
    merge into the same buckets. Due soon = due within 7 days (not overdue).
    Returns {"open": n, "due_soon": n, "overdue": n, "done": n, "total": n,
             "needs_attention": n, "items": [normalized dicts]}.
    "needs_attention" counts open taskers whose due_date is present but
    unparseable: they stay open, are excluded from the on-track % in
    readiness(), and are surfaced separately instead of silently
    counting as on-track.
    """
    out = {"open": 0, "due_soon": 0, "overdue": 0, "done": 0, "total": 0,
           "needs_attention": 0, "items": []}
    from datetime import date as _date, timedelta as _td
    today_d = _date.fromisoformat(today)
    soon_d = today_d + _td(days=7)
    for it in items:
        done = bool(it["done"]) if "done" in it.keys() else False
        due = (it["due_date"] or "")[:10]
        norm = {"title": it["title"],
                "owner": it["owner_name"] if "owner_name" in it.keys()
                         else it.get("owner", ""),
                "due_date": due,
                "done": done,
                "source": it["source"] if "source" in it.keys()
                          else "built-in",
                "event": it["event_title"] if "event_title" in it.keys()
                         else it.get("event", "")}
        out["items"].append(norm)
        out["total"] += 1
        if done:
            out["done"] += 1
            continue
        out["open"] += 1
        if due:
            try:
                due_d = _date.fromisoformat(due)
            except ValueError:
                # Malformed due date: still open, but NOT on-track — it
                # goes in a separate "needs attention" bucket and is
                # excluded from the on-track % (see readiness()). With
                # date validation on write this is mostly unreachable
                # via the UI; SharePoint taskers can still arrive like
                # this, so the bucket stays.
                out["needs_attention"] += 1
                continue
            if due_d < today_d:
                out["overdue"] += 1
            elif due_d <= soon_d:
                out["due_soon"] += 1
    return out


# ---------------------------------------------------------------- announcements
def list_announcements(conn, limit=20):
    return conn.execute(
        "SELECT * FROM announcements ORDER BY date DESC, id DESC LIMIT ?",
        (limit,),
    ).fetchall()


def add_announcement(conn, actor, title, body, date, author):
    if not title.strip():
        return None, "Title is required."
    if date.strip() and not valid_date(date.strip()):
        return None, "Date must be a real date in YYYY-MM-DD format."
    cur = conn.execute(
        "INSERT INTO announcements (title, body, date, author, created_at)"
        " VALUES (?,?,?,?,?)",
        (title.strip(), body.strip(), date.strip() or now_iso()[:10],
         author.strip() or actor, now_iso()),
    )
    audit(conn, actor, "announcement.add", "announcement", cur.lastrowid,
          "Posted announcement %s" % title.strip())
    conn.commit()
    return cur.lastrowid, "Announcement posted."


def delete_announcement(conn, actor, ann_id):
    row = conn.execute(
        "SELECT * FROM announcements WHERE id = ?", (ann_id,)
    ).fetchone()
    if not row:
        return False, "Announcement not found."
    conn.execute("DELETE FROM announcements WHERE id = ?", (ann_id,))
    audit(conn, actor, "announcement.delete", "announcement", ann_id,
          "Deleted announcement %s" % row["title"])
    conn.commit()
    return True, "Announcement deleted."


# ---------------------------------------------------------------- uploads / documents
def add_upload(conn, actor, stored_name, original_name, mime, size,
               kind, owner_type, owner_id, description):
    cur = conn.execute(
        "INSERT INTO uploads (stored_name, original_name, mime, size, kind,"
        " owner_type, owner_id, uploader, description, created_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?)",
        (stored_name, original_name, mime, size, kind, owner_type, owner_id,
         actor, description, now_iso()),
    )
    audit(conn, actor, "upload.add", "upload", cur.lastrowid,
          "Uploaded %s (%d bytes) as %s" % (original_name, size, kind))
    conn.commit()
    return cur.lastrowid


def get_upload(conn, upload_id):
    return conn.execute(
        "SELECT * FROM uploads WHERE id = ?", (upload_id,)
    ).fetchone()


def list_documents(conn, query=""):
    if query.strip():
        # Escape LIKE wildcards so a search for "100%" or "a_b" matches
        # literally instead of matching everything.
        escaped = (query.strip().replace("\\", "\\\\")
                   .replace("%", "\\%").replace("_", "\\_"))
        like = "%" + escaped + "%"
        return conn.execute(
            "SELECT * FROM uploads WHERE kind = 'document' AND"
            " (original_name LIKE ? ESCAPE '\\'"
            " OR description LIKE ? ESCAPE '\\')"
            " ORDER BY created_at DESC",
            (like, like),
        ).fetchall()
    return conn.execute(
        "SELECT * FROM uploads WHERE kind = 'document' ORDER BY created_at DESC"
    ).fetchall()


def list_attachments(conn, owner_type, owner_id):
    return conn.execute(
        "SELECT * FROM uploads WHERE kind = 'attachment' AND owner_type = ?"
        " AND owner_id = ? ORDER BY created_at DESC",
        (owner_type, owner_id),
    ).fetchall()


def delete_upload(conn, actor, upload_id):
    row = get_upload(conn, upload_id)
    if not row:
        return False, "File not found.", None
    conn.execute("DELETE FROM uploads WHERE id = ?", (upload_id,))
    audit(conn, actor, "upload.delete", "upload", upload_id,
          "Deleted file %s" % row["original_name"])
    conn.commit()
    return True, "File deleted.", row["stored_name"]


# ---------------------------------------------------------------- audit log
def list_audit(conn, limit=200):
    return conn.execute(
        "SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,)
    ).fetchall()


# ---------------------------------------------------------------- vehicles
VEHICLE_STATUSES = ["available", "maintenance", "deployed"]
VEHICLE_LABELS = {"available": "Available", "maintenance": "In maintenance",
                  "deployed": "Deployed"}


def list_vehicles(conn):
    return conn.execute(
        "SELECT v.*, p.name AS assignee_name, p.rank AS assignee_rank"
        " FROM vehicles v LEFT JOIN people p ON p.id = v.assignee_id"
        " ORDER BY v.identifier"
    ).fetchall()


def get_vehicle(conn, vehicle_id):
    return conn.execute(
        "SELECT * FROM vehicles WHERE id = ?", (vehicle_id,)
    ).fetchone()


def vehicle_counts(conn):
    rows = conn.execute(
        "SELECT status, COUNT(*) AS n FROM vehicles GROUP BY status"
    ).fetchall()
    counts = {s: 0 for s in VEHICLE_STATUSES}
    for row in rows:
        counts[row["status"]] = row["n"]
    counts["TOTAL"] = sum(counts.values())
    return counts


def add_vehicle(conn, actor, identifier, vtype, status, assignee_id, notes=""):
    if not identifier.strip():
        return None, "Identifier is required."
    existing = conn.execute(
        "SELECT id FROM vehicles WHERE identifier COLLATE NOCASE = ?",
        (identifier.strip(),),
    ).fetchone()
    if existing:
        return None, "Vehicle %s already exists." % identifier.strip()
    if status not in VEHICLE_STATUSES:
        status = "available"
    assignee = None
    if assignee_id:
        assignee = get_person(conn, assignee_id)
        if not assignee:
            return None, "Assignee not found."
    ts = now_iso()
    cur = conn.execute(
        "INSERT INTO vehicles (identifier, vtype, status, assignee_id, notes,"
        " created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
        (identifier.strip(), vtype.strip(), status,
         assignee_id if assignee else None, notes.strip(), ts, ts),
    )
    audit(conn, actor, "vehicle.add", "vehicle", cur.lastrowid,
          "Added vehicle %s (%s, %s)" % (identifier.strip(), vtype, status))
    conn.commit()
    return cur.lastrowid, "Vehicle added."


def set_vehicle_status(conn, actor, vehicle_id, new_status):
    if new_status not in VEHICLE_STATUSES:
        return False, "Invalid status."
    row = get_vehicle(conn, vehicle_id)
    if not row:
        return False, "Vehicle not found."
    conn.execute("UPDATE vehicles SET status = ?, updated_at = ? WHERE id = ?",
                 (new_status, now_iso(), vehicle_id))
    audit(conn, actor, "vehicle.status", "vehicle", vehicle_id,
          "%s: %s -> %s" % (row["identifier"], row["status"], new_status))
    conn.commit()
    return True, "Vehicle %s marked %s." % (row["identifier"],
                                             VEHICLE_LABELS[new_status])


def delete_vehicle(conn, actor, vehicle_id):
    row = get_vehicle(conn, vehicle_id)
    if not row:
        return False, "Vehicle not found."
    conn.execute("DELETE FROM vehicles WHERE id = ?", (vehicle_id,))
    audit(conn, actor, "vehicle.delete", "vehicle", vehicle_id,
          "Removed vehicle %s" % row["identifier"])
    conn.commit()
    return True, "Vehicle removed."


# ---------------------------------------------------------------- equipment
EQUIPMENT_STATUSES = ["available", "maintenance", "deployed", "shortage"]
EQUIPMENT_LABELS = {"available": "Available", "maintenance": "In maintenance",
                    "deployed": "Deployed", "shortage": "Shortage"}


def list_equipment(conn):
    return conn.execute(
        "SELECT * FROM equipment ORDER BY item"
    ).fetchall()


def get_equipment(conn, item_id):
    return conn.execute(
        "SELECT * FROM equipment WHERE id = ?", (item_id,)
    ).fetchone()


def equipment_counts(conn):
    rows = conn.execute(
        "SELECT status, COUNT(*) AS n FROM equipment GROUP BY status"
    ).fetchall()
    counts = {s: 0 for s in EQUIPMENT_STATUSES}
    for row in rows:
        counts[row["status"]] = row["n"]
    counts["TOTAL"] = sum(counts.values())
    return counts


def add_equipment(conn, actor, item, quantity, status, location):
    if not item.strip():
        return None, "Item name is required."
    if status not in EQUIPMENT_STATUSES:
        status = "available"
    try:
        quantity = int(quantity)
    except (TypeError, ValueError):
        quantity = 1
    if quantity < 0:
        return None, "Quantity cannot be negative."
    ts = now_iso()
    cur = conn.execute(
        "INSERT INTO equipment (item, quantity, status, location, created_at,"
        " updated_at) VALUES (?,?,?,?,?,?)",
        (item.strip(), quantity, status, location.strip(), ts, ts),
    )
    audit(conn, actor, "equipment.add", "equipment", cur.lastrowid,
          "Added equipment %s x%d (%s)" % (item.strip(), quantity, status))
    conn.commit()
    return cur.lastrowid, "Equipment added."


def set_equipment_status(conn, actor, item_id, new_status):
    if new_status not in EQUIPMENT_STATUSES:
        return False, "Invalid status."
    row = get_equipment(conn, item_id)
    if not row:
        return False, "Equipment not found."
    conn.execute("UPDATE equipment SET status = ?, updated_at = ? WHERE id = ?",
                 (new_status, now_iso(), item_id))
    audit(conn, actor, "equipment.status", "equipment", item_id,
          "%s: %s -> %s" % (row["item"], row["status"], new_status))
    conn.commit()
    return True, "Equipment %s marked %s." % (row["item"],
                                               EQUIPMENT_LABELS[new_status])


def delete_equipment(conn, actor, item_id):
    row = get_equipment(conn, item_id)
    if not row:
        return False, "Equipment not found."
    conn.execute("DELETE FROM equipment WHERE id = ?", (item_id,))
    audit(conn, actor, "equipment.delete", "equipment", item_id,
          "Removed equipment %s" % row["item"])
    conn.commit()
    return True, "Equipment removed."


# ---------------------------------------------------------------- readiness
def readiness(conn, today):
    """Computed readiness summary (no separate data entry).

    Formula (documented in README):
      accounted%  = (roster total - unaccounted) / roster total
      taskers%    = taskers on-track / all taskers
                    (on-track = done, or open and not overdue)
      vehicles%   = available vehicles / all vehicles
      overall     = mean of the non-empty domains (a domain with zero items
                    is excluded; if all are empty, overall is None).
    Returns dict with per-domain pct (0-100 or None) and overall.
    """
    def pct(part, whole):
        return round(100.0 * part / whole, 1) if whole else None

    counts = muster_counts(conn)
    accounted = pct(counts["TOTAL"] - counts["UNACCOUNTED"], counts["TOTAL"])
    taskers = summarize_taskers(
        [dict(t, source="built-in") for t in list_all_taskings(conn)], today)
    # Malformed-date taskers are open but not on-track (see
    # summarize_taskers): exclude them from the on-track count.
    on_track = (taskers["done"]
                + (taskers["open"] - taskers["overdue"]
                   - taskers["needs_attention"]))
    taskers_pct = pct(on_track, taskers["total"])
    veh = vehicle_counts(conn)
    vehicles_pct = pct(veh["available"], veh["TOTAL"])
    parts = [v for v in (accounted, taskers_pct, vehicles_pct)
             if v is not None]
    overall = round(sum(parts) / len(parts), 1) if parts else None
    return {"accounted_pct": accounted, "taskers_pct": taskers_pct,
            "vehicles_pct": vehicles_pct, "overall": overall,
            "counts": counts, "taskers": taskers, "vehicles": veh}


# ---------------------------------------------------------------- calendar
# The calendar is a VIEW over data already in the app — one source of
# truth, not a second store. calendar_items() is the single function
# the calendar page AND the dashboard's "big things coming up" card
# draw from, so a date entered once (event, TDY form, tasker due date)
# shows up everywhere consistently. No external calendar sync in this
# version (no Google/Outlook import — NIPR, zero external deps).
def calendar_items(conn, start_date, end_date, today):
    """Every date-based item overlapping [start_date, end_date].

    Returns a list of dicts sorted by date:
      {"date", "end_date", "kind", "title", "url", "overdue", "detail"}
    - kind "event": an event on its date (single day).
    - kind "movement": a TDY / leave / out-processing range, from the
      departed date to the return date (a movement with no return date
      is a single day on its departed date). In-processing is an
      arrival: a single day, never a range, even when a return date
      was written on the form.
    - kind "tasker": an OPEN tasking on its due date (done taskings are
      finished, so they leave the calendar). Overdue when the due date
      has passed and the tasking is still open.
    A movement renders only while it is still current: the person is
    still away (status in AWAY_STATUSES), or the trip has not started
    yet (departed date after today — filed in advance). Someone marked
    back (e.g. returned early and set to PRESENT) stops showing the
    old trip on future days; the trip stays on their record's history.
    In-processing arrivals always render on their day (an arrival is
    a fact, not a forecast).
    ``today`` is a 'YYYY-MM-DD' string (server-local date).
    """
    items = []
    for e in list_events(conn):
        d = (e["event_date"] or "")[:10]
        if start_date <= d <= end_date:
            items.append({"date": d, "end_date": d, "kind": "event",
                          "title": e["title"],
                          "url": "/event?id=%d" % e["id"],
                          "overdue": False,
                          "detail": e["location"] or ""})
    for p in list_people(conn):
        for m in list_movements(conn, p["id"]):
            start = (m["departed_date"] or "")[:10]
            end = (m["return_date"] or "")[:10] or start
            if m["mtype"] == "in":
                # Arrival: a single day, never a range.
                end = start
            if not start or end < start_date or start > end_date:
                continue
            if (m["mtype"] != "in" and p["status"] not in AWAY_STATUSES
                    and start <= today):
                # Stale trip: the person is no longer away (marked
                # back early, or their status was changed by hand) and
                # the trip has started. A trip filed in advance
                # (departed date still ahead) still renders.
                continue
            label = MOVEMENT_LABELS.get(m["mtype"], m["mtype"])
            items.append({
                "date": start, "end_date": end, "kind": "movement",
                "title": "%s — %s" % (label, p["name"]),
                "url": "/person?id=%d" % p["id"],
                "overdue": bool(m["return_date"]
                                and m["return_date"] < today
                                and p["status"] in AWAY_STATUSES),
                "detail": m["destination"] or ""})
    for t in list_all_taskings(conn):
        due = (t["due_date"] or "")[:10]
        if not due or t["done"] or not (start_date <= due <= end_date):
            continue
        items.append({"date": due, "end_date": due, "kind": "tasker",
                      "title": "%s (%s)" % (t["title"], t["event_title"]),
                      "url": "/event?id=%d" % t["event_id"],
                      "overdue": due < today,
                      "detail": t["owner_name"] or ""})
    items.sort(key=lambda it: (it["date"], it["kind"], it["title"]))
    return items


# ---------------------------------------------------------------- SharePoint mappings
SP_DOMAINS = ["taskers", "documents", "vehicles", "equipment",
              "announcements", "people"]


def list_sp_mappings(conn):
    return conn.execute(
        "SELECT * FROM sp_mappings ORDER BY library_name"
    ).fetchall()


def upsert_sp_mapping(conn, actor, library_id, library_name, domain,
                      status="mapped"):
    """Insert or update a library->domain mapping (admin corrections persist)."""
    if domain and domain not in SP_DOMAINS:
        return False, "Unknown domain."
    if status not in ("mapped", "ignored"):
        return False, "Unknown status."
    ts = now_iso()
    conn.execute(
        "INSERT INTO sp_mappings (library_id, library_name, domain, status,"
        " updated_at) VALUES (?,?,?,?,?)"
        " ON CONFLICT(library_id) DO UPDATE SET library_name=excluded.library_name,"
        " domain=excluded.domain, status=excluded.status,"
        " updated_at=excluded.updated_at",
        (library_id, library_name, domain or "", status, ts),
    )
    audit(conn, actor, "sharepoint.mapping", "sharepoint", None,
          "Library %s mapped to '%s' (%s)" % (library_name, domain, status))
    conn.commit()
    return True, "Mapping saved."
