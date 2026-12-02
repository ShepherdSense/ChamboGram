@echo off
REM ChamboGram (18 ASOG Unit Hub) — run the built program, no Python needed.
REM Double-click this file. The app starts in username + password mode
REM (no CAC, no proxy) and opens at http://127.0.0.1:8080.
REM Leave the black window open while the app runs.
REM
REM First time only: set the first admin's password BEFORE this step with
REM   set-admin-password-exe.bat
REM (the admin the app starts with is jeremy.davis).
cd /d "%~dp0"
set UNIT_AUTH_MODE=password
chambogram.exe --port 8080 --host 127.0.0.1
pause
