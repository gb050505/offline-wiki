@echo off
title The Offline Ark (keep this window open)
echo Starting The Offline Ark. It opens in your browser.
echo Keep this window open while you use it. Close it to stop.
echo The first question can take a minute while the AI loads.
echo.
cd /d "%~dp0search"
rem A USB copy carries its own Python in runtime\python; the original install uses search\.venv.
set "PY=%~dp0runtime\python\python.exe"
if not exist "%PY%" set "PY=%~dp0search\.venv\Scripts\python.exe"
"%PY%" server.py --open
if errorlevel 1 pause
