@echo off
rem Rebuild python\dist\couchhop.exe and python\dist\couchhop-cli.exe
cd /d "%~dp0"
python -m PyInstaller --noconfirm --clean couchhop.spec
