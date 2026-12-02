#!/bin/sh
# ChamboGram (18 ASOG Unit Hub) — launcher (NIPR host).
# Dev login stays OFF unless UNIT_DEV_LOGIN=1 is set in the environment.
# The app binds 127.0.0.1 and the CAC reverse proxy runs on the same host
# (see DEPLOY-NIPR.md). Do NOT change --host to 0.0.0.0 here.
# Sign-in: CAC is the default. For username + password sign-in instead
# (no CAC, no proxy), remove the leading '#' from the next line, then
# set the first admin's password once with:
#   python3 app.py --set-password jeremy.davis
# export UNIT_AUTH_MODE=password
cd "$(dirname "$0")"
exec python3 app.py --port 8080 --host 127.0.0.1
