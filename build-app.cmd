@echo off
setlocal
cd /d "%~dp0"

where py >nul 2>nul
if not errorlevel 1 (
  set "PY=py -3"
) else (
  where python >nul 2>nul
  if errorlevel 1 (
    echo CouchHop needs Python 3.11 or newer on PATH.
    echo Install Python from https://www.python.org/downloads/ and run this file again.
    pause
    exit /b 1
  )
  set "PY=python"
)

%PY% -c "import PyInstaller, webview" >nul 2>nul
if errorlevel 1 (
  echo Installing build dependencies ^(pywebview + pyinstaller^)...
  %PY% -m pip install --disable-pip-version-check "pywebview>=6.2,<7" pyinstaller
  if errorlevel 1 (
    echo Could not install build dependencies.
    pause
    exit /b 1
  )
)

echo Building CouchHop.exe desktop app...
%PY% -m PyInstaller --noconfirm --clean --onefile --windowed --name CouchHop --icon "assets\couchhop.ico" --version-file "version_info.txt" --paths src --add-data "assets\couchhop.ico;assets" --add-data "src\couchhop\web;couchhop\web" --collect-all webview launch.pyw
if errorlevel 1 (
  echo Build failed.
  pause
  exit /b 1
)

copy /y "dist\CouchHop.exe" "CouchHop.exe" >nul
if errorlevel 1 (
  echo Built dist\CouchHop.exe, but could not copy it to the project folder ^(is CouchHop.exe running?^).
  pause
  exit /b 1
)

echo.
echo Built %CD%\CouchHop.exe
echo Double-click CouchHop.exe to open the desktop app.
exit /b 0
