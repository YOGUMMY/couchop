@echo off
setlocal
cd /d "%~dp0"

if not defined ZIG (
  where zig >nul 2>nul
  if not errorlevel 1 (
    set "ZIG=zig"
  ) else if exist "%TEMP%\opencode\zigpkg2\ziglang\zig.exe" (
    set "ZIG=%TEMP%\opencode\zigpkg2\ziglang\zig.exe"
  ) else if exist "%TEMP%\opencode\zigpkg\ziglang\zig.exe" (
    set "ZIG=%TEMP%\opencode\zigpkg\ziglang\zig.exe"
  )
)
if not defined ZIG (
  echo zig not found - set ZIG to your zig.exe path
  exit /b 1
)

set CXXFLAGS=-std=c++20 -O2 -target x86_64-windows-gnu -Wall -Wextra -Wno-unused-parameter
set SOURCES=src\common.cpp src\json.cpp src\warp.cpp src\proxy.cpp src\sqlite.cpp src\resume.cpp src\probe.cpp src\guard.cpp src\keeper.cpp src\service.cpp src\ui.cpp src\cli.cpp
set LIBS=-lws2_32 -ladvapi32 -lshell32 -luser32 -lgdi32

echo building app.res ...
"%ZIG%" rc /fo app.res app.rc
if errorlevel 1 exit /b 1

echo building couchhop-cli.exe ...
"%ZIG%" c++ %CXXFLAGS% %SOURCES% src\main_cli.cpp app.res -o ..\couchhop-cli.exe %LIBS%
if errorlevel 1 exit /b 1

echo building couchhop.exe ...
"%ZIG%" c++ %CXXFLAGS% -Wl,--subsystem,windows -Wl,--entry,WinMainCRTStartup %SOURCES% src\main_gui.cpp app.res -o ..\couchhop.exe %LIBS%
if errorlevel 1 exit /b 1

if exist app.res del /q app.res
if exist ..\couchhop.pdb del /q ..\couchhop.pdb
if exist ..\couchhop-cli.pdb del /q ..\couchhop-cli.pdb

echo done: couchhop.exe and couchhop-cli.exe in the project root
