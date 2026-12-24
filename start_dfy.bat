@echo off
chcp 65001 >nul
title DFY OS v6.2.0 — Local-First Personal AI OS
cd /d "%~dp0"

where python >nul 2>&1
if %errorlevel%==0 (
    python start.py %*
    goto :done
)

where py >nul 2>&1
if %errorlevel%==0 (
    py -3 start.py %*
    goto :done
)

echo [DFY OS] Python 3.11+ was not found on PATH.
echo Please install Python 3.11+ from https://www.python.org/downloads/ and check "Add python.exe to PATH".
pause
exit /b 1

:done
if not %errorlevel%==0 pause
