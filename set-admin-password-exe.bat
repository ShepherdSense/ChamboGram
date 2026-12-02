@echo off
REM ChamboGram — set the first admin's password for the built program (one-time setup).
REM Double-click this file, type a password twice when asked, press Enter.
REM This sets the password for jeremy.davis, the admin the app starts with.
REM If your first admin is someone else, change the username on the line below.
cd /d "%~dp0"
chambogram.exe --set-password jeremy.davis
pause
