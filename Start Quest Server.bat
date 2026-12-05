@echo off
title FF7FS - Quest 3 server (Wi-Fi)
cd /d "%~dp0"
set "PY=python"
if exist "runtime\python\python.exe" set "PY=runtime\python\python.exe"
rem Wi-Fi play: the server listens on the local network (see tools\quest_session.py).
"%PY%" tools\quest_session.py serve --lan %*
if errorlevel 1 pause
