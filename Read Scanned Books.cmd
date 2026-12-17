@echo off
title Reading scanned books (OCR) - leave running, safe to stop and restart
echo Reads the pages of scanned books with the offline OCR model so the AI can search them.
echo This uses the graphics card for several hours. Best run overnight, with The Offline Ark closed.
echo You can close this window at any time; the next run continues where it stopped.
echo.
cd /d "%~dp0search"
set "PY=%~dp0runtime\python\python.exe"
if not exist "%PY%" set "PY=%~dp0search\.venv\Scripts\python.exe"
"%PY%" -c "from answer import ensure_ollama; ensure_ollama()"
"%PY%" ocr.py
"%PY%" embeddings.py
echo.
echo Done. Scanned books are now searchable.
pause
