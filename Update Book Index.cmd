@echo off
title Update book index
echo Indexing new or changed books in the manuals folder and the Kiwix libraries...
echo.
cd /d "%~dp0search"
set "PY=%~dp0runtime\python\python.exe"
if not exist "%PY%" set "PY=%~dp0search\.venv\Scripts\python.exe"
"%PY%" index_books.py
echo.
pause
