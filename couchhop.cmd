@echo off
setlocal
set "ROOT=%~dp0"
set "PYTHONPATH=%ROOT%src;%PYTHONPATH%"

where py >nul 2>nul
if not errorlevel 1 (
  py -3 -m couchhop %*
  exit /b %errorlevel%
)

where python >nul 2>nul
if not errorlevel 1 (
  python -m couchhop %*
  exit /b %errorlevel%
)

echo CouchHop needs Python 3.11 or newer on PATH.
echo Install Python from https://www.python.org/downloads/ and run this file again.
pause
exit /b 1
