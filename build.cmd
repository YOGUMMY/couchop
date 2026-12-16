@echo off
rem Rebuild dist\couchhop.exe and dist\couchhop-cli.exe
cd /d "%~dp0"
python -m PyInstaller --noconfirm --clean couchhop.spec
