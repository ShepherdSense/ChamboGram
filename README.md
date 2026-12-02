# ChamboGram — accountability + event planning for 18 ASOG (unit-internal)

A web app for one Air Force unit (18 ASOG): it keeps the roster and
who is accounted for, plans big events, and keeps documents, vehicles,
and equipment in one place. It runs on one computer in the unit.
Anyone in the unit opens it in a web browser — nothing to install on
their machine. **Never published publicly.**

## Get the app in 4 steps (no Python, no building)

You need access to this repo first. It is private: a link alone does
not let you in. Jeremy (or another admin) has to add you as a
collaborator on the repo. If GitHub shows "404" or "not found", that
is why — ask Jeremy to add you, then try the link again.

1. **Download.** On this repo's page, click **Releases** (right side),
   open the newest release, and download **`chambogram.zip`**.
   That one file is the whole app, including the built program.
2. **Extract.** Right-click the zip, **Extract All**, and pick a
   folder, for example `C:\ChamboGram\`.
3. **Set the first admin's password (first time only).**
   Double-click **`set-admin-password-exe.bat`**, type a password
   twice when asked, press Enter. This sets the password for
   `jeremy.davis`, the admin the app starts with.
4. **Start it.** Double-click **`start-chambogram.bat`**. Leave the
   black window open while the app runs. Then open a browser and go
   to `http://127.0.0.1:8080`. Sign in as `jeremy.davis` with the
   password from step 3.

That is the whole install. The app keeps its data in a `data` folder
next to the program, so back that folder up.

One honest note: the Windows program is built fresh by GitHub and
has not been run on a Windows machine yet — Jeremy downloads and
tests it himself first, before anyone in the unit relies on it. If
it does not start for you, the Python way (`start.bat`, needs
Python 3.10+) is the fallback; see `DEPLOY-NIPR.md`.

The built program file by itself is also on the Releases page as
`chambogram.exe`, for IT use. Put it in its own folder and
double-click it — it starts in CAC mode unless
`UNIT_AUTH_MODE=password` is set, so the zip + `start-chambogram.bat`
route above is the easy one.

## How people sign in

There are two ways. Pick one before the first login. You cannot mix
them — the app uses exactly the one you pick.

- **Username + password (no CAC needed).** The app shows a "Sign in to
  ChamboGram" page. Each person has a username and a password, set by an
  admin. This is the way the download above uses, and the way to use
  when the unit does not use CAC cards for this app.
- **CAC card.** People sign in with their CAC through the unit's
  sign-in system. This needs IT to set up a reverse proxy first — the
  steps are in the appendix of `DEPLOY-NIPR.md`. CAC sign-in has not
  been tested against a live CAC setup yet.

There is also a **dev login page** for testing only. It is off by
default and must stay off on the unit network. It is clearly marked
"DEV LOGIN — NOT FOR PRODUCTION" when it is on.

Passwords are stored scrambled (hashed) only — never as plain text.
There is no built-in password. The first admin sets their own password
during setup; nobody can sign in until they do.

## What you can do

- **Home page:** the commander's picture at a glance — how many people
  are accounted for, open taskers, coming events, vehicles, equipment.
- **Muster:** see everyone by section and mark them Present,
  Accounted elsewhere, Unaccounted, On leave, or TDY — one click.
  It also shows who is due back and when, and flags anyone past
  their return date.
- **In / out-processing & TDY:** open a person's record and fill in
  the form — what kind of trip (in-processing, out-processing, TDY,
  leave), the day they left, when they are due back, whether they
  took a government vehicle, whether they can be reached and how,
  where they went, and notes. Saving it changes their status by
  itself (TDY → TDY, leave → On leave, out-processing → Accounted
  elsewhere, in-processing → Present).
- **Calendar:** one month view of everything with a date — events,
  TDY / leave / out-processing trips, and tasker due dates. Click a
  day to see what is on it; click an item to open it. Overdue
  taskers show in red. The home page's "Big things coming up" box
  shows the same dates, so a date entered once shows up everywhere.
- **Roster:** add people by hand, or import a list from a
  spreadsheet file (CSV with columns name, rank, section, contact).
- **Events:** plan an event with a date, place, steps to do
  (milestones), and jobs with an owner and a due date (taskings).
- **Documents:** upload and download files (up to 10 MB each).
- **Vehicles / Equipment:** simple lists with status
  (available / in maintenance / deployed).
- **Announcements:** post notes that show on the home page.
- **Audit log:** a list of who changed what, and when.

## Who can do what

- **Viewer:** can look, cannot change anything.
- **Editor:** can change the roster, muster, events, taskings,
  documents, and announcements.
- **Admin:** can do everything, including adding users, changing
  roles, and deleting things.

An admin manages users on the **Users & roles** page: add a user (with
a role and a password), reset someone's password, or disable an
account. A disabled account cannot sign in, and if that person was
already signed in, they are signed out at once. Five wrong passwords
in a row lock an account for 15 minutes; an admin reset unlocks it.

## Handing admin over, and getting locked out

- **Hand over:** an admin adds the new admin first, then removes the
  old one. The app refuses to remove the last admin — add another
  admin first.
- **Locked out of admin:** on the unit computer, run the program
  with `--add-admin <username>` (double-click the program file
  from a command window, or ask IT). That makes that person an
  admin. Then set their password with `set-admin-password-exe.bat`
  (change the username inside first), or on the Users & roles page.
  The Python way is `python app.py --add-admin <username>` — see
  `DEPLOY-NIPR.md`.
- **Forgot a password:** any admin can reset it on the Users & roles
  page ("Reset a password"). Tell the person their new password in
  person — never write it in an email or a shared note.

## SharePoint and Power BI (optional)

Both are off unless IT connects them. Without them the app works
fully on its own built-in document library. To connect either one,
IT follows the short numbered steps in `DEPLOY-NIPR.md` (§8 and §9):
register the app in the unit's Microsoft 365, copy the example
config file (`config/sharepoint.example.json` /
`config/powerbi.example.json`), fill in the IDs, and put the secret
in an environment variable — never in the file. Neither has been
tested against a live government tenant yet.

## Where the detail lives

- `DEPLOY-NIPR.md` — the full setup guide, backup, troubleshooting,
  and the CAC appendix. Read this first if you are setting it up.
- `BUILD-NOTE.md` — what was built, what was tested, and what is
  still unverified. (Technical detail lives here, not in the guides.)
- `app.py`, `auth.py`, `db.py`, `handlers.py` — the app itself.
  Python 3 standard library only; no extra packages to install.
  The `.exe` on the Releases page is this same code, packaged by
  GitHub Actions so no Python install is needed to run it.

## Tests

```sh
python3 -m unittest discover -s tests
```

Unit, dashboard, connector, static, integration, regression,
password-login, movement, calendar, and frozen-path tests (stdlib
only, no live services). The same suite runs on every push in
`.github/workflows/build-release.yml`.
