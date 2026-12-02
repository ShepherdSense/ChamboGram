"""HTTP route handlers: every screen of the app, server-rendered HTML.

Roles are enforced server-side on every mutating endpoint:
  viewer  = read-only
  editor  = roster/status/events/taskings/documents/announcements
  admin   = everything, including users/roles and deletes
Deleting people/events/documents/announcements is admin-only.

All mutations write an audit row (db.audit). SharePoint operations reuse
the same role checks and audit log.
"""
import os
import urllib.parse

import db
import uploads as up
from auth import SESSION_COOKIE

TEMPLATES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             "templates")


def esc(text):
    import html as _html
    return _html.escape(str(text if text is not None else ""))


# ---------------------------------------------------------------- plumbing
class Ctx:
    def __init__(self, app, user, query, fields, files, cookies, method):
        self.app = app            # AppState (conn, data_dir, secret, sp)
        self.user = user          # dict or None
        self.query = query        # dict name -> [values]
        self.fields = fields      # POST form fields
        self.files = files        # POST uploaded files: name -> (fn, ctype, bytes)
        self.cookies = cookies    # dict
        self.method = method

    def q(self, name, default=""):
        vals = self.query.get(name)
        return vals[0] if vals else default

    def f(self, name, default=""):
        return self.fields.get(name, default)

    @property
    def conn(self):
        return self.app.conn

    @property
    def actor(self):
        return self.user["username"] if self.user else "anonymous"


class Response:
    def __init__(self, status=200, body=b"", content_type="text/html; charset=utf-8",
                 headers=None):
        self.status = status
        self.body = body if isinstance(body, bytes) else body.encode("utf-8")
        self.content_type = content_type
        self.headers = headers or {}


def redirect(location, msg=""):
    if msg:
        sep = "&" if "?" in location else "?"
        location = location + sep + "msg=" + urllib.parse.quote(msg)
    return Response(302, b"", headers={"Location": location})


def _layout(title, user, body, msg=""):
    with open(os.path.join(TEMPLATES_DIR, "layout.html"), encoding="utf-8") as fh:
        shell = fh.read()
    nav = ""
    if user:
        nav = (
            '<a href="/">Home</a> <a href="/muster">Muster</a> '
            '<a href="/roster">Roster</a> <a href="/events">Events</a> '
            '<a href="/calendar">Calendar</a> '
            '<a href="/vehicles">Vehicles</a> '
            '<a href="/equipment">Equipment</a> '
            '<a href="/docs">Documents</a> '
            '<a href="/announcements">Announcements</a> '
            '<a href="/audit">Audit log</a> '
        )
        if user["role"] == "admin":
            nav += '<a href="/admin/users">Users &amp; roles</a> '
            nav += '<a href="/settings">Settings</a> '
        # Log out is a GET link to a confirmation page; the actual logout
        # is POST + CSRF (see logout_page/logout_post) so it cannot be
        # triggered by a stray GET (e.g. an <img> tag on another page).
        nav += '<a href="/logout">Log out</a>'
    else:
        nav = '<a href="/login">Log in</a>'
    who = ""
    if user:
        who = "Signed in as %s (%s, %s)" % (
            esc(user["display_name"]), esc(user["username"]),
            esc(db.ROLE_LABELS.get(user["role"], user["role"])))
    msg_html = ('<p class="msg">%s</p>' % esc(msg)) if msg else ""
    # Single-pass substitution via sentinels: the old sequential
    # str.replace chain let user data re-substitute — an event titled
    # "{{body}}" rendered the whole page body inside <title>. Tokens are
    # swapped for sentinels first, then sentinels for values, so no
    # value is ever scanned for another token.
    page = shell
    placeholders = {"{{title}}": "\x00UNIT-HUB-TITLE\x00",
                    "{{nav}}": "\x00UNIT-HUB-NAV\x00",
                    "{{who}}": "\x00UNIT-HUB-WHO\x00",
                    "{{msg}}": "\x00UNIT-HUB-MSG\x00",
                    "{{body}}": "\x00UNIT-HUB-BODY\x00"}
    for token, sentinel in placeholders.items():
        page = page.replace(token, sentinel)
    values = {"\x00UNIT-HUB-TITLE\x00": esc(title),
              "\x00UNIT-HUB-NAV\x00": nav,
              "\x00UNIT-HUB-WHO\x00": who,
              "\x00UNIT-HUB-MSG\x00": msg_html,
              "\x00UNIT-HUB-BODY\x00": body}
    for sentinel, value in values.items():
        page = page.replace(sentinel, value)
    return Response(200, page)


def _sample_banner(conn):
    """Show a SAMPLE DATA banner while any seeded sample data exists."""
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM people WHERE name LIKE '%Sample%'"
    ).fetchone()
    if row["n"]:
        return ('<p class="sample-banner"><strong>SAMPLE DATA</strong> — this '
                'database contains clearly-marked sample records only. '
                'Wipe it before real use: stop the app and delete the '
                '<code>data/</code> directory, or restart with '
                '<code>--reseed</code>. See README.</p>')
    return ""


def _require_user(ctx):
    if not ctx.user:
        from auth import dev_login_enabled, password_login_enabled
        if dev_login_enabled():
            how = ("If dev login is enabled, use the "
                   '<a href="/login">dev login page</a>.')
        elif password_login_enabled():
            how = ('Sign in with your username and password on the '
                   '<a href="/login">login page</a>. If you do not have '
                   'one yet, ask an admin to create your account.')
        else:
            how = ("In production, sign in with your CAC through the unit "
                   "reverse proxy.")
        return _layout("Not signed in", None,
                       "<h1>Not signed in</h1>"
                       "<p>This app needs an identity. %s</p>" % how)
    return None


def _require_role(ctx, *roles):
    blocked = _require_user(ctx)
    if blocked:
        return blocked
    if ctx.user["role"] not in roles:
        return Response(403, _layout(
            "Forbidden", ctx.user,
            "<h1>Forbidden</h1><p>Your role (%s) cannot do that. "
            "Ask an admin for a higher role.</p>"
            % esc(ctx.user["role"])).body)
    return None


def _csrf(ctx):
    return ctx.cookies.get("unit_csrf", "")


def _csrf_field(ctx):
    return ('<input type="hidden" name="csrf" value="%s">' % esc(_csrf(ctx)))


def _check_csrf(ctx):
    token = ctx.fields.get("csrf", "")
    if not token or token != _csrf(ctx):
        return Response(403, _layout(
            "Bad request", ctx.user,
            "<h1>Bad request</h1><p>Missing or invalid form token. "
            "Reload the page and try again.</p>").body)
    return None


def _status_buttons(ctx, person):
    btns = []
    for st in db.STATUSES:
        cls = "on" if person["status"] == st else ""
        btns.append(
            '<button type="submit" name="status" value="%s" class="st %s" '
            'title="Mark %s">%s</button>'
            % (st, cls, esc(db.STATUS_LABELS[st]), esc(db.STATUS_LABELS[st])))
    return ('<form method="post" action="/muster/set" class="inline">%s'
            '<input type="hidden" name="person_id" value="%d">%s</form>'
            % (_csrf_field(ctx), person["id"], " ".join(btns)))


# ---------------------------------------------------------------- home:
# commander dashboard. Wave-tops picture, glanceable cards and counts.
# Built-in data feeds it fully; SharePoint slots merge in when the
# connector is configured and degrade gracefully ("not connected" /
# "unavailable") when it is not -- never breaking the built-in numbers.
# Fusion rule (same as Outride): sources corroborate into one picture.
def home(ctx):
    blocked = _require_user(ctx)
    if blocked:
        return blocked
    from datetime import date as _date
    today = _date.today().isoformat()
    conn = ctx.conn

    # --- accountability snapshot (built-in) ---
    counts = db.muster_counts(conn)
    people = db.list_people(conn)
    by_section = {}
    for p in people:
        sec = by_section.setdefault(p["section"] or "(no section)",
                                    {"total": 0, "unaccounted": 0})
        sec["total"] += 1
        if p["status"] == "UNACCOUNTED":
            sec["unaccounted"] += 1
    sec_rows = "".join(
        '<tr><td>%s</td><td>%d</td><td class="%s">%d</td></tr>'
        % (esc(s), v["total"], "bad" if v["unaccounted"] else "ok",
           v["unaccounted"])
        for s, v in sorted(by_section.items()))
    overdue = db.overdue_returns(conn, today)
    overdue_line = ""
    if overdue:
        names = ", ".join(
            '<a href="/person?id=%d">%s</a> (due %s)'
            % (p["id"], esc(p["name"]), esc(m["return_date"]))
            for (p, m) in overdue[:5])
        overdue_line = ('<p><span class="bad"><strong>%d overdue '
                        'return%s</strong></span> — %s%s</p>'
                        % (len(overdue),
                           "s" if len(overdue) != 1 else "", names,
                           "…" if len(overdue) > 5 else ""))
    acct = ('<div class="dash-card"><h2>Accountability</h2>'
            '<p class="big">%d <small>accounted</small> / '
            '<span class="bad">%d unaccounted</span></p>'
            '<p>%d present &middot; %d elsewhere &middot; %d on leave '
            '&middot; %d TDY &middot; %d total</p>'
            '%s'
            '<table><tr><th>Section</th><th>Total</th><th>Unaccounted</th>'
            '</tr>%s</table>'
            '<p><a href="/muster">Open muster &rarr;</a></p></div>'
            % (counts["TOTAL"] - counts["UNACCOUNTED"],
               counts["UNACCOUNTED"], counts["PRESENT"],
               counts["ACCOUNTED-ELSEWHERE"], counts["ON LEAVE"],
               counts["TDY"], counts["TOTAL"], overdue_line, sec_rows))

    # --- tasker summary: built-in event taskings + SharePoint taskers ---
    built_in = db.summarize_taskers(
        [dict(t, source="built-in") for t in db.list_all_taskings(conn)],
        today)
    sp_items, sp_note = [], None
    sp = ctx.app.sp
    if sp is None:
        sp_err = getattr(ctx.app, "sp_error", None)
        if sp_err:
            sp_note = ("SharePoint taskers: configuration error (%s) — "
                       "see Settings" % esc(sp_err))
        else:
            sp_note = "SharePoint taskers: not connected"
    else:
        try:
            sp_items = sp.list_taskers()
            if not sp.config.task_list_id:
                sp_note = "SharePoint taskers: not connected (no task list configured)"
        except Exception as exc:
            sp_note = "SharePoint taskers: unavailable (%s)" % esc(str(exc))
    merged = db.summarize_taskers(
        built_in["items"] + sp_items, today)
    sp_counts = db.summarize_taskers(sp_items, today) if sp_items else None
    sp_line = ""
    if sp_counts:
        sp_line = ('<p class="muted">SharePoint: %d open, %d due soon, '
                   '%d overdue, %d done.</p>'
                   % (sp_counts["open"], sp_counts["due_soon"],
                      sp_counts["overdue"], sp_counts["done"]))
    elif sp_note:
        sp_line = '<p class="muted">%s</p>' % sp_note
    from datetime import timedelta as _td
    soon = (_date.fromisoformat(today) + _td(days=7)).isoformat()

    def _task_state(t):
        if t["done"]:
            return "Done"
        if t["due_date"] and t["due_date"] < today:
            return '<span class="bad">Overdue</span>'
        if t["due_date"] and t["due_date"] <= soon:
            return '<span class="warn">Due soon</span>'
        return "Open"

    task_rows = "".join(
        '<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>'
        % (esc(t["title"]), esc(t["owner"] or "—"), esc(t["due_date"] or "—"),
           esc(t["source"]), _task_state(t))
        for t in sorted(
            [t for t in merged["items"] if not t["done"]],
            key=lambda x: (x["due_date"] or "9999"))[:8])
    taskers = ('<div class="dash-card"><h2>Taskers</h2>'
               '<p class="big">%d <small>open</small> &middot; '
               '<span class="warn">%d due soon</span> &middot; '
               '<span class="bad">%d overdue</span></p>'
               '<p>%d done &middot; %d total (built-in + SharePoint)%s</p>'
               '%s'
               '<table><tr><th>Tasker</th><th>Owner</th><th>Due</th>'
               '<th>Source</th><th>State</th></tr>%s</table>'
               '<p><a href="/events">Open events &rarr;</a></p></div>'
               % (merged["open"], merged["due_soon"], merged["overdue"],
                  merged["done"], merged["total"],
                  (' &middot; <span class="warn">%d need attention '
                   '(bad due date)</span>' % merged["needs_attention"])
                  if merged["needs_attention"] else "",
                  sp_line,
                  task_rows or '<tr><td colspan="5">No open taskers.</td></tr>'))

    # --- big things coming up: the SAME calendar data as /calendar ---
    # One source of truth (db.calendar_items): a date entered once —
    # an event, a TDY form, a tasker due date — shows here, on the
    # calendar, and on the muster view. Window: today through 60 days
    # out. A movement already under way shows by its return date.
    # Overdue items come FIRST, flagged: an overdue tasker or a
    # past-due return never appears in the future window, so they are
    # added explicitly — otherwise the card would hide the most urgent
    # dates while the README says it shows "everything with a date".
    from datetime import timedelta as _td
    horizon = (_date.fromisoformat(today) + _td(days=60)).isoformat()
    coming_items = db.calendar_items(conn, today, horizon, today)

    def _coming_sort(it):
        if it["kind"] == "movement" and it["date"] < today:
            return it["end_date"] or "9999"
        return it["date"]

    # Overdue and future rows are capped SEPARATELY (8 each): the old
    # code prepended the overdue rows and then truncated the whole
    # list to 8, so with 9+ overdue items no future item ever showed.
    # An overflow row points at the calendar when either cap bites.
    overdue_rows = []
    for (p, m) in db.overdue_returns(conn, today):
        overdue_rows.append(
            '<tr><td><span class="bad"><strong>Overdue</strong> — due back '
            '%s</span></td><td><a href="/person?id=%d">%s — %s</a></td>'
            '<td>%s</td></tr>'
            % (esc(m["return_date"]), p["id"],
               esc(db.MOVEMENT_LABELS[m["mtype"]]), esc(p["name"]),
               esc(m["destination"] or "Movement")))
    for t in db.list_all_taskings(conn):
        due = (t["due_date"] or "")[:10]
        if not due or t["done"] or due >= today:
            continue
        overdue_rows.append(
            '<tr><td><span class="bad"><strong>Overdue</strong> — due %s'
            '</span></td><td><a href="/event?id=%d">%s (%s)</a></td>'
            '<td>%s</td></tr>'
            % (esc(due), t["event_id"], esc(t["title"]),
               esc(t["event_title"]), esc(t["owner_name"] or "Tasker due")))
    coming_sorted = sorted(coming_items, key=_coming_sort)
    future_rows = []
    for it in coming_sorted[:8]:
        if it["kind"] == "movement" and it["date"] < today:
            if it["end_date"] and it["end_date"] != it["date"]:
                when = "Due back %s" % it["end_date"]
            else:
                continue  # already out, no return date: muster covers it
        else:
            when = it["date"]
        kind = {"event": "Event", "tasker": "Tasker due",
                "movement": "Movement"}.get(it["kind"], it["kind"])
        future_rows.append(
            '<tr><td>%s</td><td><a href="%s">%s</a></td><td>%s</td></tr>'
            % (esc(when), esc(it["url"]), esc(it["title"]),
               esc(it["detail"] or kind)))
    coming_rows = overdue_rows[:8] + future_rows
    extra = []
    if len(overdue_rows) > 8:
        extra.append("%d more overdue" % (len(overdue_rows) - 8))
    if len(coming_sorted) > 8:
        extra.append("%d more coming up" % (len(coming_sorted) - 8))
    if extra:
        coming_rows.append(
            '<tr><td colspan="3"><span class="muted">&hellip;and %s &mdash; '
            '<a href="/calendar">see the calendar</a></span></td></tr>'
            % " and ".join(extra))
    anns = db.list_announcements(conn, limit=3)
    ann_rows = "".join(
        '<div class="card"><h3>%s</h3><p class="muted">%s — %s</p><p>%s</p></div>'
        % (esc(a["title"]), esc(a["date"]), esc(a["author"]), esc(a["body"]))
        for a in anns)
    coming = ('<div class="dash-card"><h2>Big things coming up</h2>'
              '<table><tr><th>Date</th><th>What</th><th>Where / who</th></tr>'
              '%s</table>'
              '<p><a href="/calendar">Open calendar &rarr;</a> &middot; '
              '<a href="/events">All events</a> &middot; '
              '<a href="/event/new">Plan a new event</a></p>'
              '%s'
              '<p><a href="/announcements">All announcements &rarr;</a></p></div>'
              % ("".join(coming_rows) or
                 '<tr><td colspan="3">Nothing coming up.</td></tr>',
                 ann_rows or "<p>No announcements.</p>"))

    # --- recent documents (built-in + SharePoint slot) ---
    docs = db.list_documents(conn)[:5]
    doc_rows = "".join(
        '<tr><td><a href="/download?id=%d">%s</a></td><td>%s</td>'
        '<td>%s</td></tr>'
        % (d["id"], esc(d["original_name"]), esc(d["uploader"]),
           esc(d["created_at"][:10]))
        for d in docs)
    if sp is None:
        sp_err = getattr(ctx.app, "sp_error", None)
        if sp_err:
            sp_doc_line = ('<p class="muted">SharePoint documents: '
                           'configuration error (%s) — see Settings.</p>'
                           % esc(sp_err))
        else:
            sp_doc_line = ('<p class="muted">SharePoint documents: '
                           'not connected</p>')
    else:
        try:
            sp_docs = sp.list_items()
            sp_doc_line = ('<p class="muted">SharePoint documents: %d files '
                           'in the connected library. '
                           '<a href="/docs">Browse in Documents</a></p>'
                           % len(sp_docs))
        except Exception as exc:
            sp_doc_line = ('<p class="muted">SharePoint documents: '
                           'unavailable (%s)</p>' % esc(str(exc)))
    recent_docs = ('<div class="dash-card"><h2>Recent documents</h2>'
                   '<table><tr><th>File</th><th>By</th><th>Date</th></tr>%s'
                   '</table>%s'
                   '<p><a href="/docs">Open document library &rarr;</a></p></div>'
                   % (doc_rows or
                      '<tr><td colspan="3">No documents yet.</td></tr>',
                      sp_doc_line))

    # --- vehicles + equipment cards (built-in) ---
    veh = db.vehicle_counts(conn)
    veh_rows = "".join(
        '<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>'
        % (esc(v["identifier"]), esc(v["vtype"]),
           esc(db.VEHICLE_LABELS[v["status"]]),
           esc(((v["assignee_rank"] + " ") if v["assignee_rank"] else "")
               + (v["assignee_name"] or "—")))
        for v in db.list_vehicles(conn)[:5])
    vehicles = ('<div class="dash-card"><h2>Vehicles</h2>'
                '<p class="big">%d <small>available</small> / %d total</p>'
                '<p>%d in maintenance &middot; %d deployed</p>'
                '<table><tr><th>ID</th><th>Type</th><th>Status</th>'
                '<th>Assignee</th></tr>%s</table>'
                '<p><a href="/vehicles">Open vehicles &rarr;</a></p></div>'
                % (veh["available"], veh["TOTAL"], veh["maintenance"],
                   veh["deployed"],
                   veh_rows or '<tr><td colspan="4">No vehicles.</td></tr>'))
    eq = db.equipment_counts(conn)
    eq_rows = "".join(
        '<tr><td>%s</td><td>%d</td><td>%s</td><td>%s</td></tr>'
        % (esc(e["item"]), e["quantity"],
           esc(db.EQUIPMENT_LABELS[e["status"]]), esc(e["location"]))
        for e in db.list_equipment(conn)[:5])
    equipment = ('<div class="dash-card"><h2>Equipment</h2>'
                 '<p class="big">%d <small>lines</small></p>'
                 '<p>%d available &middot; %d in maintenance &middot; '
                 '%d deployed &middot; %d shortage</p>'
                 '<table><tr><th>Item</th><th>Qty</th><th>Status</th>'
                 '<th>Location</th></tr>%s</table>'
                 '<p><a href="/equipment">Open equipment &rarr;</a></p></div>'
                 % (eq["TOTAL"], eq["available"], eq["maintenance"],
                    eq["deployed"], eq["shortage"],
                    eq_rows or '<tr><td colspan="4">No equipment.</td></tr>'))

    # --- readiness card (computed; formula in README) ---
    ready = db.readiness(conn, today)

    def _pct(v):
        return "—" if v is None else "%.1f%%" % v

    overall = _pct(ready["overall"])
    readiness_card = ('<div class="dash-card"><h2>Readiness</h2>'
                      '<p class="big">%s <small>overall</small></p>'
                      '<p>Accounted: <strong>%s</strong> &middot; Taskers '
                      'on-track: <strong>%s</strong> &middot; Vehicles '
                      'available: <strong>%s</strong></p>'
                      '<p class="muted">Overall = mean of the non-empty '
                      'domains. A domain with no items is excluded. '
                      'See README for the formula.</p></div>'
                      % (overall, _pct(ready["accounted_pct"]),
                         _pct(ready["taskers_pct"]),
                         _pct(ready["vehicles_pct"])))

    # --- Power BI slot (seam; built-in data fills the cards first) ---
    pbi = ctx.app.pbi
    if pbi is None:
        pbi_err = getattr(ctx.app, "pbi_error", None)
        if pbi_err:
            pbi_html = ('<div class="dash-card"><h2>Power BI</h2>'
                        '<p class="muted">Power BI: <strong>configuration '
                        'error</strong> (%s) — see Settings.</p></div>'
                        % esc(pbi_err))
        else:
            pbi_html = ('<div class="dash-card"><h2>Power BI</h2>'
                        '<p class="muted">Power BI: <strong>not connected'
                        '</strong> — the built-in cards above are the picture. '
                        'IT can connect Power BI tiles later; see Settings and '
                        'DEPLOY-NIPR.md. Status: '
                        '<strong>UNVERIFIED-ON-LIVE-POWER-BI</strong>.</p></div>')
    else:
        try:
            tiles = pbi.list_configured_tiles()
            tile_rows = "".join(
                '<tr><td>%s</td><td><a href="%s">Open in Power BI</a></td></tr>'
                % (esc(t["title"]), esc(t["embedUrl"]))
                for t in tiles)
            # No audit row here: a dashboard render is not a tile open,
            # and logging one row per render spammed the audit log.
            # (There is no tile-open endpoint to log against.)
            err_note = ""
            if getattr(pbi, "last_tile_errors", None):
                err_note = ('<p class="muted">%d tile(s) could not be '
                            'loaded: %s</p>'
                            % (len(pbi.last_tile_errors),
                               esc("; ".join(
                                   "%s (%s)" % (e["title"], e["error"])
                                   for e in pbi.last_tile_errors))))
            pbi_html = ('<div class="dash-card"><h2>Power BI</h2>'
                        '<table><tr><th>Tile</th><th></th></tr>%s</table>'
                        '%s'
                        '<p class="muted">Status: '
                        '<strong>UNVERIFIED-ON-LIVE-POWER-BI</strong>.</p></div>'
                        % (tile_rows or
                           '<tr><td colspan="2">No tiles configured.</td></tr>',
                           err_note))
        except Exception as exc:
            pbi_html = ('<div class="dash-card"><h2>Power BI</h2>'
                        '<p class="muted">Power BI: <strong>unavailable'
                        '</strong> (%s). Built-in cards above are unaffected.'
                        '</p></div>' % esc(str(exc)))

    body = (_sample_banner(conn)
            + "<h1>Commander dashboard</h1>"
            + '<div class="dash-grid">' + readiness_card + acct + "</div>"
            + '<div class="dash-grid">' + taskers + coming + "</div>"
            + '<div class="dash-grid">' + vehicles + equipment + "</div>"
            + '<div class="dash-grid">' + recent_docs + pbi_html + "</div>")
    return _layout("Dashboard", ctx.user, body, ctx.q("msg"))


# ---------------------------------------------------------------- calendar
# Month view over the app's own date-based data (db.calendar_items):
# events, TDY / leave / out-processing ranges from the in/out form,
# and open tasker due dates. A VIEW only — nothing is stored here.
# Clicking a day shows that day's items below the grid; clicking an
# item goes to its detail (event, person, or tasker's event).
def calendar(ctx):
    blocked = _require_user(ctx)
    if blocked:
        return blocked
    import calendar as _cal
    from datetime import date as _date, timedelta as _td
    today = _date.today()
    today_s = today.isoformat()
    # Which month to show: the ?day= date wins when it is a real date,
    # else ?year=/ ?month= when they are sane, else this month.
    year, month = today.year, today.month
    day = None
    raw_day = (ctx.q("day") or "").strip()
    if raw_day and db.valid_date(raw_day):
        d = _date.fromisoformat(raw_day)
        year, month, day = d.year, d.month, d
    else:
        try:
            y = int(ctx.q("year"))
            m = int(ctx.q("month"))
            if 2000 <= y <= 2100 and 1 <= m <= 12:
                year, month = y, m
        except (TypeError, ValueError):
            pass
    if day is None:
        day = today if (year, month) == (today.year, today.month) else None
    first = _date(year, month, 1)
    if month == 12:
        nxt = _date(year + 1, 1, 1)
    else:
        nxt = _date(year, month + 1, 1)
    last = nxt - _td(days=1)
    prev_m = first - _td(days=1)
    items = db.calendar_items(ctx.conn, first.isoformat(),
                              last.isoformat(), today_s)
    # Expand ranges into per-day buckets for the grid.
    by_day = {}
    for it in items:
        start = max(_date.fromisoformat(it["date"]), first)
        end = min(_date.fromisoformat(it["end_date"]), last)
        d = start
        while d <= end:
            by_day.setdefault(d, []).append(it)
            d += _td(days=1)
    kind_word = {"event": "Event", "tasker": "Tasker",
                 "movement": "Movement"}
    weeks = _cal.Calendar(firstweekday=6).monthdayscalendar(year, month)
    rows = []
    for week in weeks:
        cells = []
        for dom in week:
            if dom == 0:
                cells.append("<td></td>")
                continue
            d = _date(year, month, dom)
            day_items = by_day.get(d, [])
            chips = "".join(
                '<div class="%s">%s</div>'
                % ("bad" if it["overdue"] else "cal-chip",
                   esc(it["title"][:32]))
                for it in day_items[:3])
            if len(day_items) > 3:
                chips += ('<div class="muted">+%d more</div>'
                          % (len(day_items) - 3))
            cls = "cal-today" if d == today else ""
            cells.append(
                '<td class="%s"><a href="/calendar?day=%s">%d</a>%s</td>'
                % (cls, d.isoformat(), dom, chips))
        rows.append("<tr>%s</tr>" % "".join(cells))
    if day is not None:
        day_items = by_day.get(day, [])
        day_rows = "".join(
            '<tr><td><a href="%s">%s</a></td><td>%s</td><td>%s</td></tr>'
            % (esc(it["url"]), esc(it["title"]),
               esc(kind_word.get(it["kind"], it["kind"])),
               '<span class="bad"><strong>Overdue</strong></span>'
               if it["overdue"] else esc(it["detail"] or "—"))
            for it in sorted(day_items, key=lambda x: x["title"]))
        day_html = (
            "<h2>%s</h2><table><tr><th>What</th><th>Type</th>"
            "<th>Detail</th></tr>%s</table>"
            % (day.strftime("%A, %B %d, %Y"),
               day_rows or '<tr><td colspan="3">Nothing on this day.</td></tr>'))
    else:
        day_html = ("<p class=\"muted\">Click a day to see what is on it.</p>")
    body = (
        "<h1>Calendar</h1>"
        '<p><a href="/calendar?year=%d&month=%d">&larr; %s</a> | '
        '<strong>%s %d</strong> | '
        '<a href="/calendar?year=%d&month=%d">%s &rarr;</a> &middot; '
        '<a href="/calendar">Today</a></p>'
        '<table class="cal"><tr><th>Sun</th><th>Mon</th><th>Tue</th>'
        '<th>Wed</th><th>Thu</th><th>Fri</th><th>Sat</th></tr>%s</table>'
        '%s'
        '<p class="muted">Events, TDY / leave / out-processing ranges, and '
        'open tasker due dates — all from the data already in the app. '
        'Overdue items show in red.</p>'
        % (prev_m.year, prev_m.month, prev_m.strftime("%B"),
           first.strftime("%B"), year,
           nxt.year, nxt.month, nxt.strftime("%B"),
           "".join(rows), day_html))
    return _layout("Calendar", ctx.user, body, ctx.q("msg"))


# ---------------------------------------------------------------- muster / roster
def muster(ctx):
    blocked = _require_user(ctx)
    if blocked:
        return blocked
    from datetime import date as _date
    today = _date.today().isoformat()
    counts = db.muster_counts(ctx.conn)
    people = db.list_people(ctx.conn)
    out = {p["id"]: (m, overdue)
           for (p, m, overdue) in db.people_out(ctx.conn, today)}
    n_overdue = sum(1 for _, overdue in out.values() if overdue)
    sections = {}
    for p in people:
        sections.setdefault(p["section"] or "(no section)", []).append(p)
    parts = [_sample_banner(ctx.conn),
             "<h1>Muster</h1>",
             "<p><strong>%d</strong> on roster — %d present, %d accounted "
             "elsewhere, %d on leave, %d TDY, <strong>%d unaccounted</strong>.</p>"
             % (counts["TOTAL"], counts["PRESENT"],
                counts["ACCOUNTED-ELSEWHERE"], counts["ON LEAVE"],
                counts["TDY"], counts["UNACCOUNTED"])]
    if n_overdue:
        parts.append("<p><strong class=\"bad\">%d overdue return%s</strong> — "
                     "due back already and not marked back yet. Open their "
                     "record to update them.</p>"
                     % (n_overdue, "s" if n_overdue != 1 else ""))
    can_edit = ctx.user["role"] in ("admin", "editor")
    for section in sorted(sections):
        rows = []
        for p in sections[section]:
            if can_edit:
                ctl = _status_buttons(ctx, p)
            else:
                ctl = esc(db.STATUS_LABELS[p["status"]])
            due = "—"
            if p["id"] in out:
                m, overdue = out[p["id"]]
                if m and m["return_date"]:
                    if overdue:
                        due = ('<span class="bad"><strong>OVERDUE</strong> — '
                               'was due %s</span>' % esc(m["return_date"]))
                    else:
                        due = "Due back %s" % esc(m["return_date"])
                elif m:
                    due = "%s since %s" % (
                        esc(db.MOVEMENT_LABELS[m["mtype"]]),
                        esc(m["departed_date"]))
                else:
                    due = "Away (no return date recorded)"
            rows.append(
                '<tr><td><a href="/person?id=%d">%s</a></td><td>%s</td>'
                '<td>%s</td><td>%s</td><td>%s</td></tr>'
                % (p["id"], esc(p["name"]), esc(p["rank"]),
                   esc(p["contact"]), ctl, due))
        parts.append("<h2>%s</h2><table>"
                     "<tr><th>Name</th><th>Rank</th><th>Contact</th>"
                     "<th>Status</th><th>Due back</th></tr>%s</table>"
                     % (esc(section), "".join(rows)))
    if not can_edit:
        parts.append("<p class='muted'>You are a viewer (read-only). "
                     "Editors and admins can change status here.</p>")
    return _layout("Muster", ctx.user, "".join(parts), ctx.q("msg"))


def muster_set(ctx):
    blocked = _require_role(ctx, "admin", "editor")
    if blocked:
        return blocked
    bad = _check_csrf(ctx)
    if bad:
        return bad
    try:
        person_id = int(ctx.f("person_id"))
    except ValueError:
        return redirect("/muster", "Bad person id.")
    ok, msg = db.set_status(ctx.conn, ctx.actor, person_id, ctx.f("status"))
    return redirect("/muster", msg)


def roster(ctx):
    blocked = _require_user(ctx)
    if blocked:
        return blocked
    people = db.list_people(ctx.conn)
    rows = "".join(
        '<tr><td><a href="/person?id=%d">%s</a></td><td>%s</td><td>%s</td>'
        '<td>%s</td><td>%s</td></tr>'
        % (p["id"], esc(p["name"]), esc(p["rank"]), esc(p["section"]),
           esc(p["contact"]), esc(db.STATUS_LABELS[p["status"]]))
        for p in people)
    can_edit = ctx.user["role"] in ("admin", "editor")
    add_form = ""
    if can_edit:
        add_form = """
<h2>Add a person</h2>
<form method="post" action="/roster/add">
{csrf}
<label>Name <input name="name" required></label>
<label>Rank <input name="rank"></label>
<label>Section / team <input name="section"></label>
<label>Contact <input name="contact"></label>
<label>Status <select name="status">{opts}</select></label>
<button type="submit">Add person</button></form>
<h2>Import roster (CSV)</h2>
<p>Columns: <code>name, rank, section, contact</code> (header row optional).
Rows with no name are skipped and reported. Status is not imported —
new people default to UNACCOUNTED. Re-importing the same file skips
people already on the roster (matched on name + section).</p>
<form method="post" action="/roster/import" enctype="multipart/form-data">
{csrf}
<input type="file" name="csv" accept=".csv" required>
<button type="submit">Import CSV</button></form>
""".format(csrf=_csrf_field(ctx),
           opts="".join('<option value="%s">%s</option>' % (s, db.STATUS_LABELS[s])
                        for s in db.STATUSES))
    body = _sample_banner(ctx.conn) + """
<h1>Roster</h1>
<table><tr><th>Name</th><th>Rank</th><th>Section</th><th>Contact</th>
<th>Status</th></tr>{rows}</table>
{add}
""".format(rows=rows or '<tr><td colspan="5">Roster is empty.</td></tr>',
           add=add_form)
    return _layout("Roster", ctx.user, body, ctx.q("msg"))


def roster_add(ctx):
    blocked = _require_role(ctx, "admin", "editor")
    if blocked:
        return blocked
    bad = _check_csrf(ctx)
    if bad:
        return bad
    _, msg = db.add_person(ctx.conn, ctx.actor, ctx.f("name"), ctx.f("rank"),
                           ctx.f("section"), ctx.f("contact"), ctx.f("status"))
    return redirect("/roster", msg)


def roster_import(ctx):
    blocked = _require_role(ctx, "admin", "editor")
    if blocked:
        return blocked
    bad = _check_csrf(ctx)
    if bad:
        return bad
    item = ctx.files.get("csv")
    if not item:
        return redirect("/roster", "No CSV file selected.")
    filename, _, data = item
    try:
        # utf-8-sig strips a BOM (Excel exports); db.import_roster_csv
        # also strips one as defense in depth.
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return redirect("/roster", "CSV must be UTF-8 text.")
    imported, errors = db.import_roster_csv(ctx.conn, ctx.actor, text)
    msg = "Imported %d people." % imported
    if errors:
        msg += " " + " ".join(errors)
    return redirect("/roster", msg)


def person(ctx):
    blocked = _require_user(ctx)
    if blocked:
        return blocked
    try:
        pid = int(ctx.q("id"))
    except ValueError:
        return redirect("/roster", "Bad person id.")
    p = db.get_person(ctx.conn, pid)
    if not p:
        return redirect("/roster", "Person not found.")
    can_edit = ctx.user["role"] in ("admin", "editor")
    ctl = _status_buttons(ctx, p) if can_edit else esc(db.STATUS_LABELS[p["status"]])
    atts = db.list_attachments(ctx.conn, "person", pid)
    att_rows = "".join(
        '<tr><td><a href="/download?id=%d">%s</a></td><td>%s</td>'
        '<td>%s</td><td>%s</td></tr>'
        % (a["id"], esc(a["original_name"]), esc(a["description"]),
           esc(a["uploader"]), esc(a["created_at"][:10]))
        for a in atts)
    # --- in / out-processing + TDY movements ---
    moves = db.list_movements(ctx.conn, pid)
    move_rows = "".join(
        '<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td>'
        '<td>%s</td><td>%s</td><td>%s</td></tr>'
        % (esc(m["departed_date"]), esc(db.MOVEMENT_LABELS[m["mtype"]]),
           esc(m["return_date"] or "—"), esc(m["destination"] or "—"),
           "Yes" if m["gov"] else "No",
           ("Yes — %s" % esc(m["contact"])) if m["reachable"]
           else "No",
           esc(m["notes"] or "—"), esc(m["created_by"] or ""))
        for m in moves)
    move_form = ""
    if can_edit:
        move_form = """
<h2>In / out-processing &amp; TDY</h2>
<p>Fill this in when someone in-processes, out-processes, goes TDY, or
takes leave. Saving it changes their status by itself: in-processing
&rarr; Present, out-processing &rarr; Accounted elsewhere, TDY &rarr;
TDY, leave &rarr; On leave. The muster page and calendar show when
they are due back.</p>
<form method="post" action="/person/movement">
{csrf}
<input type="hidden" name="person_id" value="{pid}">
<label>Type <select name="mtype">
<option value="tdy">TDY</option>
<option value="leave">Leave</option>
<option value="in">In-processing (arrived)</option>
<option value="out">Out-processing (leaving the unit)</option>
</select></label>
<label>Date departed <input type="date" name="departed_date" required></label>
<label>Expected return date <input type="date" name="return_date"></label>
<label><input type="checkbox" name="gov" value="1"> Taking a GOV
(government vehicle)</label>
<label><input type="checkbox" name="reachable" value="1"> Up on comms /
reachable</label>
<label>How to reach them (if reachable) <input name="contact"
placeholder="e.g. mobile number"></label>
<label>Destination / location <input name="destination"
placeholder="e.g. Fort Bragg, NC"></label>
<label>Notes <input name="notes"></label>
<button type="submit">Record movement</button></form>
""".format(csrf=_csrf_field(ctx), pid=pid)
    upload_form = ""
    if can_edit:
        upload_form = """
<h2>Attach a file</h2>
<p>Max 10 MB. Allowed: pdf, png, jpg, jpeg, gif, txt, docx, xlsx, pptx, csv.</p>
<form method="post" action="/person/upload" enctype="multipart/form-data">
{csrf}
<input type="hidden" name="person_id" value="{pid}">
<label>Description <input name="description"></label>
<input type="file" name="file" required>
<button type="submit">Upload</button></form>
""".format(csrf=_csrf_field(ctx), pid=pid)
    delete_form = ""
    if ctx.user["role"] == "admin":
        delete_form = ('<form method="post" action="/person/delete" '
                       'onsubmit="return confirm(\'Remove this person?\')">'
                       '%s<input type="hidden" name="person_id" value="%d">'
                       '<button type="submit" class="danger">Remove person'
                       '</button></form>'
                       % (_csrf_field(ctx), pid))
    body = """
<h1>{name} <span class="muted">{rank}</span></h1>
<p>Section: <strong>{section}</strong><br>Contact: {contact}<br>
Status: {ctl}</p>
<h2>Attached files</h2>
<table><tr><th>File</th><th>Description</th><th>Uploaded by</th><th>Date</th></tr>
{atts}</table>
{upload}
<h2>Movements (in / out-processing, TDY, leave)</h2>
<table><tr><th>Departed</th><th>Type</th><th>Due back</th><th>Destination</th>
<th>GOV</th><th>Reachable</th><th>Notes</th><th>Recorded by</th></tr>
{moves}</table>
{move_form}{delete}
<p><a href="/roster">&larr; Back to roster</a></p>
""".format(name=esc(p["name"]), rank=esc(p["rank"]),
           section=esc(p["section"]), contact=esc(p["contact"]), ctl=ctl,
           atts=att_rows or '<tr><td colspan="4">No files attached.</td></tr>',
           upload=upload_form,
           moves=move_rows or
           '<tr><td colspan="8">No movements recorded.</td></tr>',
           move_form=move_form, delete=delete_form)
    return _layout(p["name"], ctx.user, body, ctx.q("msg"))


def person_movement(ctx):
    """POST /person/movement: record a movement (editor/admin only).

    The movement itself updates the person's status (db.add_movement),
    so a TDY form both records the dates and marks the person TDY.
    """
    blocked = _require_role(ctx, "admin", "editor")
    if blocked:
        return blocked
    bad = _check_csrf(ctx)
    if bad:
        return bad
    try:
        pid = int(ctx.f("person_id"))
    except ValueError:
        return redirect("/roster", "Bad person id.")
    _, msg = db.add_movement(
        ctx.conn, ctx.actor, pid, ctx.f("mtype"), ctx.f("departed_date"),
        ctx.f("return_date"), ctx.f("gov") == "1",
        ctx.f("reachable") == "1", ctx.f("contact"),
        ctx.f("destination"), ctx.f("notes"))
    return redirect("/person?id=%d" % pid, msg)


def _store_upload_or_rollback(ctx, upload_id, filename, data):
    """Store an uploaded file, rolling the DB row back on failure.

    The row is created first (its id prefixes the stored filename), so
    a failed store used to leave an orphan row with stored_name="" —
    and download() then tried to open() the upload directory itself.
    On failure the row is deleted and any partial file removed.
    Returns the stored name, or None (caller redirects with an error).
    """
    try:
        return up.store_upload(ctx.app.upload_dir, upload_id, filename, data)
    except Exception as exc:
        ctx.conn.execute("DELETE FROM uploads WHERE id = ?", (upload_id,))
        ctx.conn.commit()
        partial = os.path.join(ctx.app.upload_dir,
                               "%d_%s" % (upload_id,
                                          up.safe_filename(filename)))
        try:
            if os.path.exists(partial):
                os.remove(partial)
        except OSError:
            pass
        return None


def person_upload(ctx):
    blocked = _require_role(ctx, "admin", "editor")
    if blocked:
        return blocked
    bad = _check_csrf(ctx)
    if bad:
        return bad
    try:
        pid = int(ctx.f("person_id"))
    except ValueError:
        return redirect("/roster", "Bad person id.")
    person = db.get_person(ctx.conn, pid)
    if not person:
        return redirect("/roster", "Person not found.")
    item = ctx.files.get("file")
    if not item:
        return redirect("/person?id=%d" % pid, "No file selected.")
    filename, ctype, data = item
    ok, err = up.validate_upload(filename, len(data))
    if not ok:
        return redirect("/person?id=%d" % pid, err)
    upload_id = db.add_upload(ctx.conn, ctx.actor, "", filename, ctype,
                              len(data), "attachment", "person", pid,
                              ctx.f("description"))
    stored = _store_upload_or_rollback(ctx, upload_id, filename, data)
    if stored is None:
        return redirect("/person?id=%d" % pid,
                        "Upload failed: the file could not be stored.")
    ctx.conn.execute("UPDATE uploads SET stored_name = ? WHERE id = ?",
                     (stored, upload_id))
    ctx.conn.commit()
    return redirect("/person?id=%d" % pid, "Uploaded %s." % filename)


def person_delete(ctx):
    blocked = _require_role(ctx, "admin")
    if blocked:
        return blocked
    bad = _check_csrf(ctx)
    if bad:
        return bad
    try:
        pid = int(ctx.f("person_id"))
    except ValueError:
        return redirect("/roster", "Bad person id.")
    ok, msg = db.delete_person(ctx.conn, ctx.actor, pid,
                               upload_dir=ctx.app.upload_dir)
    return redirect("/roster", msg)


# ---------------------------------------------------------------- vehicles
def vehicles(ctx):
    blocked = _require_user(ctx)
    if blocked:
        return blocked
    can_edit = ctx.user["role"] in ("admin", "editor")
    counts = db.vehicle_counts(ctx.conn)
    rows = ""
    for v in db.list_vehicles(ctx.conn):
        ctl = v["status"]
        if can_edit:
            btns = "".join(
                '<button type="submit" name="status" value="%s" class="st%s">%s</button>'
                % (s, " on" if v["status"] == s else "",
                   db.VEHICLE_LABELS[s])
                for s in db.VEHICLE_STATUSES)
            ctl = ('<form method="post" action="/vehicles/set" class="inline">%s'
                   '<input type="hidden" name="vehicle_id" value="%d">%s</form>'
                   % (_csrf_field(ctx), v["id"], btns))
        delete = ""
        if ctx.user["role"] == "admin":
            delete = ('<form method="post" action="/vehicles/delete" class="inline" '
                      'onsubmit="return confirm(\'Remove this vehicle?\')">%s'
                      '<input type="hidden" name="vehicle_id" value="%d">'
                      '<button type="submit" class="danger">Remove</button></form>'
                      % (_csrf_field(ctx), v["id"]))
        rows += ('<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>'
                 % (esc(v["identifier"]), esc(v["vtype"]), ctl,
                    esc(((v["assignee_rank"] + " ") if v["assignee_rank"] else "")
                        + (v["assignee_name"] or "—")), delete))
    add_form = ""
    if can_edit:
        people_opts = "".join(
            '<option value="%d">%s %s</option>' % (p["id"], esc(p["rank"]),
                                                    esc(p["name"]))
            for p in db.list_people(ctx.conn))
        add_form = """
<h2>Add a vehicle</h2>
<form method="post" action="/vehicles/add">{csrf}
<label>Identifier <input name="identifier" required placeholder="e.g. BUMPER-12"></label>
<label>Type <input name="vtype" placeholder="e.g. HMMWV"></label>
<label>Status <select name="status">
<option value="available">Available</option>
<option value="maintenance">In maintenance</option>
<option value="deployed">Deployed</option>
</select></label>
<label>Assignee <select name="assignee_id"><option value="">Unassigned</option>
{opts}</select></label>
<label>Notes <input name="notes"></label>
<button type="submit">Add vehicle</button></form>
""".format(csrf=_csrf_field(ctx), opts=people_opts)
    body = _sample_banner(ctx.conn) + """
<h1>Vehicles</h1>
<p><strong>{total}</strong> total — {av} available, {m} in maintenance,
{d} deployed.</p>
<table><tr><th>Identifier</th><th>Type</th><th>Status</th><th>Assignee</th>
<th></th></tr>{rows}</table>
{add}
""".format(total=counts["TOTAL"], av=counts["available"],
           m=counts["maintenance"], d=counts["deployed"],
           rows=rows or '<tr><td colspan="5">No vehicles yet.</td></tr>',
           add=add_form)
    return _layout("Vehicles", ctx.user, body, ctx.q("msg"))


def vehicles_add(ctx):
    blocked = _require_role(ctx, "admin", "editor")
    if blocked:
        return blocked
    bad = _check_csrf(ctx)
    if bad:
        return bad
    assignee = ctx.f("assignee_id")
    try:
        assignee_id = int(assignee) if assignee else None
    except ValueError:
        return redirect("/vehicles", "Bad id.")
    _, msg = db.add_vehicle(ctx.conn, ctx.actor, ctx.f("identifier"),
                            ctx.f("vtype"), ctx.f("status"),
                            assignee_id,
                            ctx.f("notes"))
    return redirect("/vehicles", msg)


def vehicles_set(ctx):
    blocked = _require_role(ctx, "admin", "editor")
    if blocked:
        return blocked
    bad = _check_csrf(ctx)
    if bad:
        return bad
    try:
        vid = int(ctx.f("vehicle_id"))
    except ValueError:
        return redirect("/vehicles", "Bad vehicle id.")
    ok, msg = db.set_vehicle_status(ctx.conn, ctx.actor, vid, ctx.f("status"))
    return redirect("/vehicles", msg)


def vehicles_delete(ctx):
    blocked = _require_role(ctx, "admin")
    if blocked:
        return blocked
    bad = _check_csrf(ctx)
    if bad:
        return bad
    try:
        vid = int(ctx.f("vehicle_id"))
    except ValueError:
        return redirect("/vehicles", "Bad vehicle id.")
    ok, msg = db.delete_vehicle(ctx.conn, ctx.actor, vid)
    return redirect("/vehicles", msg)


# ---------------------------------------------------------------- equipment
def equipment(ctx):
    blocked = _require_user(ctx)
    if blocked:
        return blocked
    can_edit = ctx.user["role"] in ("admin", "editor")
    counts = db.equipment_counts(ctx.conn)
    rows = ""
    for e in db.list_equipment(ctx.conn):
        ctl = e["status"]
        if can_edit:
            btns = "".join(
                '<button type="submit" name="status" value="%s" class="st%s">%s</button>'
                % (s, " on" if e["status"] == s else "",
                   db.EQUIPMENT_LABELS[s])
                for s in db.EQUIPMENT_STATUSES)
            ctl = ('<form method="post" action="/equipment/set" class="inline">%s'
                   '<input type="hidden" name="equipment_id" value="%d">%s</form>'
                   % (_csrf_field(ctx), e["id"], btns))
        delete = ""
        if ctx.user["role"] == "admin":
            delete = ('<form method="post" action="/equipment/delete" class="inline" '
                      'onsubmit="return confirm(\'Remove this item?\')">%s'
                      '<input type="hidden" name="equipment_id" value="%d">'
                      '<button type="submit" class="danger">Remove</button></form>'
                      % (_csrf_field(ctx), e["id"]))
        rows += ('<tr><td>%s</td><td>%d</td><td>%s</td><td>%s</td><td>%s</td></tr>'
                 % (esc(e["item"]), e["quantity"], ctl, esc(e["location"]),
                    delete))
    add_form = ""
    if can_edit:
        add_form = """
<h2>Add equipment</h2>
<form method="post" action="/equipment/add">{csrf}
<label>Item <input name="item" required></label>
<label>Quantity <input name="quantity" type="number" min="1" value="1"></label>
<label>Status <select name="status">
<option value="available">Available</option>
<option value="maintenance">In maintenance</option>
<option value="deployed">Deployed</option>
<option value="shortage">Shortage</option>
</select></label>
<label>Location <input name="location"></label>
<button type="submit">Add equipment</button></form>
""".format(csrf=_csrf_field(ctx))
    body = _sample_banner(ctx.conn) + """
<h1>Equipment</h1>
<p><strong>{total}</strong> lines — {av} available, {m} in maintenance,
{d} deployed, {s} shortage.</p>
<table><tr><th>Item</th><th>Qty</th><th>Status</th><th>Location</th>
<th></th></tr>{rows}</table>
{add}
""".format(total=counts["TOTAL"], av=counts["available"],
           m=counts["maintenance"], d=counts["deployed"],
           s=counts["shortage"],
           rows=rows or '<tr><td colspan="5">No equipment yet.</td></tr>',
           add=add_form)
    return _layout("Equipment", ctx.user, body, ctx.q("msg"))


def equipment_add(ctx):
    blocked = _require_role(ctx, "admin", "editor")
    if blocked:
        return blocked
    bad = _check_csrf(ctx)
    if bad:
        return bad
    _, msg = db.add_equipment(ctx.conn, ctx.actor, ctx.f("item"),
                              ctx.f("quantity"), ctx.f("status"),
                              ctx.f("location"))
    return redirect("/equipment", msg)


def equipment_set(ctx):
    blocked = _require_role(ctx, "admin", "editor")
    if blocked:
        return blocked
    bad = _check_csrf(ctx)
    if bad:
        return bad
    try:
        eid = int(ctx.f("equipment_id"))
    except ValueError:
        return redirect("/equipment", "Bad equipment id.")
    ok, msg = db.set_equipment_status(ctx.conn, ctx.actor, eid,
                                      ctx.f("status"))
    return redirect("/equipment", msg)


def equipment_delete(ctx):
    blocked = _require_role(ctx, "admin")
    if blocked:
        return blocked
    bad = _check_csrf(ctx)
    if bad:
        return bad
    try:
        eid = int(ctx.f("equipment_id"))
    except ValueError:
        return redirect("/equipment", "Bad equipment id.")
    ok, msg = db.delete_equipment(ctx.conn, ctx.actor, eid)
    return redirect("/equipment", msg)


# ---------------------------------------------------------------- events
def events(ctx):
    blocked = _require_user(ctx)
    if blocked:
        return blocked
    rows = "".join(
        '<tr><td>%s</td><td><a href="/event?id=%d">%s</a></td>'
        '<td>%s</td><td>%s</td></tr>'
        % (esc(e["event_date"]), e["id"], esc(e["title"]),
           esc(e["location"]), esc(e["created_by"]))
        for e in db.list_events(ctx.conn))
    can_edit = ctx.user["role"] in ("admin", "editor")
    new_link = ('<p><a href="/event/new">Plan a new event</a></p>'
                if can_edit else "")
    body = _sample_banner(ctx.conn) + """
<h1>Events</h1>
<table><tr><th>Date</th><th>Event</th><th>Location</th><th>Created by</th></tr>
{rows}</table>
{new}
""".format(rows=rows or '<tr><td colspan="4">No events yet.</td></tr>',
           new=new_link)
    return _layout("Events", ctx.user, body, ctx.q("msg"))


def event_new(ctx):
    blocked = _require_role(ctx, "admin", "editor")
    if blocked:
        return blocked
    body = """
<h1>Plan a new event</h1>
<form method="post" action="/event/add">
{csrf}
<label>Title <input name="title" required></label>
<label>Date <input type="date" name="event_date" required></label>
<label>Location <input name="location"></label>
<label>Description<br><textarea name="description" rows="4" cols="60"></textarea></label>
<button type="submit">Create event</button></form>
""".format(csrf=_csrf_field(ctx))
    return _layout("New event", ctx.user, body, ctx.q("msg"))


def event_add(ctx):
    blocked = _require_role(ctx, "admin", "editor")
    if blocked:
        return blocked
    bad = _check_csrf(ctx)
    if bad:
        return bad
    eid, msg = db.add_event(ctx.conn, ctx.actor, ctx.f("title"),
                            ctx.f("description"), ctx.f("event_date"),
                            ctx.f("location"))
    if eid is None:
        return redirect("/event/new", msg)
    return redirect("/event?id=%d" % eid, msg)


def event(ctx):
    blocked = _require_user(ctx)
    if blocked:
        return blocked
    try:
        eid = int(ctx.q("id"))
    except ValueError:
        return redirect("/events", "Bad event id.")
    ev = db.get_event(ctx.conn, eid)
    if not ev:
        return redirect("/events", "Event not found.")
    can_edit = ctx.user["role"] in ("admin", "editor")
    people = db.list_people(ctx.conn)
    owner_opts = "".join(
        '<option value="%d">%s %s</option>' % (p["id"], esc(p["rank"]),
                                                esc(p["name"]))
        for p in people)
    ms = db.list_milestones(ctx.conn, eid)
    ms_rows = "".join(
        '<tr><td>%s</td><td>%s</td><td>%s</td></tr>'
        % (esc(m["title"]), esc(m["due_date"]),
           _toggle_form(ctx, "/event/milestone/toggle", "milestone_id",
                        m["id"], eid, m["done"]) if can_edit
           else ("Done" if m["done"] else "Open"))
        for m in ms)
    tk = db.list_taskings(ctx.conn, eid)
    tk_rows = "".join(
        '<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>'
        % (esc(t["title"]),
           esc(((t["owner_rank"] + " ") if t["owner_rank"] else "")
               + (t["owner_name"] or "Unassigned")),
           esc(t["due_date"]),
           _toggle_form(ctx, "/event/tasking/toggle", "tasking_id",
                        t["id"], eid, t["done"]) if can_edit
           else ("Done" if t["done"] else "Open"))
        for t in tk)
    atts = db.list_attachments(ctx.conn, "event", eid)
    att_rows = "".join(
        '<tr><td><a href="/download?id=%d">%s</a></td><td>%s</td>'
        '<td>%s</td><td>%s</td></tr>'
        % (a["id"], esc(a["original_name"]), esc(a["description"]),
           esc(a["uploader"]), esc(a["created_at"][:10]))
        for a in atts)
    edit = ""
    if can_edit:
        edit = """
<h2>Add milestone</h2>
<form method="post" action="/event/milestone/add">{csrf}
<input type="hidden" name="event_id" value="{eid}">
<label>Title <input name="title" required></label>
<label>Due date <input type="date" name="due_date"></label>
<button type="submit">Add milestone</button></form>
<h2>Add tasking</h2>
<form method="post" action="/event/tasking/add">{csrf}
<input type="hidden" name="event_id" value="{eid}">
<label>Tasking <input name="title" required></label>
<label>Owner <select name="owner_id"><option value="">Unassigned</option>
{opts}</select></label>
<label>Due date <input type="date" name="due_date"></label>
<button type="submit">Add tasking</button></form>
<h2>Attach a file</h2>
<p>Max 10 MB. Allowed: pdf, png, jpg, jpeg, gif, txt, docx, xlsx, pptx, csv.</p>
<form method="post" action="/event/upload" enctype="multipart/form-data">
{csrf}
<input type="hidden" name="event_id" value="{eid}">
<label>Description <input name="description"></label>
<input type="file" name="file" required>
<button type="submit">Upload</button></form>
""".format(csrf=_csrf_field(ctx), eid=eid, opts=owner_opts)
    delete_form = ""
    if ctx.user["role"] == "admin":
        delete_form = ('<form method="post" action="/event/delete" '
                       'onsubmit="return confirm(\'Delete this event and its '
                       'milestones/taskings?\')">%s'
                       '<input type="hidden" name="event_id" value="%d">'
                       '<button type="submit" class="danger">Delete event'
                       '</button></form>' % (_csrf_field(ctx), eid))
    body = """
<h1>{title}</h1>
<p><strong>{date}</strong> &middot; {loc}</p>
<p>{desc}</p>
<p class="muted">Created by {by}</p>
<h2>Timeline / milestones</h2>
<table><tr><th>Milestone</th><th>Due</th><th>State</th></tr>{ms}</table>
<h2>Taskings</h2>
<table><tr><th>Tasking</th><th>Owner</th><th>Due</th><th>State</th></tr>{tk}</table>
<h2>Attached files</h2>
<table><tr><th>File</th><th>Description</th><th>Uploaded by</th><th>Date</th></tr>
{atts}</table>
{edit}{delete}
<p><a href="/events">&larr; Back to events</a></p>
""".format(title=esc(ev["title"]), date=esc(ev["event_date"]),
           loc=esc(ev["location"]), desc=esc(ev["description"]),
           by=esc(ev["created_by"]),
           ms=ms_rows or '<tr><td colspan="3">No milestones yet.</td></tr>',
           tk=tk_rows or '<tr><td colspan="4">No taskings yet.</td></tr>',
           atts=att_rows or '<tr><td colspan="4">No files attached.</td></tr>',
           edit=edit, delete=delete_form)
    return _layout(ev["title"], ctx.user, body, ctx.q("msg"))


def _toggle_form(ctx, action, field, item_id, event_id, done):
    label = "Done ✓" if done else "Mark done"
    return ('<form method="post" action="%s" class="inline">%s'
            '<input type="hidden" name="%s" value="%d">'
            '<input type="hidden" name="event_id" value="%d">'
            '<button type="submit">%s</button></form>'
            % (action, _csrf_field(ctx), field, item_id, event_id, label))


def _event_child_post(ctx, fn):
    """Shared POST flow for milestone/tasking add + toggle.

    Validates event_id once, checks the event exists (a missing event
    used to raise a sqlite FK IntegrityError with no response), and
    turns any malformed id inside fn into a "Bad id." redirect instead
    of an unhandled exception.
    """
    blocked = _require_role(ctx, "admin", "editor")
    if blocked:
        return blocked
    bad = _check_csrf(ctx)
    if bad:
        return bad
    try:
        eid = int(ctx.f("event_id"))
    except ValueError:
        return redirect("/events", "Bad event id.")
    if not db.get_event(ctx.conn, eid):
        return redirect("/events", "Event not found.")
    try:
        ok, msg = fn(ctx, eid)
    except ValueError:
        return redirect("/event?id=%d" % eid, "Bad id.")
    return redirect("/event?id=%d" % eid, msg)


def milestone_add(ctx):
    def fn(c, eid):
        return db.add_milestone(c.conn, c.actor, eid,
                                c.f("title"), c.f("due_date"))
    return _event_child_post(ctx, fn)


def milestone_toggle(ctx):
    def fn(c, eid):
        try:
            mid = int(c.f("milestone_id"))
        except ValueError:
            return False, "Bad id."
        return db.toggle_milestone(c.conn, c.actor, mid)
    return _event_child_post(ctx, fn)


def tasking_add(ctx):
    def fn(c, eid):
        owner = c.f("owner_id")
        try:
            owner_id = int(owner) if owner else None
        except ValueError:
            return None, "Bad owner id."
        return db.add_tasking(c.conn, c.actor, eid, c.f("title"),
                              owner_id, c.f("due_date"))
    return _event_child_post(ctx, fn)


def tasking_toggle(ctx):
    def fn(c, eid):
        try:
            tid = int(c.f("tasking_id"))
        except ValueError:
            return False, "Bad id."
        return db.toggle_tasking(c.conn, c.actor, tid)
    return _event_child_post(ctx, fn)


def event_upload(ctx):
    blocked = _require_role(ctx, "admin", "editor")
    if blocked:
        return blocked
    bad = _check_csrf(ctx)
    if bad:
        return bad
    try:
        eid = int(ctx.f("event_id"))
    except ValueError:
        return redirect("/events", "Bad event id.")
    if not db.get_event(ctx.conn, eid):
        return redirect("/events", "Event not found.")
    item = ctx.files.get("file")
    if not item:
        return redirect("/event?id=%d" % eid, "No file selected.")
    filename, ctype, data = item
    ok, err = up.validate_upload(filename, len(data))
    if not ok:
        return redirect("/event?id=%d" % eid, err)
    upload_id = db.add_upload(ctx.conn, ctx.actor, "", filename, ctype,
                              len(data), "attachment", "event", eid,
                              ctx.f("description"))
    stored = _store_upload_or_rollback(ctx, upload_id, filename, data)
    if stored is None:
        return redirect("/event?id=%d" % eid,
                        "Upload failed: the file could not be stored.")
    ctx.conn.execute("UPDATE uploads SET stored_name = ? WHERE id = ?",
                     (stored, upload_id))
    ctx.conn.commit()
    return redirect("/event?id=%d" % eid, "Uploaded %s." % filename)


def event_delete(ctx):
    blocked = _require_role(ctx, "admin")
    if blocked:
        return blocked
    bad = _check_csrf(ctx)
    if bad:
        return bad
    try:
        eid = int(ctx.f("event_id"))
    except ValueError:
        return redirect("/events", "Bad event id.")
    ok, msg = db.delete_event(ctx.conn, ctx.actor, eid,
                              upload_dir=ctx.app.upload_dir)
    return redirect("/events", msg)


# ---------------------------------------------------------------- documents
def docs(ctx):
    blocked = _require_user(ctx)
    if blocked:
        return blocked
    q = ctx.q("q")
    documents = db.list_documents(ctx.conn, q)
    rows = "".join(
        '<tr><td><a href="/download?id=%d">%s</a></td><td>%s</td>'
        '<td>%s</td><td>%s</td><td>%s</td>'
        '<td>%s</td></tr>'
        % (d["id"], esc(d["original_name"]), esc(d["description"]),
           esc(d["uploader"]), esc(d["created_at"][:10]),
           "%d KB" % (d["size"] // 1024),
           _doc_delete(ctx, d["id"]) if ctx.user["role"] == "admin" else "")
        for d in documents)
    can_edit = ctx.user["role"] in ("admin", "editor")
    upload_form = ""
    if can_edit:
        upload_form = """
<h2>Upload a document</h2>
<p>Max 10 MB. Allowed: pdf, png, jpg, jpeg, gif, txt, docx, xlsx, pptx, csv.</p>
<form method="post" action="/docs/upload" enctype="multipart/form-data">
{csrf}
<label>Description <input name="description"></label>
<input type="file" name="file" required>
<button type="submit">Upload</button></form>
""".format(csrf=_csrf_field(ctx))
    sp = _sharepoint_section(ctx, q)
    body = """
<h1>Document library</h1>
<form method="get" action="/docs" class="inline">
<label>Search <input name="q" value="{q}"></label>
<button type="submit">Search</button></form>
<table><tr><th>File</th><th>Description</th><th>Uploaded by</th>
<th>Date</th><th>Size</th><th></th></tr>{rows}</table>
{upload}
{sp}
""".format(q=esc(q),
           rows=rows or '<tr><td colspan="6">No documents found.</td></tr>',
           upload=upload_form, sp=sp)
    return _layout("Documents", ctx.user, body, ctx.q("msg"))


def _doc_delete(ctx, upload_id):
    return ('<form method="post" action="/docs/delete" class="inline" '
            'onsubmit="return confirm(\'Delete this document?\')">%s'
            '<input type="hidden" name="upload_id" value="%d">'
            '<button type="submit" class="danger">Delete</button></form>'
            % (_csrf_field(ctx), upload_id))


def _sharepoint_section(ctx, q):
    """Small SharePoint seam: status + browse when configured, note when not."""
    sp = ctx.app.sp
    if sp is None:
        sp_err = getattr(ctx.app, "sp_error", None)
        if sp_err:
            return ('<h2>SharePoint (Army 365)</h2><p class="msg">SharePoint '
                    'has a <strong>configuration error</strong>: %s See '
                    '<a href="/settings">Settings</a> and DEPLOY-NIPR.md.</p>'
                    % esc(sp_err))
        return ('<h2>SharePoint (Army 365)</h2><p class="muted">SharePoint is '
                '<strong>not configured</strong> — the built-in library above '
                'is the document store. IT can connect the unit SharePoint '
                'later; see <a href="/settings">Settings</a> and DEPLOY-NIPR.md. '
                'Status: <strong>UNVERIFIED-ON-LIVE-SHAREPOINT</strong>.</p>')
    cfg = sp.config
    try:
        items = sp.search(q) if q else sp.list_items()
    except Exception as exc:  # Graph unreachable / bad config: show, don't crash
        return ('<h2>SharePoint (Army 365)</h2><p class="msg">SharePoint is '
                'configured but returned an error: %s</p>' % esc(str(exc)))
    rows = "".join(
        '<tr><td>%s</td><td>%s</td><td>%s</td></tr>'
        % (esc(it.get("name", "")),
           "folder" if "folder" in it else
           "%d KB" % (it.get("size", 0) // 1024),
           ('<a href="/sp/download?item=%s">Download</a>'
            % esc(it.get("id", ""))) if "file" in it else "")
        for it in items)
    upload_form = ""
    if ctx.user["role"] in ("admin", "editor"):
        upload_form = """
<form method="post" action="/sp/upload" enctype="multipart/form-data">
{csrf}
<input type="file" name="file" required>
<button type="submit">Upload to SharePoint</button></form>
""".format(csrf=_csrf_field(ctx))
    return ('<h2>SharePoint (Army 365) — configured</h2>'
            '<p class="muted">Site/drive configured by IT. '
            'Status: <strong>UNVERIFIED-ON-LIVE-SHAREPOINT</strong> — '
            'test against the real tenant before relying on it.</p>'
            '<table><tr><th>Name</th><th>Size</th><th></th></tr>{rows}</table>'
            '{upload}').format(
                rows=rows or '<tr><td colspan="3">No files.</td></tr>',
                upload=upload_form)


def docs_upload(ctx):
    blocked = _require_role(ctx, "admin", "editor")
    if blocked:
        return blocked
    bad = _check_csrf(ctx)
    if bad:
        return bad
    item = ctx.files.get("file")
    if not item:
        return redirect("/docs", "No file selected.")
    filename, ctype, data = item
    ok, err = up.validate_upload(filename, len(data))
    if not ok:
        return redirect("/docs", err)
    upload_id = db.add_upload(ctx.conn, ctx.actor, "", filename, ctype,
                              len(data), "document", None, None,
                              ctx.f("description"))
    stored = _store_upload_or_rollback(ctx, upload_id, filename, data)
    if stored is None:
        return redirect("/docs",
                        "Upload failed: the file could not be stored.")
    ctx.conn.execute("UPDATE uploads SET stored_name = ? WHERE id = ?",
                     (stored, upload_id))
    ctx.conn.commit()
    return redirect("/docs", "Uploaded %s." % filename)


def docs_delete(ctx):
    blocked = _require_role(ctx, "admin")
    if blocked:
        return blocked
    bad = _check_csrf(ctx)
    if bad:
        return bad
    try:
        uid = int(ctx.f("upload_id"))
    except ValueError:
        return redirect("/docs", "Bad file id.")
    ok, msg, stored = db.delete_upload(ctx.conn, ctx.actor, uid)
    if ok and stored and stored == os.path.basename(stored):
        path = os.path.join(ctx.app.upload_dir, stored)
        if os.path.exists(path):
            os.remove(path)
    return redirect("/docs", msg)


def download(ctx):
    blocked = _require_user(ctx)
    if blocked:
        return blocked
    try:
        uid = int(ctx.q("id"))
    except ValueError:
        return Response(404, b"Bad file id.")
    row = db.get_upload(ctx.conn, uid)
    if not row:
        return Response(404, b"File not found.")
    stored = row["stored_name"] or ""
    if not stored or stored != os.path.basename(stored):
        # Empty or unsafe stored name (e.g. a row orphaned by a failed
        # store before the rollback fix): never open() the directory.
        return Response(404, b"File missing on disk.")
    path = os.path.join(ctx.app.upload_dir, stored)
    if not os.path.exists(path):
        return Response(404, b"File missing on disk.")
    db.audit(ctx.conn, ctx.actor, "upload.download", "upload", uid,
             "Downloaded %s" % row["original_name"])
    with open(path, "rb") as fh:
        data = fh.read()
    safe = up.safe_filename(row["original_name"])
    # MIME is derived server-side from the extension, never from the
    # uploader-supplied multipart Content-Type stored in the row.
    return Response(200, data, content_type=up.mime_for_filename(
        row["original_name"]),
        headers={"Content-Disposition":
                 'attachment; filename="%s"' % safe})


def sp_download(ctx):
    blocked = _require_user(ctx)
    if blocked:
        return blocked
    sp = ctx.app.sp
    if sp is None:
        return Response(404, b"SharePoint is not configured.")
    item_id = ctx.q("item")
    if not item_id:
        return Response(404, b"Missing item id.")
    try:
        data = sp.download(item_id)
    except Exception as exc:
        return Response(502, ("SharePoint download failed: %s"
                              % esc(str(exc))).encode("utf-8"))
    db.audit(ctx.conn, ctx.actor, "sharepoint.download", "sharepoint",
             None, "Downloaded SharePoint item %s" % item_id)
    return Response(200, data, content_type="application/octet-stream",
                    headers={"Content-Disposition":
                             'attachment; filename="sharepoint-%s"'
                             % up.safe_filename(item_id)})


def sp_upload(ctx):
    blocked = _require_role(ctx, "admin", "editor")
    if blocked:
        return blocked
    bad = _check_csrf(ctx)
    if bad:
        return bad
    sp = ctx.app.sp
    if sp is None:
        return redirect("/docs", "SharePoint is not configured.")
    item = ctx.files.get("file")
    if not item:
        return redirect("/docs", "No file selected.")
    filename, ctype, data = item
    ok, err = up.validate_upload(filename, len(data))
    if not ok:
        return redirect("/docs", err)
    try:
        result = sp.upload(filename, data)
    except Exception as exc:
        return redirect("/docs", "SharePoint upload failed: %s" % exc)
    db.audit(ctx.conn, ctx.actor, "sharepoint.upload", "sharepoint", None,
             "Uploaded %s to SharePoint (item %s)"
             % (filename, result.get("id", "?")))
    return redirect("/docs", "Uploaded %s to SharePoint." % filename)


# ---------------------------------------------------------------- announcements
def announcements(ctx):
    blocked = _require_user(ctx)
    if blocked:
        return blocked
    anns = db.list_announcements(ctx.conn, limit=50)
    rows = "".join(
        '<div class="card"><h3>%s</h3><p class="muted">%s — %s</p><p>%s</p>%s</div>'
        % (esc(a["title"]), esc(a["date"]), esc(a["author"]), esc(a["body"]),
           _ann_delete(ctx, a["id"]) if ctx.user["role"] == "admin" else "")
        for a in anns)
    form = ""
    if ctx.user["role"] in ("admin", "editor"):
        form = """
<h2>Post an announcement</h2>
<form method="post" action="/announcements/add">{csrf}
<label>Title <input name="title" required></label>
<label>Date <input type="date" name="date"></label>
<label>Body<br><textarea name="body" rows="4" cols="60"></textarea></label>
<button type="submit">Post announcement</button></form>
""".format(csrf=_csrf_field(ctx))
    body = "<h1>Announcements</h1>" + (rows or "<p>No announcements.</p>") + form
    return _layout("Announcements", ctx.user, body, ctx.q("msg"))


def _ann_delete(ctx, ann_id):
    return ('<form method="post" action="/announcements/delete" class="inline" '
            'onsubmit="return confirm(\'Delete this announcement?\')">%s'
            '<input type="hidden" name="ann_id" value="%d">'
            '<button type="submit" class="danger">Delete</button></form>'
            % (_csrf_field(ctx), ann_id))


def announcements_add(ctx):
    blocked = _require_role(ctx, "admin", "editor")
    if blocked:
        return blocked
    bad = _check_csrf(ctx)
    if bad:
        return bad
    _, msg = db.add_announcement(ctx.conn, ctx.actor, ctx.f("title"),
                                 ctx.f("body"), ctx.f("date"),
                                 ctx.user["display_name"])
    return redirect("/announcements", msg)


def announcements_delete(ctx):
    blocked = _require_role(ctx, "admin")
    if blocked:
        return blocked
    bad = _check_csrf(ctx)
    if bad:
        return bad
    try:
        ann_id = int(ctx.f("ann_id"))
    except ValueError:
        return redirect("/announcements", "Bad announcement id.")
    ok, msg = db.delete_announcement(ctx.conn, ctx.actor, ann_id)
    return redirect("/announcements", msg)


# ---------------------------------------------------------------- audit
def audit_page(ctx):
    blocked = _require_user(ctx)
    if blocked:
        return blocked
    rows = "".join(
        '<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>'
        % (esc(a["ts"]), esc(a["actor"]), esc(a["action"]),
           esc(a["target_type"]), esc(a["details"]))
        for a in db.list_audit(ctx.conn))
    body = ("<h1>Audit log</h1><p>Every roster, status, event, tasking, "
            "document, upload, announcement, and user/role change is recorded "
            "here, newest first.</p>"
            "<table><tr><th>When (UTC)</th><th>Who</th><th>Action</th>"
            "<th>Target</th><th>Details</th></tr>%s</table>"
            % (rows or '<tr><td colspan="5">No audit entries yet.</td></tr>'))
    return _layout("Audit log", ctx.user, body, ctx.q("msg"))


# ---------------------------------------------------------------- admin: users & roles
def admin_users(ctx):
    blocked = _require_role(ctx, "admin")
    if blocked:
        return blocked
    users = db.list_users(ctx.conn)
    n_admins = db.count_admins(ctx.conn)
    rows = ""
    for u in users:
        opts = "".join(
            '<option value="%s"%s>%s</option>'
            % (r, " selected" if u["role"] == r else "", db.ROLE_LABELS[r])
            for r in db.ROLES)
        remove = ""
        if u["username"] != ctx.user["username"]:
            remove = ('<form method="post" action="/admin/users/remove" '
                      'class="inline" onsubmit="return confirm(\'Remove user '
                      '%s?\')">%s<input type="hidden" name="username" '
                      'value="%s"><button type="submit" class="danger">'
                      'Remove</button></form>'
                      % (esc(u["username"]), _csrf_field(ctx),
                         esc(u["username"])))
        else:
            remove = '<span class="muted">you</span>'
        # Account status (password login): disabled accounts cannot log
        # in, and a user with no password set cannot log in with a
        # password until an admin sets one.
        status = []
        if db.is_disabled(u):
            status.append("<strong>Disabled</strong>")
        else:
            status.append("Active")
        if "password_hash" in u.keys() and u["password_hash"]:
            status.append("password set")
        else:
            status.append("no password set")
        if "locked_until" in u.keys() and db.account_locked(u):
            status.append("<strong>locked out</strong>")
        disable = ""
        if u["username"] != ctx.user["username"]:
            disable = ('<form method="post" action="/admin/users/disable" '
                       'class="inline">%s<input type="hidden" name="username" '
                       'value="%s"><button type="submit">%s</button></form>'
                       % (_csrf_field(ctx), esc(u["username"]),
                          "Enable" if db.is_disabled(u) else "Disable"))
        rows += ('<tr><td>%s</td><td>%s</td>'
                 '<td><form method="post" action="/admin/users/role" '
                 'class="inline">%s<input type="hidden" name="username" '
                 'value="%s"><select name="role">%s</select> '
                 '<button type="submit">Set role</button></form></td>'
                 '<td>%s</td><td>%s %s</td></tr>'
                 % (esc(u["display_name"]), esc(u["username"]),
                    _csrf_field(ctx), esc(u["username"]), opts,
                    " — ".join(status), remove, disable))
    user_opts = "".join(
        '<option value="%s">%s (%s)</option>'
        % (esc(u["username"]), esc(u["display_name"]), esc(u["username"]))
        for u in users)
    body = """
<h1>Users &amp; roles</h1>
<p>Admins: <strong>{n}</strong>. Any admin can add, remove, or change roles.
The last admin cannot be removed, demoted, or disabled — add another admin first.
This is how admin rights are handed over when someone leaves the unit:
add the new admin, then remove the old one. See DEPLOY-NIPR.md for the
harm-free recovery procedure if the last admin is ever lost.</p>
<table><tr><th>Name</th><th>Username</th><th>Role</th><th>Account</th><th></th></tr>{rows}</table>
<h2>Add a user</h2>
<form method="post" action="/admin/users/add">{csrf}
<label>Username <input name="username" required></label>
<label>Display name <input name="display_name"></label>
<label>Role <select name="role">
<option value="viewer">Viewer</option>
<option value="editor">Editor</option>
<option value="admin">Admin</option>
</select></label>
<label>Password <input type="password" name="password"
autocomplete="new-password" placeholder="At least 8 characters"></label>
<button type="submit">Add user</button></form>
<p class="muted">The password is optional here — a user added without one
cannot sign in with a password until an admin sets one below. Passwords
are stored hashed only, never in plain text. In CAC mode the password is
not used for sign-in, but it is still stored hashed if you set one.</p>
<h2>Reset a password</h2>
<form method="post" action="/admin/users/password">{csrf}
<label>User <select name="username">{user_opts}</select></label>
<label>New password <input type="password" name="password" required
autocomplete="new-password" placeholder="At least 8 characters"></label>
<button type="submit">Reset password</button></form>
<p class="muted">Resetting a password also unlocks the account if it was
locked out after too many wrong passwords. Tell the user their new
password in person or by a trusted channel — never by email to a shared
mailbox, and never write it in the audit log (the log records only that
a password was reset, not the password).</p>
""".format(n=n_admins, rows=rows, csrf=_csrf_field(ctx),
           user_opts=user_opts)
    return _layout("Users & roles", ctx.user, body, ctx.q("msg"))


def admin_users_add(ctx):
    blocked = _require_role(ctx, "admin")
    if blocked:
        return blocked
    bad = _check_csrf(ctx)
    if bad:
        return bad
    password = ctx.f("password")
    ok, msg = db.add_user(ctx.conn, ctx.actor, ctx.f("username"),
                          ctx.f("display_name"), ctx.f("role"),
                          password=password or None)
    return redirect("/admin/users", msg)


def admin_users_password(ctx):
    """Admin-only password reset (also clears a lockout)."""
    blocked = _require_role(ctx, "admin")
    if blocked:
        return blocked
    bad = _check_csrf(ctx)
    if bad:
        return bad
    ok, msg = db.set_password(ctx.conn, ctx.actor, ctx.f("username"),
                              ctx.f("password"))
    return redirect("/admin/users", msg)


def admin_users_disable(ctx):
    """Admin-only disable/enable toggle. An admin cannot disable
    themselves (that would strand the session); the last admin cannot
    be disabled at all (db.set_user_disabled refuses)."""
    blocked = _require_role(ctx, "admin")
    if blocked:
        return blocked
    bad = _check_csrf(ctx)
    if bad:
        return bad
    username = ctx.f("username")
    if username == ctx.user["username"]:
        return redirect("/admin/users",
                        "You cannot disable yourself. Ask another admin.")
    row = db.get_user(ctx.conn, username)
    if not row:
        return redirect("/admin/users", "User not found.")
    ok, msg = db.set_user_disabled(ctx.conn, ctx.actor, username,
                                   not db.is_disabled(row))
    return redirect("/admin/users", msg)


def admin_users_role(ctx):
    blocked = _require_role(ctx, "admin")
    if blocked:
        return blocked
    bad = _check_csrf(ctx)
    if bad:
        return bad
    ok, msg = db.set_user_role(ctx.conn, ctx.actor, ctx.f("username"),
                               ctx.f("role"))
    return redirect("/admin/users", msg)


def admin_users_remove(ctx):
    blocked = _require_role(ctx, "admin")
    if blocked:
        return blocked
    bad = _check_csrf(ctx)
    if bad:
        return bad
    if ctx.f("username") == ctx.user["username"]:
        return redirect("/admin/users",
                        "You cannot remove yourself. Ask another admin.")
    ok, msg = db.remove_user(ctx.conn, ctx.actor, ctx.f("username"))
    return redirect("/admin/users", msg)


# ---------------------------------------------------------------- settings
def settings(ctx):
    blocked = _require_role(ctx, "admin")
    if blocked:
        return blocked
    sp = ctx.app.sp
    if sp is None:
        sp_err = getattr(ctx.app, "sp_error", None)
        if sp_err:
            sp_html = ("<p>SharePoint: <strong>Configuration error</strong> — "
                       "%s. Fix <code>config/sharepoint.json</code> / the "
                       "environment variables and restart; see "
                       "DEPLOY-NIPR.md §8.</p>" % esc(sp_err))
        else:
            sp_html = ("<p>SharePoint: <strong>Not configured</strong> — the "
                       "built-in document library is the document store. To "
                       "connect Army 365 SharePoint, IT follows DEPLOY-NIPR.md "
                       "(app registration, config/sharepoint.json, "
                       "UNIT_SP_CLIENT_SECRET). Status: "
                       "<strong>UNVERIFIED-ON-LIVE-SHAREPOINT</strong>.</p>")
    else:
        cfg = sp.config
        sp_html = ("<p>SharePoint: <strong>Configured</strong><br>"
                   "Tenant: %s<br>Client ID: %s<br>Site ID: %s<br>"
                   "Drive ID: %s<br>Secret: %s</p>"
                   "<p>Status: <strong>UNVERIFIED-ON-LIVE-SHAREPOINT</strong> "
                   "— test against the real tenant before relying on it.</p>"
                   % (esc(cfg.tenant_id or "?"), esc(cfg.client_id or "?"),
                      esc(cfg.site_id or "?"), esc(cfg.drive_id or "?"),
                      "set (env var)" if cfg.client_secret else
                      "<strong>MISSING</strong>"))
    from auth import auth_mode, dev_login_enabled
    mode = auth_mode()
    if mode == "password":
        auth_html = ("<p>Sign-in: <strong>username + password</strong> "
                     "(<code>UNIT_AUTH_MODE=password</code>). The CAC proxy "
                     "header is ignored in this mode. Passwords are stored "
                     "hashed only. See DEPLOY-NIPR.md §3.</p>")
    else:
        auth_html = ("<p>Sign-in: <strong>CAC via a reverse proxy</strong> "
                     "passing the <code>X-Remote-User</code> header "
                     "(see DEPLOY-NIPR.md). CAC login is "
                     "<strong>not verified</strong> in this build — the seam "
                     "is documented, not proven. Password login is "
                     "disabled in CAC mode.</p>")
    body = """
<h1>Settings</h1>
<h2>SharePoint (Army 365) document backend</h2>
{sp}
{sp_disc}
<h2>Power BI</h2>
{pbi}
<h2>Authentication</h2>
{auth}
<p>Dev login: <strong>{dev}</strong> (env <code>UNIT_DEV_LOGIN</code>).
It must stay OFF on NIPR.</p>
<h2>Data</h2>
<p>Database: <code>{dbpath}</code><br>
Uploads: <code>{updir}</code><br>
Backup = copy the whole <code>data/</code> directory.</p>
""".format(sp=sp_html, sp_disc=_sp_discovery_section(ctx),
           pbi=_pbi_section(ctx), auth=auth_html,
           dev="ENABLED — dev only, never on NIPR" if dev_login_enabled()
           else "disabled",
           dbpath=esc(os.path.join(ctx.app.data_dir, "unit.db")),
           updir=esc(ctx.app.upload_dir))
    return _layout("Settings", ctx.user, body, ctx.q("msg"))


def _sp_discovery_section(ctx):
    """Admin view of SharePoint library discovery + domain mapping."""
    sp = ctx.app.sp
    if sp is None:
        sp_err = getattr(ctx.app, "sp_error", None)
        if sp_err:
            return ("<p class='msg'>Library discovery unavailable: "
                    "SharePoint has a <strong>configuration error</strong>: "
                    "%s</p>" % esc(sp_err))
        return ("<p class='muted'>Library discovery needs SharePoint "
                "configured (config/sharepoint.json + "
                "UNIT_SP_CLIENT_SECRET). Nothing discovered yet.</p>")
    mappings = db.list_sp_mappings(ctx.conn)
    rows = ""
    for m in mappings:
        opts = "".join(
            '<option value="%s"%s>%s</option>'
            % (d, " selected" if m["domain"] == d else "", d)
            for d in [""] + db.SP_DOMAINS)
        rows += ('<tr><td>%s</td>'
                 '<td><form method="post" action="/settings/sp/map" '
                 'class="inline">%s'
                 '<input type="hidden" name="library_id" value="%s">'
                 '<input type="hidden" name="library_name" value="%s">'
                 '<select name="domain">%s</select> '
                 '<button type="submit">Set domain</button></form></td>'
                 '<td>%s</td>'
                 '<td><form method="post" action="/settings/sp/map" '
                 'class="inline">%s'
                 '<input type="hidden" name="library_id" value="%s">'
                 '<input type="hidden" name="library_name" value="%s">'
                 '<input type="hidden" name="domain" value="%s">'
                 '<input type="hidden" name="status" value="ignored">'
                 '<button type="submit">Ignore</button></form></td></tr>'
                 % (esc(m["library_name"]), _csrf_field(ctx),
                    esc(m["library_id"]), esc(m["library_name"]), opts,
                    esc(m["status"]),
                    _csrf_field(ctx), esc(m["library_id"]),
                    esc(m["library_name"]), esc(m["domain"])))
    return ("""
<h3>Discovered libraries &amp; domain mapping</h3>
<p>Discovery enumerates the site's libraries and auto-maps them by name
(e.g. a library with "task" in its name maps to taskers). Unknown libraries
are listed for review, never forced into a card. Your corrections here
persist in the local database.</p>
<form method="post" action="/settings/sp/discover">{csrf}
<button type="submit">Run discovery now</button></form>
<table><tr><th>Library</th><th>Mapped domain</th><th>Status</th>
<th></th></tr>{rows}</table>
""".format(csrf=_csrf_field(ctx),
           rows=rows or '<tr><td colspan="4">No libraries discovered yet. '
                        'Run discovery.</td></tr>'))


def _pbi_section(ctx):
    pbi = ctx.app.pbi
    if pbi is None:
        pbi_err = getattr(ctx.app, "pbi_error", None)
        if pbi_err:
            return ("<p>Power BI: <strong>Configuration error</strong> — "
                    "%s. Fix <code>config/powerbi.json</code> / the "
                    "environment variables and restart; see "
                    "DEPLOY-NIPR.md §9.</p>" % esc(pbi_err))
        return ("<p>Power BI: <strong>Not connected</strong> — the dashboard "
                "slot shows 'Power BI not connected'. To connect, IT follows "
                "DEPLOY-NIPR.md (app registration, config/powerbi.json, "
                "UNIT_PBI_CLIENT_SECRET). Status: "
                "<strong>UNVERIFIED-ON-LIVE-POWER-BI</strong>.</p>")
    tiles = "".join(
        "<li>%s — workspace <code>%s</code>, report <code>%s</code></li>"
        % (esc(t.get("title", "?")), esc(t.get("workspace_id", "?")),
           esc(t.get("report_id", "?")))
        for t in pbi.config.tiles)
    # Live report lists per configured workspace (list_reports is the
    # real use of that client method): shows IT what the service
    # principal can actually see; degrades to a note on any failure.
    live = ""
    workspaces = []
    for t in pbi.config.tiles:
        if t.get("workspace_id") not in workspaces:
            workspaces.append(t.get("workspace_id"))
    live_rows = []
    for ws in workspaces:
        try:
            reports = pbi.list_reports(ws)
            live_rows.append(
                "<li>Workspace <code>%s</code>: %s</li>"
                % (esc(ws or "?"),
                   esc(", ".join(r.get("name", "?") for r in reports))
                   if reports else "no reports visible"))
        except Exception as exc:
            live_rows.append(
                "<li>Workspace <code>%s</code>: could not list reports "
                "(%s)</li>" % (esc(ws or "?"), esc(str(exc))))
    if live_rows:
        live = "<p>Live reports in Power BI:</p><ul>%s</ul>" % "".join(live_rows)
    return ("<p>Power BI: <strong>Configured</strong> (%d tile(s))</p><ul>%s</ul>"
            "%s"
            "<p>Status: <strong>UNVERIFIED-ON-LIVE-POWER-BI</strong> — test "
            "against the real tenant before relying on it.</p>"
            % (len(pbi.config.tiles), tiles or "<li>No tiles.</li>", live))


def settings_sp_discover(ctx):
    blocked = _require_role(ctx, "admin")
    if blocked:
        return blocked
    bad = _check_csrf(ctx)
    if bad:
        return bad
    sp = ctx.app.sp
    if sp is None:
        return redirect("/settings", "SharePoint is not configured.")
    import sharepoint as _sp
    try:
        discovered, new_count = _sp.apply_discovery(ctx.conn, ctx.actor, sp)
    except Exception as exc:
        return redirect("/settings", "Discovery failed: %s" % exc)
    return redirect("/settings",
                    "Discovery found %d libraries (%d new)."
                    % (len(discovered), new_count))


def settings_sp_map(ctx):
    blocked = _require_role(ctx, "admin")
    if blocked:
        return blocked
    bad = _check_csrf(ctx)
    if bad:
        return bad
    ok, msg = db.upsert_sp_mapping(ctx.conn, ctx.actor,
                                   ctx.f("library_id"),
                                   ctx.f("library_name"),
                                   ctx.f("domain"),
                                   ctx.f("status") or "mapped")
    return redirect("/settings", msg)


# ---------------------------------------------------------------- login/logout
# Three login paths share one URL (/login) and are picked EXPLICITLY, in
# this order — they must never be confused with each other:
#   1. Dev login (UNIT_DEV_LOGIN=1, testing only): username + role select,
#      clearly labeled DEV LOGIN — NOT FOR PRODUCTION.
#   2. Local password login (UNIT_AUTH_MODE=password, production):
#      username + password, hashed-only storage, lockout on failures.
#   3. CAC mode (default): no login form at all — /login explains that
#      sign-in happens through the CAC reverse proxy.
# The dispatcher below (login_page / login_post) is the only place that
# chooses between them.
def login_page(ctx):
    """GET /login: pick the login page for the active auth mode."""
    from auth import dev_login_enabled, password_login_enabled
    if dev_login_enabled():
        return dev_login_page(ctx)
    if password_login_enabled():
        return local_login_page(ctx)
    return _layout("Log in", ctx.user,
                   "<h1>Log in</h1><p>Sign in with your CAC through the unit "
                   "reverse proxy, which passes your identity in the "
                   "<code>X-Remote-User</code> header. There is no login "
                   "form on this page in CAC mode. See DEPLOY-NIPR.md.</p>")


def login_post(ctx):
    """POST /login: pick the login handler for the active auth mode."""
    from auth import dev_login_enabled, password_login_enabled
    if dev_login_enabled():
        return dev_login_post(ctx)
    if password_login_enabled():
        return local_login_post(ctx)
    return Response(403, _layout(
        "Forbidden", ctx.user,
        "<h1>Forbidden</h1><p>This app uses CAC login through the unit "
        "reverse proxy. There is no password login in CAC mode.</p>").body)


def dev_login_page(ctx):
    body = """
<h1>DEV LOGIN — NOT FOR PRODUCTION</h1>
<p class="msg"><strong>DEV LOGIN — NOT FOR PRODUCTION.</strong> This page only
exists when <code>UNIT_DEV_LOGIN=1</code> is set. It must never be enabled on
a NIPR host. Production login is CAC via the reverse proxy, or username +
password when <code>UNIT_AUTH_MODE=password</code>.</p>
<form method="post" action="/login">{csrf}
<label>Username <input name="username" required
placeholder="e.g. jeremy.davis"></label>
<label>Role <select name="role">
<option value="admin">Admin</option>
<option value="editor">Editor</option>
<option value="viewer">Viewer</option>
</select></label>
<button type="submit">Log in (dev only)</button></form>
<p class="muted">Seeded dev users: jeremy.davis (admin), sample.editor
(editor), sample.viewer (viewer).</p>
""".format(csrf=_csrf_field(ctx))
    return _layout("Dev login", ctx.user, body, ctx.q("msg"))


def dev_login_post(ctx):
    from auth import make_session, session_expiry_header
    bad = _check_csrf(ctx)
    if bad:
        return bad
    username = ctx.f("username").strip()
    role = ctx.f("role")
    if not username or role not in db.ROLES:
        return redirect("/login", "Username and a valid role are required.")
    row = db.get_user(ctx.conn, username)
    if not row:
        # Dev login is for users in the users table only. Sessions are
        # re-validated against that table on every request (auth.py), so
        # issuing a session to an unknown user would be dead on arrival.
        return redirect("/login",
                        "Unknown user. Ask an admin to add you first.")
    if db.is_disabled(row):
        return redirect("/login",
                        "Unknown user. Ask an admin to add you first.")
    display = row["display_name"]
    # Dev login honours the stored role; the role select is ignored for
    # existing users (it only ever mattered for unknown users, who can
    # no longer log in).
    role = row["role"]
    value = make_session(ctx.app.secret, username, role, display,
                         source="dev")
    resp = redirect("/", "Logged in as %s (dev)." % username)
    resp.headers["Set-Cookie"] = (
        "%s=%s; Path=/; HttpOnly; SameSite=Lax; Expires=%s"
        % (SESSION_COOKIE, value, session_expiry_header()))
    return resp


# A dummy hash used only so a login attempt for an unknown username
# costs about the same time as a real password check (it is never a
# real user's password, and it is never compared as a match — the
# username lookup already failed by then).
_DUMMY_HASH = None


def _dummy_hash():
    global _DUMMY_HASH
    if _DUMMY_HASH is None:
        _DUMMY_HASH = db.hash_password("no-such-user-dummy-password")
    return _DUMMY_HASH


def local_login_page(ctx):
    """GET /login in password mode: the PRODUCTION local login page.

    Visually and textually distinct from the dev login page: no
    "DEV LOGIN" banner, no role select, username + password only.
    """
    body = """
<h1>Sign in to ChamboGram</h1>
<p>Use the username and password your unit admin gave you. If you do
not have one yet, ask an admin to create your account.</p>
<form method="post" action="/login">{csrf}
<label>Username <input name="username" required autocomplete="username"
placeholder="e.g. jeremy.davis"></label>
<label>Password <input type="password" name="password" required
autocomplete="current-password"></label>
<button type="submit">Sign in</button></form>
<p class="muted">Five wrong passwords in a row lock this account for
15 minutes. If you are locked out, ask an admin to reset your
password.</p>
""".format(csrf=_csrf_field(ctx))
    return _layout("Sign in", ctx.user, body, ctx.q("msg"))


def local_login_post(ctx):
    """POST /login in password mode: check username + password.

    Login failures never say which part was wrong (same message for an
    unknown username, a wrong password, a missing password, or a
    disabled account), so the page cannot be used to probe for real
    usernames. That includes the lockout itself: the 5th failure gets
    the same generic error as any other wrong password — saying
    "locked" there would confirm the account exists after 5 tries.
    The lockout is revealed only to someone who presents the CORRECT
    password while the account is locked (they already proved they
    know it). A wrong password while locked also gets the generic
    error, with a dummy hash check so the timing matches a real check.
    Passwords are never logged. Failed attempts are counted per
    account; five in a row lock the account for 15 minutes
    (db.record_failed_login). There is one lockout wording, used in
    the single place a lockout is ever revealed (below).
    """
    from auth import make_session, session_expiry_header
    bad = _check_csrf(ctx)
    if bad:
        return bad
    username = ctx.f("username").strip()
    password = ctx.f("password")
    row = db.get_user(ctx.conn, username)
    # Tolerates a pre-migration row (no password_hash column yet):
    # such a user simply has no password set.
    stored = (row["password_hash"]
              if row is not None and "password_hash" in row.keys()
              else "")
    if row is None or not stored:
        # Unknown user, or a user with no password set: same generic
        # error, same ~cost (dummy hash check), no lockout row to count.
        db.verify_password(password or "x", _dummy_hash())
        return redirect("/login", "Wrong username or password.")
    if db.is_disabled(row):
        # Disabled account: same generic error as every other failure,
        # and the same dummy hash check as the unknown-user branch —
        # returning immediately here would let timing tell a disabled
        # account apart from an unknown username.
        db.verify_password(password or "x", _dummy_hash())
        return redirect("/login", "Wrong username or password.")
    if db.account_locked(row):
        if db.verify_password(password, stored):
            # Correct password, locked account: the one place the
            # lockout is revealed.
            return redirect(
                "/login",
                "Too many wrong passwords. This account is locked for "
                "15 minutes — try again later, or ask an admin to reset "
                "your password.")
        # Wrong password while locked: generic error, dummy hash check
        # for timing parity with a real check.
        db.verify_password(password or "x", _dummy_hash())
        return redirect("/login", "Wrong username or password.")
    if not db.verify_password(password, stored):
        db.record_failed_login(ctx.conn, username)
        return redirect("/login", "Wrong username or password.")
    db.record_successful_login(ctx.conn, username)
    value = make_session(ctx.app.secret, username, row["role"],
                         row["display_name"], source="password")
    resp = redirect("/", "Signed in as %s." % username)
    resp.headers["Set-Cookie"] = (
        "%s=%s; Path=/; HttpOnly; SameSite=Lax; Expires=%s"
        % (SESSION_COOKIE, value, session_expiry_header()))
    return resp


def logout_page(ctx):
    """GET /logout only renders a confirmation form — it logs nobody out.

    The actual logout is POST + CSRF (logout_post), so a stray GET (a
    prefetched link, an <img> tag on another page) cannot log the user
    out.
    """
    body = """
<h1>Log out</h1>
<p>End your session on this browser?</p>
<form method="post" action="/logout">{csrf}
<button type="submit">Log out</button></form>
<p><a href="/">&larr; Back to the dashboard</a></p>
""".format(csrf=_csrf_field(ctx))
    return _layout("Log out", ctx.user, body, ctx.q("msg"))


def logout_post(ctx):
    bad = _check_csrf(ctx)
    if bad:
        return bad
    resp = redirect("/login", "Logged out.")
    resp.headers["Set-Cookie"] = (
        "%s=; Path=/; HttpOnly; SameSite=Lax; Expires=Thu, 01 Jan 1970 00:00:00 GMT"
        % SESSION_COOKIE)
    return resp


def logout(ctx):
    # Backwards-compatible name; GET now only shows the confirm page.
    return logout_page(ctx)


# ---------------------------------------------------------------- routing
GET_ROUTES = {
    "/": home,
    "/muster": muster,
    "/roster": roster,
    "/person": person,
    "/vehicles": vehicles,
    "/equipment": equipment,
    "/events": events,
    "/event": event,
    "/event/new": event_new,
    "/calendar": calendar,
    "/docs": docs,
    "/download": download,
    "/sp/download": sp_download,
    "/announcements": announcements,
    "/audit": audit_page,
    "/admin/users": admin_users,
    "/settings": settings,
    "/login": login_page,
    "/logout": logout_page,
}

POST_ROUTES = {
    "/login": login_post,
    "/logout": logout_post,
    "/muster/set": muster_set,
    "/roster/add": roster_add,
    "/roster/import": roster_import,
    "/person/upload": person_upload,
    "/person/delete": person_delete,
    "/person/movement": person_movement,
    "/vehicles/add": vehicles_add,
    "/vehicles/set": vehicles_set,
    "/vehicles/delete": vehicles_delete,
    "/equipment/add": equipment_add,
    "/equipment/set": equipment_set,
    "/equipment/delete": equipment_delete,
    "/event/add": event_add,
    "/event/delete": event_delete,
    "/event/milestone/add": milestone_add,
    "/event/milestone/toggle": milestone_toggle,
    "/event/tasking/add": tasking_add,
    "/event/tasking/toggle": tasking_toggle,
    "/event/upload": event_upload,
    "/docs/upload": docs_upload,
    "/docs/delete": docs_delete,
    "/sp/upload": sp_upload,
    "/announcements/add": announcements_add,
    "/announcements/delete": announcements_delete,
    "/admin/users/add": admin_users_add,
    "/admin/users/password": admin_users_password,
    "/admin/users/disable": admin_users_disable,
    "/admin/users/role": admin_users_role,
    "/admin/users/remove": admin_users_remove,
    "/settings/sp/discover": settings_sp_discover,
    "/settings/sp/map": settings_sp_map,
}
