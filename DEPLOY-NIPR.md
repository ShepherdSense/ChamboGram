# DEPLOY-NIPR.md — setup guide for ChamboGram (18 ASOG Unit Hub)

**Everything you need is inside this one zip file.** Extract it and
you have the whole app: the program files, this setup guide, the
readme (`README.md`), the build note (`BUILD-NOTE.md`), the start
files (`start.bat` / `start.sh`), the first-password files
(`set-admin-password.bat` / `set-admin-password.sh`), and the
SharePoint/Power BI example configs (`config/*.example.json`). There
are no sidecar files and nothing else to download. This file is the
setup guide — it sits at the top level of the zip, next to `README.md`.

This app is **unit-internal only**. It runs on one computer on the
unit network and is never published publicly or pushed to a public
repo.

**If you downloaded the app from GitHub:** use the built program —
no Python needed. Extract the zip, double-click
`set-admin-password-exe.bat` once to set the first admin's password,
then double-click `start-chambogram.bat`. The steps below that mention
Python (`start.bat`, `set-admin-password.bat`) are the other way to
run it, for computers that already have Python. The rest of this
guide (sign-in, backup, SharePoint, Power BI, CAC) applies to both
ways — the only difference is how the program starts.

## 1. Before you start — what you need

1. A Windows or Linux computer on the unit network. This computer
   runs the app; everyone else opens it in a browser.
2. Python 3.10 or newer on that computer — ONLY if you run it the
   Python way (`start.bat` / `start.sh`). The downloaded program
   (`start-chambogram.bat`) needs no Python at all. To check for
   Python, open a command window and type `python --version`
   (Windows) or `python3 --version` (Linux). If it says the command
   is not found and you need the Python way, ask IT to install
   Python 3 first.
3. Ten minutes, and one person to be the first admin. The app starts
   with one admin: **Jeremy Davis, username `jeremy.davis`**.

No internet is needed to run the app. No extra programs to install.
No database to set up — the app keeps everything in one file
(`data/unit.db`) that it creates itself.

## 2. Pick how people sign in — one choice

Pick **one** of these before the first login. The app uses exactly
the one you pick.

- **Username + password.** People type a username and a password on
  a sign-in page. Use this when the unit does not use CAC cards for
  this app. No extra setup, no proxy, no CAC. Go to §3.
- **CAC card.** People sign in with their CAC. IT must set up a
  sign-in proxy first — the steps are in Appendix A. CAC sign-in has
  **not** been tested against a live CAC setup yet, so test it before
  relying on it. If you pick CAC, skip §3 and go to §4.

There is also a dev login page for testing only. It is off by
default. Leave it off.

## 3. Username + password setup (skip this if you picked CAC)

Do these steps in order, on the computer that runs the app.

If you run the downloaded program with `start-chambogram.bat`,
password sign-in is already on — skip step 1 and go to step 2.

1. **Turn password sign-in on.** Open `start.bat` in Notepad
   (Windows: right-click it, then Edit) or `start.sh` in a text
   editor (Linux). Find the line that says
   `REM set UNIT_AUTH_MODE=password` (Windows) or
   `# export UNIT_AUTH_MODE=password` (Linux). Delete just the
   `REM ` (or `# `) at the start of that line, then save the file.
   That one line is what turns password sign-in on.
2. **Set the first admin's password.** Double-click
   `set-admin-password.bat` (Windows) or run
   `sh set-admin-password.sh` (Linux). Type a password twice when
   asked. It must be at least 8 characters. Pick something strong
   that only Jeremy Davis knows — there is no built-in password, and
   nobody can sign in until this is done. The password is stored
   scrambled (hashed), never as plain text.
3. **Start the app.** Double-click `start.bat` (Windows) or run
   `sh start.sh` (Linux). A black window opens and stays open while
   the app runs. Do not close it. It should say
   `Auth mode: password` near the top.
4. **Sign in.** Open a browser and go to
   `http://127.0.0.1:8080`. You should see "Sign in to ChamboGram".
   Sign in as `jeremy.davis` with the password from step 2.
5. If the page instead talks about CAC, password sign-in is not on —
   go back to step 1 and check the line you edited.

## 4. Start the app (every time)

1. Double-click `start.bat` (Windows) or run `sh start.sh` (Linux).
   If you run the downloaded program instead, double-click
   `start-chambogram.bat`.
   Leave the black window open while the app runs.
2. Open a browser and go to `http://127.0.0.1:8080`.
3. To stop the app, close the black window (or press Ctrl+C in it).

To run it all the time, ask IT to set it up as a service that starts
itself (Windows: Task Scheduler; Linux: a systemd service running
the same start command, with the working directory set to the app
folder).

## 5. First jobs after signing in

Do these once, as the admin.

1. **Delete the sample data.** The app ships with fake sample names
   (they all say "Sample") so you can see how it looks. A yellow
   "SAMPLE DATA" banner shows while any sample record is left. Open
   each sample person on the Roster page and click **Remove person**,
   and delete the sample events, vehicles, and equipment the same
   way. When the banner is gone, the sample data is gone.
2. **Add your people.** On the **Roster** page, under "Add a person",
   fill in Name, Rank, Section / team, Contact, and Status, then
   click **Add person**. Or, under "Import roster (CSV)", pick a
   spreadsheet file saved as CSV with columns
   `name, rank, section, contact` and click **Import CSV**. New
   people start as Unaccounted.
3. **Add the other users.** On the **Users & roles** page, under
   "Add a user", fill in Username, Display name, and Role, and a
   password (at least 8 characters), then click **Add user**. Tell
   each person their username and password in person.
   Roles: **Viewer** can only look. **Editor** can change the roster,
   muster, events, taskings, documents, and announcements.
   **Admin** can do everything, including users and deletes.
4. **Check the home page.** It should show your people, not samples.

## 6. Everyday admin jobs

- **Someone forgot their password.** On the **Users & roles** page,
  under "Reset a password", pick the person, type a new password
  (at least 8 characters), and click **Reset password**. Tell them
  the new password in person — never write it in an email or a
  shared note. Resetting a password also unlocks the account (see
  below).
- **Someone typed the wrong password too many times.** Five wrong
  passwords in a row lock that account for 15 minutes. If they sign
  in with the right password while locked, the page tells them they
  are locked out (a wrong password just gets the usual "wrong
  username or password"). Wait 15 minutes, or reset their password
  (above) to unlock them at once.
- **Someone goes TDY, takes leave, or in- or out-processes.**
  1. Open the **Roster** page and click their name.
  2. Under "In / out-processing & TDY", pick the type, fill in the
     day they left and the day they are due back, and the rest
     (government vehicle, reachable, how to reach them, destination).
  3. Click **Record movement**. Their status changes by itself, and
     the Muster page and the calendar show when they are due back.
  4. If they come back early or late, open their record and record
     a new movement (or mark their status on the Muster page) — the
     entry with the latest departed date is the one that counts.
- **Someone leaves the unit.** On the **Users & roles** page, click
  **Disable** next to their name. They cannot sign in any more, and
  if they were signed in, they are signed out at once. Click
  **Enable** to let them back in. (Disabling is not deleting — their
  name stays on the list. To remove them fully, click **Remove**.)
- **Check the calendar.** Click **Calendar** in the top menu. Click
  a day to see everything on it; click an item to open it. The
  arrows move between months. Overdue taskers show in red.
- **Hand admin to someone else.** Add the new admin first (see §5
  step 3, role Admin), then remove the old one. The app refuses to
  remove the last admin — add another admin first. You cannot disable
  or remove yourself; ask another admin.
- **Locked out of admin completely.** On the computer that runs the
  app, open a command window in the app folder and run
  `python app.py --add-admin <username>` (Windows) or
  `python3 app.py --add-admin <username>` (Linux). That makes that
  person an admin. Then set their password: change the username in
  `set-admin-password.bat` / `set-admin-password.sh` to theirs and
  run it, or sign in as them another way and use the Users & roles
  page. This needs physical access to the app computer — that is the
  point.

## 7. Back up

1. Stop the app (close the black window).
2. Copy the whole `data/` folder somewhere safe (it holds the
   database, the uploaded files, and the app's secret key).
3. Start the app again.
4. To restore: stop the app, replace `data/` with the backup copy,
   start the app again.
5. Do this daily, or as often as the unit backs things up.

## 8. SharePoint (Army 365) — optional, IT only

The app works fully without this. Only do it if the unit wants its
documents and taskers to come from SharePoint instead of the app's
own library. This has **not** been tested against a live government
tenant yet — test it before relying on it.

1. In the unit's Microsoft 365, register an app (for example
   "ChamboGram"). Write down the **tenant ID** and
   **client ID**, and create a **client secret**.
2. Give that app these permissions (Microsoft Graph), and approve
   them for the tenant: `Files.ReadWrite.All` (read/write files)
   and `Sites.ReadWrite.All` (read the site and lists). If the
   tenant allows it, limit the app to the one chosen site instead
   of the whole tenant.
3. Find the IDs: the **site ID** (the site's ID, or
   `hostname:/sites/<SiteName>`), the **drive ID** (the document
   library), and, if the unit has a task list, its **list ID**
   (a list with columns Title, Owner, DueDate, Status).
4. Copy `config/sharepoint.example.json` to
   `config/sharepoint.json` and fill in the IDs. Put the secret
   **only** in the environment variable `UNIT_SP_CLIENT_SECRET` —
   never in the file.
5. Restart the app. On the **Settings** page, SharePoint should say
   "Configured". Click **Run discovery** and check the library list.
   Libraries the app does not recognise stay unmapped for review —
   an admin can map them or ignore them on the Settings page.

If a permission is missing, the SharePoint slots say "unavailable"
and the app's own library keeps working. Check the server window
for the error text.

## 9. Power BI — optional, IT only

Same idea as §8: off unless IT connects it, not tested against a
live tenant yet.

1. Register an app (same app as §8, or a separate one). Write down
   the tenant ID and client ID, and create a client secret.
2. Give it these permissions (Power BI Service) and approve them:
   `Report.Read.All`, and `Workspace.Read.All` if you list reports
   from a workspace. Give the app access only to the workspaces you
   use, not the whole tenant.
3. Find the **workspace ID** and **report ID** for each tile you
   want on the dashboard.
4. Copy `config/powerbi.example.json` to `config/powerbi.json` and
   fill in the IDs and the tile list. Put the secret **only** in
   `UNIT_PBI_CLIENT_SECRET` — never in the file.
5. Restart the app. The dashboard Power BI slot lists your tiles.

## 10. If something goes wrong

| What you see | What to do |
|---|---|
| "Not signed in" on every page | In password mode: you are not signed in — go to the sign-in page. In CAC mode: the proxy is not passing your name — see Appendix A. |
| Sign-in page talks about CAC, but you want passwords | Password sign-in is not on. Do §3 step 1 again and restart the app. |
| "Wrong username or password" | Check the spelling. If it keeps failing, ask an admin to reset your password (§6). The page never says whether the username or the password was wrong — that is on purpose. |
| "Too many wrong passwords" / locked out | Wait 15 minutes, or ask an admin to reset your password (§6). |
| The movement form says "Return date cannot be before the departed date" | Fix the dates: the return date must be on or after the day they left. |
| A TDY trip does not show on the calendar | The form needs a departed date — or the person has already been marked back on the Muster page, which ends the trip. Open the person's record and check the trip is there. |
| Port already in use | Something else is using port 8080. Stop it, or start the app with `python app.py --port 8081` (then open `http://127.0.0.1:8081`). |
| Dev login page says disabled | That is correct. Dev login is for testing only and stays off. |
| SharePoint / Power BI slot says "unavailable" | See §8 / §9. Usually a missing permission, a wrong ID, or an expired secret. Check the black server window for the error. |
| Settings says "Configuration error" for SharePoint / Power BI | The config file has a mistake or a missing field. Fix `config/sharepoint.json` / `config/powerbi.json` and the secret, then restart. |
| Locked out of admin | See §6 ("Locked out of admin completely"). |
| The app will not start at all | Check the black window for the error, and that Python 3.10+ is installed (§1 step 2). |

---

# Appendix A — CAC sign-in setup (IT only)

**CAC login is the intended production sign-in, but it has NOT been
verified against a live CAC setup from the build environment. The
steps below are documented, not proven — test them on the unit
network before relying on them.**

How it works: a sign-in proxy on the same computer checks the
person's CAC card, then tells the app who they are in one line:

```
X-Remote-User: <username or DoD EDIPI>
```

The app looks that name up in its own user list for the role
(admin / editor / viewer). A name the app does not know gets
viewer (read-only). The app only trusts that line when it comes
from the same computer, and it only listens on `127.0.0.1` by
default — never start it with `--host 0.0.0.0` as the normal path.

Example — nginx on the same computer (change the paths and the
DoD certificate bundle to match the unit's setup):

```nginx
server {
    listen 443 ssl;
    server_name chambogram.local;

    ssl_certificate     /etc/pki/tls/certs/chambogram.crt;
    ssl_certificate_key /etc/pki/tls/private/chambogram.key;
    ssl_client_certificate /etc/pki/tls/certs/dod-ca-bundle.pem;
    ssl_verify_client on;              # require a CAC card

    location / {
        proxy_pass http://127.0.0.1:8080;
        proxy_set_header X-Remote-User $ssl_client_s_dn;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto https;
    }
}
```

Notes for IT:

- The proxy must set `X-Remote-User` from the checked certificate
  and never pass on a value the browser sent. The name must match
  `users.username` exactly — add users with the exact value the
  proxy sends (an EDIPI or `firstname.lastname`, whichever the unit
  already uses for other CAC apps).
- Apache can do the same: `SSLVerifyClient require` plus
  `RequestHeader set X-Remote-User %{SSL_CLIENT_S_DN}s`.
- In CAC mode the password sign-in page is off and password sessions
  are ignored, so the password login cannot be used to get around
  CAC. In password mode the proxy line is ignored entirely, so a
  faked line cannot get around the password.
- The app's own secret: set `UNIT_SECRET` to a long random value in
  the service environment. Otherwise the app makes one and stores
  it in `data/secret.key`. Changing it signs everyone out (sessions
  last 12 hours).
- Dev login (`UNIT_DEV_LOGIN=1`) must stay off on the unit network.

# Appendix B — security notes for IT

- The app listens on `127.0.0.1` only, with the sign-in proxy on the
  same computer. The app has no TLS of its own — the proxy handles
  it. Never put the app's port on the open network.
- Sign-in forms are protected against cross-site forgery (a token
  cookie checked on every change). Signing out needs a button press,
  not just a link.
- Uploads are limited to 10 MB and to safe file types (`pdf, png,
  jpg, jpeg, gif, txt, docx, xlsx, pptx, csv`). Files are stored
  under `data/uploads/` and never run as programs. **The app does
  not virus-scan uploads** — rely on the computer's antivirus on
  that folder.
- Secrets (`UNIT_SECRET`, `UNIT_SP_CLIENT_SECRET`,
  `UNIT_PBI_CLIENT_SECRET`) live in environment variables or the
  generated `data/secret.key`, never in the repo. The config files
  `config/sharepoint.json` / `config/powerbi.json` are not in the
  repo — only the `.example.json` files are.
- Every change writes a line in the audit log (who changed what,
  when). The audit log lives in the same database and is covered by
  the backup in §7. Passwords are never written to the audit log.
- Passwords: scrambled with scrypt (standard library), one random
  salt per user, at least 8 characters. Five wrong guesses lock an
  account for 15 minutes.

# Appendix C — what the app can and cannot do

- The roster is typed in by hand or imported from a CSV file. There
  is no live feed from any other system.
- The calendar is a view of dates already in the app (events, TDY /
  leave / out-processing trips, tasker due dates). It stores nothing
  of its own, and there is no sync to Google or Outlook calendars in
  this version — that is a possible later addition, not built now.
- In / out-processing and TDY use the app's existing statuses only
  (Present, Accounted elsewhere, Unaccounted, On leave, TDY). No new
  statuses were invented for the form.
- Anyone with editor rights can mark anyone's status. There are no
  scheduled check-ins or reminders, and no per-section admins.
- New people start as Unaccounted. Status is not imported from CSV.
- Events have milestones and taskings with an owner and a due date.
  It is not a full project-management tool.
- Uploaded files have no expiry rule — admins delete them by hand.
- The app needs the unit network. There is no offline mode.
- Vehicles and equipment are simple lists.
- The home-page readiness number is computed from the roster,
  taskers, and vehicles (see `BUILD-NOTE.md` for the formula).
- The audit log can be read by viewers (a design choice — tell IT
  if the unit wants that changed).
- Unknown CAC names get viewer access by design (IT to confirm
  that is what the unit wants).
