#!/bin/sh
# ChamboGram (18 ASOG Unit Hub) — set the first admin's password (one-time setup).
# Run: sh set-admin-password.sh, type a password twice when asked.
# This sets the password for jeremy.davis, the admin the app starts with.
# If your first admin is someone else, change the username below.
cd "$(dirname "$0")"
exec python3 app.py --set-password jeremy.davis
