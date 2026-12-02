@echo off
REM ChamboGram (18 ASOG Unit Hub) — Windows launcher (NIPR host).
REM Dev login stays OFF unless UNIT_DEV_LOGIN=1 is set in the environment.
REM The app binds 127.0.0.1 and the CAC reverse proxy runs on the same host
REM (see DEPLOY-NIPR.md). Do NOT add --host 0.0.0.0 here.
REM Sign-in: CAC is the default. For username + password sign-in instead
REM (no CAC, no proxy), remove the leading "REM " from the next line, then
REM set the first admin's password once with:
REM   python app.py --set-password jeremy.davis
REM set UNIT_AUTH_MODE=password
cd /d "%~dp0"
python app.py --port 8080 --host 127.0.0.1
pause
