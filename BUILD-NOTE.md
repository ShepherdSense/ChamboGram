# ChamboGram (18 ASOG Unit Hub) — Build Note

**Date:** 2026-12-02
**Repo:** `~/workspace/unit-accountability-build/` (local git only, no remote, never pushed)
**Head:** `fea85f3` ("Fix 5 re-review nits: disabled-admin guard exemption, disabled-login dummy hash, dashboard overdue/future caps, DEPLOY-NIPR lockout + TDY wording")
**Commits:** dcc5740 core app → da1bb56 connector seams → 51df9a7 test suite → ecdce33 docs → 76a1ba7 reviewer fixes → 9bec0c6 regression tests → 4716544 password login + plain-step docs → c21ccc7 movements + calendar → 893e23e review fixes → 4eb12d7 rename + badge icon → 8c43dbe pinned icon file → fea85f3 re-review nits
**Zip:** packaged by the coordinator from this head (one all-in-one zip — see below). Previous zip: `unit-accountability-app-9bec0c6.zip` — 88,551 B, md5 `96c6bed6188802c8fafe6a9e4cb08ff2`, 30 entries (from `git archive`, clean tree, no `data/`, no `__pycache__`, no config secrets)

**Status: BUILT. Rename + badge icon applied, 195 tests green, smoke scripts 27/27 password, 18/18 movements/calendar, 14/14 branding. Focused re-review returned SHIP; its 5 remaining non-blocking nits are fixed in commit fea85f3 (see below). Nothing pushed, nothing published. Unit-internal app — never publish publicly.**

**Packaging (Jeremy, Dec 2): ONE all-in-one zip.** The recipient extracts one zip and has everything: full app source, `README.md`, `DEPLOY-NIPR.md`, this build note (placed at the top level of the zip by the coordinator — it lives outside the repo, in this deliverables folder), `start.bat` / `start.sh`, `set-admin-password.bat` / `set-admin-password.sh`, and the config examples (`config/sharepoint.example.json`, `config/powerbi.example.json`), and the icon file `static/chambogram-icon.png` — the coordinator also places a copy of the icon at the top level of the zip. No sidecar files. `DEPLOY-NIPR.md` says so in its first lines.

## Stack
Python 3 stdlib only (`http.server` + `sqlite3`) + SQLite file under `data/`. Zero third-party dependencies, zero CDNs, zero external network requests for built-in features. One-command start: `python3 app.py` (default 127.0.0.1:8080), plus `start.bat` / `start.sh`.

## What it is
A self-contained web app a unit IT shop hosts on NIPR; any government machine with a browser opens it, no per-machine install, no public internet at runtime.

- **Commander dashboard (home page):** wave-tops cards — readiness (computed), people/accountability, taskers (open / due soon / overdue), upcoming events, vehicles, equipment, recent documents. Each card drills down to detail. iOS-like dark glassy cards, warm amber accent. No purple in the interface — purple lives only as a small accent in the badge icon (Jeremy's call, Dec 2; see the rename section below).
- **People accountability:** roster (name, rank, section, contact), accounted-for status (PRESENT / ACCOUNTED-ELSEWHERE / UNACCOUNTED / ON LEAVE / TDY), grouped by section, quick muster view with one-click status change and summary counts, CSV import.
- **Large-event planning:** events with dates, milestones/timeline, taskings with owner + due date + done state.
- **Vehicles / equipment (bones-level lists):** identifier, type, status (available / in maintenance / deployed), assignee; item, quantity, status, location.
- **Uploads:** files/pictures attachable to a person record or an event — 10 MB cap, extension allowlist, safe filenames, served as downloads.
- **Big-things-coming-up board:** upcoming events + announcements on the dashboard/home.
- **Document library:** upload, download, search by name/description.
- **Roles + audit log:** admin / editor / viewer, server-side enforcement on every mutating endpoint; every change writes an audit row (who changed what, when).
- **Admin handover (required feature, tested):** Jeremy Davis (`jeremy.davis`) is the seeded initial admin with full rights to everything. Admins can be added/removed freely, multiple concurrent admins supported. Last-admin guard refuses removing/demoting the last admin. Recovery via `python3 app.py --add-admin <username>` or `UNIT_BOOTSTRAP_ADMIN` (create-if-missing only, one-shot — documented in DEPLOY-NIPR.md). No single-person dependency: the app keeps working after Jeremy leaves the unit ~Jan 2027.
- **In / out-processing + TDY form (NEW, commit c21ccc7, Jeremy-approved Dec 2):** a form on a person's record — type (in-processing / out-processing / TDY / leave), departed date, expected return date, GOV yes/no, reachable yes/no + contact method, destination, notes. One `movements` row per submission; the latest is what the muster view shows. Submitting updates the person's status automatically using ONLY the existing statuses (in → PRESENT, out → ACCOUNTED-ELSEWHERE, tdy → TDY, leave → ON LEAVE) — no new statuses invented. Muster view gains a "Due back" column and flags overdue returns (return date passed, person not marked back); the dashboard accountability card flags them too. Validation: type + real departed date required, return date optional but never before departed. Audit rows for the movement and the status change; editor/admin only (viewers get a clean 403 but can see the history).
- **Built-in calendar (NEW, commit c21ccc7, Jeremy-approved Dec 2):** month view at `/calendar` (in the nav), Sunday-start grid, prev/next month + Today links. It is a VIEW over data already in the app — one function, `db.calendar_items()`, is the single source for the calendar page AND the dashboard's "Big things coming up" card (today through 60 days), so a date entered once shows up on the dashboard, the calendar, and the muster view consistently. Shows events (single day), TDY/leave/out-processing ranges (each day from departed to return; no return date = departed day only), and OPEN tasker due dates (done taskers leave the calendar), with overdue taskers flagged. Clicking a day shows that day's items; clicking an item goes to its detail (event, person, or the tasker's event). The calendar stores nothing itself. No external calendar sync in this version (no Google/Outlook import — NIPR, zero external dependencies); noted as a possible later seam in DEPLOY-NIPR.md Appendix C, NOT built now.
- **Rename to ChamboGram + badge icon (NEW, commit 4eb12d7, Jeremy-approved Dec 2):** the app is now called **ChamboGram** everywhere it names itself — page titles (`<title>… — ChamboGram</title>`), the header brand (icon + "ChamboGram", with "18 ASOG Unit Hub" kept only as the subtitle line), the login page ("Sign in to ChamboGram"), the `Server` header (`ChamboGram/1.0`), the startup line, the launchers, the config examples, README, and DEPLOY-NIPR.md. Paths and hostnames renamed with it: extract to `C:\ChamboGram\` / `/opt/chambogram/`, nginx example uses `chambogram.local` and `chambogram.crt` / `chambogram.key`, the Entra app-registration example is named "ChamboGram". A repo-wide check (`tests/test_branding_icon.py`) asserts no file still uses the old name as the app's name.
  - **Icon — the REAL badge, themed, PINNED file (commit 8c43dbe).** The shipped icon is the coordinator-pinned file `chambogram-icon.png` in this deliverables folder — themed from the real unit patch photo `icon-work/18asog-badge-fullcolor.jpg` (green dragon, clouds, lightning): dark glassy tile, warm amber lightning, purple tint in the clouds and on the scales. 1600×1600 RGB PNG, 1,170,256 B, md5 `08fdeaf6fa0bc22b27dcbd2ce3eb7a92`. It is copied byte-identical into the repo at `static/chambogram-icon.png` (md5 verified on copy) and served by the app as the favicon (`/favicon.ico`), the header brand mark, and the apple-touch-icon; the coordinator ships the same file at the top level of the zip. Do NOT regenerate or replace it without Jeremy/coordinator sign-off — the icon test pins its md5. Static serving is an allowlist (`app.py` `_STATIC_FILES`: `style.css`, `chambogram-icon.png`, `/favicon.ico`); any other `/static/` path is a 404, so no path traversal. (History: commit 4eb12d7 first shipped a locally generated icon themed from the Wikimedia Commons emblem file `USAF - 18th Air Support Operations Group.png`; the coordinator then pinned this patch-photo icon and it replaced the generated one in 8c43dbe.)
  - **Purple accent — the ONE exception (Jeremy, Dec 2, ~12:19 EST).** A SMALL amount of purple is in the badge icon only: purple tint in the clouds and on the dragon's scales. That is the one place purple comes back; the app UI itself stays exactly as designed (dark glassy, warm amber, no purple in the interface). Do NOT "fix" the purple out of the icon — it is deliberate.
- **Power BI seam:** dashboard widget slot(s) for Power BI tiles via the REST API / embed flow; IT supplies workspace/report IDs. Config via `config/powerbi.json` (example file provided); setup in DEPLOY-NIPR.md §8.
- **Fusion rule (same as Outride):** sources corroborate into one dashboard picture; a missing/unconfigured/failing source degrades gracefully — its slot shows "not connected" / "unavailable", never breaks the dashboard or the built-in numbers.

## Auth / security — read this honestly
- **CAC login is the intended production auth but is NOT verified here.** The seam is a single `auth.py` module: production path reads identity from the `X-Remote-User` header supplied by a CAC-terminating reverse proxy on the same host (example nginx config in DEPLOY-NIPR.md Appendix A). The app binds 127.0.0.1 by default; `--host 0.0.0.0` is a warned escape hatch only, and the header is trusted only from a loopback TCP peer.
- **Local password login (NEW, commit 4716544, Jeremy-approved Dec 2):** for units that cannot use CAC. Turned on explicitly with `UNIT_AUTH_MODE=password` (one line in `start.bat` / `start.sh`); anything else — unset, empty, or a typo — is CAC. The two modes never mix: in CAC mode the password login page is disabled and password sessions are ignored; in password mode the `X-Remote-User` header is ignored entirely. Passwords are stored hashed only (stdlib `hashlib.scrypt`, per-user random 16-byte salt, format `scrypt$n$r$p$salt$hash`), never plaintext, never reversible, never logged — audit rows record only that a password was set/reset. No default password exists anywhere in the repo, docs, or tests. First admin sets their password via `python3 app.py --set-password <user>` (typed twice, never echoed) or the one-click `set-admin-password.bat` / `.sh` wrappers; `--add-admin` also prompts for a password when password mode is on. Policy: minimum 8 characters. Lockout: 5 failed attempts → 15-minute lock; a good login or an admin reset clears it. Login errors never say which part was wrong (except lockout). Admin-only account management on Users & roles: create with role + password, reset password (also unlocks), disable/enable — a disabled account cannot log in by any path and its live sessions die on the next request; last-admin guard applies to disable, same as remove/demote; non-admins get a clean 403. Sessions reuse the existing HMAC cookie; the signed payload now carries its source (`dev`/`password`) and is only honoured in the mode that issued it. Existing databases gain the four new `users` columns (`password_hash`, `disabled`, `failed_attempts`, `locked_until`) via a guarded migration in `db.init_db`; old rows default to no-password / enabled / never locked.
- **Dev-mode login** (username + role select) is for testing only, clearly labeled "DEV LOGIN — NOT FOR PRODUCTION" in the UI and code, disabled unless `UNIT_DEV_LOGIN=1`, and requires the user to already exist in the users table. Turning dev login off kills all live dev sessions immediately (sessions are re-validated against the users table on every request; removed/demoted/disabled users lose access at once). The dev login page and the production password login page are separate handlers and separate pages (`/login` dispatches on mode) so the two can never be confused in code or UI.
- Sessions: HMAC-signed cookies, 12 h expiry. Data stays local (single SQLite file + `data/uploads/`). Uploads are type/size-checked, never executable, never AV-scanned by the app (NIPR host AV is IT's layer — documented).

## Verification
- **Full suite: 195 tests, 0 failures** (`python3 -m unittest discover -s tests`, ~7 s, serial). Was 192 at 8c43dbe; +3 new tests in commit fea85f3 (see re-review nits below). All 3 new tests were verified to FAIL on the pre-fix code (stash check) and pass after.
- **Re-review nits fix round (commit fea85f3, Dec 2):** the focused re-review returned SHIP with 5 non-blocking should-fix items; all 5 fixed, no new features, no zip built (coordinator packages it):
  1. **Disabled-admin cleanup trap:** with 1 enabled + 1 disabled admin, removing/demoting the disabled admin was refused by the last-admin guard (`count_admins` counts enabled only, so it read 1). Fix: `db.set_user_role` / `db.remove_user` skip the guard when the target is already disabled — removing/demoting one cannot strand the unit. New test `test_disabled_admin_can_be_removed_and_demoted` (remove + demote of a disabled admin succeed; removing/demoting the last ENABLED admin is still refused).
  2. **Disabled-login timing tell:** the disabled-account branch in `handlers.local_login_post` returned the generic error immediately, skipping the dummy scrypt check the unknown-user branch runs. Fix: it now runs `verify_password(password or "x", _dummy_hash())` first. New test spies on `db.verify_password` and asserts exactly one dummy-hash call.
  3. **Dashboard "Big things coming up" hid future items:** overdue rows were prepended, then the whole list was truncated to 8 — with 9+ overdue items no future item ever showed. Fix: overdue and future rows are capped separately at 8 each, with an overflow row ("…and N more overdue / N more coming up — see the calendar"). New test: 9 overdue taskers + a future event — the event still shows and "1 more overdue" appears.
  4. **DEPLOY-NIPR.md §6 overstated lockout visibility:** "The sign-in page tells them they are locked out" is only true for a CORRECT password while locked; a wrong password gets the generic error by design. Softened to say so.
  5. **DEPLOY-NIPR.md §10 TDY troubleshooting incomplete:** added that a trip also disappears from the calendar once the person has been marked back on the Muster page.
  - Live smoke after the fix: real server on a temp port in password mode — `/login` 200 with the "Sign in to ChamboGram" form and the 15-minute lockout note; anonymous dashboard request returns 200, no 500.
- **Regression proof: 37 of the 43 new tests fail/error on the pre-fix code** (verified in a temp worktree at `ecdce33`; the 6 that pass on old code are guard/preserved-behavior cases).
- **Smoke test (live server, temp port, temp data dir): 19/19 passed** — bootstrap not promoting, bad ids → 302 (not dropped connections), garbage Content-Length → 400, oversized body → 413, event/tasking/upload/download flows, deleted event's download → 404, dev session dead after dev login off, loopback proxy header → admin dashboard, logout confirm page.
- **Password-login smoke test (live server, temp port, temp data dir, `/tmp/smoke_password.py`): 27/27 passed** — first-admin password set + stored as scrypt hash, production sign-in page (no DEV LOGIN text), wrong password → no session, correct admin login → dashboard, admin creates a user with a password, logout, new user logs in, editor cannot reset/disable (403), 5 wrong passwords → lockout (right password refused), admin reset unlocks, admin disables account → live session dies on next request + login refused, forged `X-Remote-User` ignored in password mode, CAC mode re-boot: proxy header still signs in, `/login` explains CAC, password POST → 403, CLI `--set-password` exits 0 and confirms. Note: the smoke script is not in the repo (kept in /tmp); the same flows are covered by `tests/test_password_auth.py` over HTTP.
- **Movements + calendar smoke test (live server, temp port, temp data dir, `/tmp/smoke_movements_calendar.py`): 18/18 passed** — person page shows the form, TDY form submits and sets status + history, muster shows due-back, dashboard coming-up lists the TDY, calendar shows the range on departed/middle/return days and not the day after, month grid renders with nav, overdue leave flagged on muster and dashboard, return-before-departed refused with status unchanged, viewer cannot submit (403) but sees history without the form.
- **Branding + icon smoke test (live server, temp port, temp data dir, `/tmp/smoke_branding.py`): 14/14 passed** — server starts, login page says "Sign in to ChamboGram" (no old name), page links the icon, `Server` header is `ChamboGram/1.0`, icon served 200 as PNG (1,170,256 B), `/favicon.ico` serves the icon, unknown static path 404, admin login succeeds, dashboard header shows the ChamboGram brand + icon mark with the "18 ASOG Unit Hub" subtitle, dashboard title is ChamboGram. The icon was also eyeballed as a rendered image (real dragon badge, dark glassy tile, amber lightning, purple tint in the clouds and on the scales).
- **Static no-external-URL test** passes for `templates/` + `static/`; the only external URLs in served output are Power BI `embedUrl` links, which appear solely when that connector is configured (links, not fetches). Zero established connections observed while exercising all pages (builder smoke test via `/proc/net/tcp`).
- **Reviews (standing rule):** two independent reviewers, both SHIP-AFTER-FIXES — reviewer 1: 6 blocking + 16 should-fix; reviewer 2: 3 blocking + 9 should-fix (overlapping roots). All fixed in commit 76a1ba7; **focused re-review of the fix commit: SHIP** — all 6 blocking fixes verified in code and by tests, 8 should-fix items spot-checked, no remaining blocker. **Follow-up review of the password-login + movements/calendar work: SHIP-AFTER-FIXES** — suite 176/0 and both smoke scripts re-run and confirmed by the reviewer, scrypt hashing, mode separation, lockout-across-restart live, and migration all confirmed, docs labels confirmed. One blocking bug + seven should-fix items, ALL fixed in commit 893e23e (7 new regression tests; suite now 183/0, both smokes re-run 27/27 and 18/18):
  - **B1 (blocking):** last-admin guard defeated when another admin was already disabled — `count_admins` counted `role='admin'` with no disabled filter, so two admins could be disabled one after the other until zero enabled admins were left (reproduced live by the reviewer). Fix: `count_admins` counts enabled admins only (`WHERE role='admin' AND disabled=0`) — one line fixes disable, remove, and demote, and the Users page "Admins: N" counts enabled admins. `set_user_disabled` is also idempotent now.
  - **S1:** lockout counter never reset on expiry — fixed in `record_failed_login` (expired lockout restarts the count at 0).
  - **S2:** lockout message leaked account existence — the 5th failure and a wrong password while locked now get the generic error; the lockout is revealed only to a correct password while locked, with a dummy hash check for timing parity.
  - **S3:** in-processing rendered as a range — `calendar_items` clamps it to a single day, matching its spec.
  - **S4:** calendar showed stale ranges for people marked back — a movement renders only while the person is still away or the trip has not started yet; in-processing arrivals always render on their day.
  - **S5:** dashboard coming-up card omitted overdue items — overdue taskers and overdue returns now lead the card, flagged overdue.
  - **S6:** `local_login_post` was the one login path not tolerant of a pre-migration row — guarded with `"password_hash" in row.keys()`.
  - **S7:** docs nits — README step 3 says to do DEPLOY §3 BEFORE starting the app in password mode; DEPLOY §6 movement step 4 says "the entry with the latest departed date"; one lockout wording ("locked for 15 minutes") everywhere.

## Docs rewrite (Jeremy, Dec 2 — same commit 4716544)
`README.md` and `DEPLOY-NIPR.md` were rewritten for non-technical readers: plain numbered steps, no jargon — extract the zip → start the app → first login → add people → done. Admin handover, password setup/reset/lockout, and SharePoint/Power BI are kept equally short and plain. Deep detail moved to the DEPLOY appendices (A: CAC setup with the nginx example; B: security notes for IT; C: what the app can/cannot do) and to this build note. Every step in the guides is something the app can actually do (UI labels checked against `handlers.py`: "Add a person", "Import roster (CSV)", "Remove person", "Reset a password", "Disable"/"Enable"). `DEPLOY-NIPR.md` states in its first lines that everything is inside the one zip. Section numbers changed in the rewrite (§3 password setup, §6 admin jobs/recovery, §8 SharePoint, §9 Power BI, Appendix A CAC); all `§` cross-references in `app.py` / `handlers.py` / launchers were updated to match. New one-click helpers added to the zip so the docs' first-login steps are genuinely simple: `set-admin-password.bat` / `.sh` (run the documented `--set-password jeremy.davis` step).

## Assumptions made for the open questions (all recorded in README + DEPLOY-NIPR.md)
- Password login: minimum 8 characters; 5 failed attempts → 15-minute lockout; lockout is per-account and survives restarts (stored as an epoch timestamp in the DB); a disabled account cannot log in by any path and loses live sessions; unknown usernames get the same generic error as wrong passwords (no user-enumeration via the login page); no password expiry, no forced change on first login — an admin sets the password and tells the user in person.
- Movements: the latest submission is the one that counts for status and due-back; history is kept, nothing is ever closed out automatically. A movement with no return date never counts as overdue. A person whose status was set by hand on the muster page (no movement row) also never counts as overdue. Return date equal to departed date is allowed (same-day trip).
- Calendar: month view starts on Sunday (US convention); the dashboard card shows today through 60 days out; done taskings leave the calendar; a movement already under way shows on the dashboard by its return date ("Due back …").
- Requesting unit is 18 ASOG (to confirm with Jeremy).
- Roster via manual entry + CSV import; any editor/admin marks status; no scheduled muster check-ins; new people default UNACCOUNTED.
- Events + milestones + taskings (no full project-management features).
- Uploads: 10 MB cap, allowlist only, no retention rule, no app-side AV scan.
- Multiple admins, no per-section admin scoping.
- NIPR-connected only (no offline use).
- Vehicles/equipment are bones-level lists.
- Readiness = mean of accounted% / taskers-on-track% / vehicles-available%, empty domains excluded; malformed tasker dates go to a `needs_attention` bucket excluded from the on-track %.
- Seed data is clearly-marked SAMPLE (fake names); wipe before real use (delete `data/` or follow README).
- Unknown CAC proxy identities get viewer access by design (IT to confirm that's intended).
- Audit log is readable by viewers (design choice; confirm with the unit).

## Still unverified (by design — no access from here)
- **CAC login** — proxy-header seam built and documented, never run against a live CAC/PKI setup.
- **Password login on a real unit host** — built, unit/integration/HTTP-tested and live-smoke-tested here (temp port, temp data dir), never run on the NIPR host with real users. In particular: the Windows double-click paths (`start.bat`, `set-admin-password.bat`, getpass prompt in a Windows console) are untested from here — the CLI `--set-password` was verified on Linux only (piped stdin). Lockout surviving a restart was live-tested by the reviewer (5 failures → restart → still locked).
- **Movements + calendar with real unit data** — tested here on seed/sample data only. The fresh-user reviewer read happened (verdict SHIP-AFTER-FIXES; all 8 findings fixed in 893e23e), but no run on the NIPR host with real unit data yet.
- **External calendar sync** — deliberately NOT built (no Google/Outlook import). Noted as a possible later seam in DEPLOY-NIPR.md Appendix C.
- **SharePoint Graph connection and Power BI REST connection** — mocked tests only, never run against a live government tenant. Labeled `UNVERIFIED-ON-LIVE-SHAREPOINT` / `UNVERIFIED-ON-LIVE-POWER-BI` in code, README, and DEPLOY-NIPR.md. No tenant/site/workspace/report IDs exist anywhere (placeholders only).
- Remote-peer header rejection verified at unit level only (FakeHandler with non-loopback client_address); the smoke client is itself loopback.
- Per-request-connection/WAL concurrency not load-tested under simultaneous writers (SQLite serializes with a 30 s busy timeout).

## GitHub distribution (Dec 2, evening — addition, history above unchanged)

**Why:** Jeremy reversed the earlier "no GitHub copy" call on the voice call Dec 2 evening: coworkers cannot be expected to build the app with Python on a NIPR computer, so GitHub (private repo `ShepherdSense/ChamboGram`) becomes the build + download channel. He approved "get that private GitHub repo going and just make sure that it can compile it and build it." He will download and test the built file himself before coworkers use it. The live app still runs on the NIPR host — GitHub hosts nothing; it only builds the download. The repo is PRIVATE: a link alone does not grant access, each coworker must be added as a collaborator (stated in README.md).

**What changed in this tree vs. head `fea85f3` (the delivered app):**
- `.github/workflows/build-release.yml` — GitHub Actions. On push to `main`: `test` job (Ubuntu, Python 3.12, full suite, builds `chambogram.zip` via `tools/make_release_zip.py`, uploads it as an artifact) and `build-exe` job (Windows, suite again, PyInstaller onefile `chambogram.exe` with the badge as its icon, uploads it as an artifact). On tag `v*`: `release` job downloads both artifacts, adds the exe into the zip (`tools/combine_release_zip.py`), and publishes both as release assets via `softprops/action-gh-release@v2`. Workflow YAML validated with `python yaml` + actionlint v1.7.7 (clean). Nothing here deploys or hosts the app.
- **Frozen-path fix (the one code change, needed so the exe works):** a PyInstaller onefile exe runs from a temp extraction dir that is deleted on exit. `app.py` now resolves the default data dir next to the exe when `sys.frozen` is set (database, uploads, session secret persist); `sharepoint.py` / `powerbi.py` resolve their config files next to the exe the same way. Static files and templates deliberately stay in the bundle (they are extracted to the temp dir at runtime). Non-frozen behavior is byte-identical. Covered by 4 new tests in `tests/test_frozen_paths.py` (2 of them verified to fail on the pre-fix code).
- `tools/make_release_zip.py` — deterministic zip builder (same layout as the delivered `chambogram-fea85f3.zip`: everything under one `chambogram/` folder; excludes `.git`, `.github`, `tools/`, `data/`, `__pycache__`, `dist/`, `build/`). `tools/combine_release_zip.py` — adds the exe into the zip for the release asset. Both are used by the workflow and were dry-run locally.
- `start-chambogram.bat` / `set-admin-password-exe.bat` — double-click launchers for the exe build (password mode on, first-admin password setup). `start.bat` / `start.sh` / `set-admin-password.bat` / `.sh` (Python path) are unchanged.
- `README.md` rewritten for the download flow (Releases → `chambogram.zip` → extract → set password → double-click → `http://127.0.0.1:8080`), keeping the condensed user guide (sign-in modes, features, roles, handover, SharePoint/Power BI). It states the private-repo collaborator rule plainly.
- `.gitignore` extended with `dist/`, `build/`, `*.spec`, `chambogram.zip`, `chambogram.exe`, `chambogram.ico`.
- No PyInstaller spec file is checked in (deliberate): the build is fully described by the workflow's CLI flags, so there is no spec to drift. If a pinned spec is ever wanted, generate it once from a green Actions run and check it in then.

**Verification in this sandbox (this tree):** full suite **199 tests, 0 failures** (195 from `fea85f3` + 4 new frozen-path tests; new tests verified to fail 2/4 on pre-fix code). PyInstaller Linux onefile smoke: built and run (see below).

**Still unverified — the Windows exe:** this sandbox is Linux, so no Windows exe can be built or run here. The Windows exe is produced only by the GitHub Actions `windows-latest` runner and is **unverified until the first Actions run** — Jeremy's own download-and-test is the first verification (his call). The Linux onefile build is the smoke proof that the PyInstaller packaging path works: same flags (minus the Windows `;` data separator and the `.ico`), same frozen-path fix, served the dashboard and passed the password login over HTTP. If the first Actions run fails, the failure is in the Windows step (PyInstaller/Pillow/icon), not the app — the zip artifact from the same run still works with Python.

## Review of this GitHub prep (Dec 2, evening) — DO-NOT-SHIP, then fixed
- Independent reviewer (fresh subagent, did not write the code): **DO-NOT-SHIP** on first pass. It re-ran the suite (199/199 green, confirmed), re-verified the pre-fix failure claim (2/4 new tests fail pre-fix), re-built and re-ran the Linux onefile smoke itself (login + dashboard + restart persistence all confirmed), and re-ran actionlint (clean).
- **B1 (blocking, fixed):** `tools/make_release_zip.py` included its own output file when run in-tree, as the workflow runs it — the zip swallowed itself (reviewer reproduced: 430 MB in ~17 s, /tmp full, `OSError: No space left`). The builder's first dry run only worked because the output was outside the tree. Fix: the builder now resolves the output path and skips it in the walk. Re-verified by running exactly `python tools/make_release_zip.py chambogram.zip` from the repo root: 36 files, integrity clean, no `chambogram/chambogram.zip` entry.
- **S1 (fixed):** local branch was `master`, workflow triggers only on `main` — renamed to `main` before first push.
- **S2 (fixed):** `DEPLOY-NIPR.md` contradicted the exe flow (demanded Python 3.10+, only listed the Python launchers). Added an exe-first note at the top and a skip-step-1 line in §3.
- **S3 (fixed):** README now states the Windows exe is untested until Jeremy's download-and-test.
- **S4 (fixed):** `app.py --add-admin` abort hint is now exe-aware under `sys.frozen`, and prints a line when no password is asked because password mode is off (CAC mode).
- **S5 (fixed):** `tools/combine_release_zip.py` no longer uses deprecated `tempfile.mktemp` (`mkstemp` instead).
- Also from the review notes: `pip install` in the workflow is now pinned (`pyinstaller==6.22.3 pillow==13.0.0` — the Pillow icon conversion was verified locally, `.ico` valid); the frozen-static test docstring now says the live smoke, not the test, is the proof for static resolution.
- Reviewer observation, checked and NOT a finding: anonymous `GET /admin/users` returns HTTP 200 — but the body is the "Log in / Sign in" page (1,086 B), not the admin page. No user data is served to anonymous requests. (Whether a login interstitial should be a 302 instead of a 200 is a design nit in the delivered app, untouched here.)
- Focused re-review: **SHIP** (fresh subagent, Dec 2 evening). All
  six fixes re-verified by re-running: B1 in-tree zip build (36
  files, clean, no self-entry, size stable); branch `main`; DEPLOY
  exe routing; README exe caveat; S4 live (both modes); combine with
  a dummy exe (37 files, clean); pins + docstring confirmed; suite
  199/199 green; actionlint clean. Two non-blocking notes: DEPLOY
  §4 now also names `start-chambogram.bat` (fixed in the commit
  after the re-review); the frozen `--add-admin` hint string is
  code-verified only until Jeremy's Windows download-and-test.

## Windows build fix (Dec 2, evening) — run #7 failed, fixed here

**What happened:** the first Actions run after the repo went up
(run #7, commit `cc62d79`) failed the `build-exe` job on Windows:
199 tests, 2 failures + 4 errors, all Windows-only. The `test` job
(Ubuntu) was green and the zip artifact built fine. PyInstaller never
ran — the exe was not built. The local repo had drifted from GitHub
(the distribution prep was added directly on GitHub), so the fix
started by syncing the local tree to byte-identical with GitHub
@`cc62d79` (commit `7f671fa`, local branch renamed `master` → `main`),
then fixing, in this order:

**Failure 1 — frozen-path tests (2 failures, test-only, no app bug).**
The first reading ("the frozen code drops the drive letter") was
backwards, and the log proves it: the assertion showed the app code
producing `D:\tmp\fakebin\config\sharepoint.json` while the test
expected `\tmp\fakebin\config\sharepoint.json`. The frozen code
resolves the exe path with `os.path.abspath(sys.executable)`, which
on the runner's Windows Python resolves the drive-less fake path
against the current drive (D:); the test built its expected paths
from the raw drive-less path. On Linux/macOS there are no drive
letters, so the suite was green here and the mismatch only showed on
Windows. Fix (commit `5373bf9`, tests only, then corrected by the review
round below): the test feeds the app the RAW drive-less fake exe
path and builds every expected path from `os.path.dirname(
os.path.abspath(FAKE_EXE))` — the app side resolves the drive via
`abspath`, the expectation side is the resolved path, so the two
agree on every platform, and on Windows the test now genuinely pins
the requirement (if the app code ever stopped resolving the drive,
the Windows run would fail). The first version of this fix instead
resolved `FAKE_EXE` itself before feeding it to the app; the
independent reviewer caught that both sides then started from the
same already-absolute string, so the app code's `abspath` step was
never exercised and the test could not discriminate — the fix was
restructured to the feed-raw / expect-resolved form and the claim
corrected in the test comment, this note, and the fix commit. The
frozen handling in `app.py` / `sharepoint.py` / `powerbi.py` was
already correct and is unchanged.

**Failure 2 — sqlite file locks (4 errors, tests only).** Each failing
test opened a sqlite connection to a temp `unit.db` and never closed
it before the `TemporaryDirectory` was deleted; Windows refuses to
unlink an open file (`PermissionError: [WinError 32]`), while POSIX
allows it — which is why the suite was green on Linux. These four
were the only tests violating the repo's own pattern (every other
test closes its connection before cleanup). Fix (commit `a49dfb1`):
close the connection before the temp dir exits — in the three
SharePoint discovery tests (with `try/finally` on the error path)
and, in `test_bootstrap_never_promotes`, keep the `AppState` the test
created and close its connection too (the test closed its own `conn`
but discarded the `AppState`, whose connection to the same `unit.db`
stayed open into `tearDown`). No retries, no `ignore_errors`: the
handles are closed. The review round then found the closes were
still unguarded on the assertion-failure path (a FAIL would turn
into a masking cleanup ERROR on Windows), so every test that closes
after asserts now closes inside `try/finally`: the three SharePoint
discovery tests, `test_bootstrap_never_promotes`,
`test_bootstrap_creates_missing_admin`,
`test_appstate_records_connector_error`,
`test_settings_lists_live_powerbi_reports`, plus the two
`sqlite3.connect` sites in `tests/test_password_auth.py`
(`test_old_database_gains_columns_and_keeps_working`,
`test_login_tolerates_pre_migration_row`) that the re-review found
in a full audit of every close in the suite.

**Verification:** full suite **199/199 green** on Linux after the
fixes, and again after the review round. Windows cannot run in this
sandbox, so the Windows proof is the next Actions run on the push of
these commits — the run must go green for both jobs before the exe is
treated as built. The frozen-path fix is verified by reasoning plus
the adjusted tests (the app is fed the raw drive-less exe and the
expectations are built from the resolved path, so the drive
resolution is genuinely exercised); the reviewer reproduced the run
#7 failure verbatim with the pre-fix test under a Windows path
simulation and confirmed the fixed test passes there and fails when
the app code's `abspath` step is dropped. The file-lock fix follows
the pattern every other passing test already uses, and the four
tests were the complete set of success-path leaks; the re-review's
full audit of every close in the suite found two more
assertion-path-only instances in `tests/test_password_auth.py`, also
fixed in `try/finally`.
