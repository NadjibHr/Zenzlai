@echo off
setlocal EnableExtensions DisableDelayedExpansion
title Zenzlai
cd /d "%~dp0"

if not exist "%~dp0.venv\Scripts\python.exe" goto :no_venv

set "PYTHONUTF8=1"
echo.
echo  Zenzlai is starting. Your browser will open in a moment.
echo  Keep this window open while you use Zenzlai.
echo  To stop Zenzlai, close this window.
echo.
"%~dp0.venv\Scripts\python.exe" "%~dp0app\server.py"
if errorlevel 1 goto :crashed
exit /b 0

:no_venv
echo.
echo  Zenzlai is not installed yet.
echo  Double-click Install.cmd first.
echo.
pause
exit /b 1

:crashed
echo.
echo  Zenzlai stopped because of a problem (see the messages above).
echo  You can try again by double-clicking Start.cmd.
echo.
pause
exit /b 1
