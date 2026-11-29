@echo off
setlocal EnableExtensions DisableDelayedExpansion
title Zenzlai - Uninstall
cd /d "%~dp0"

if not exist "%~dp0app\uninstall.py" goto :not_extracted

echo.
echo  Zenzlai - uninstall
echo  ====================
echo  This removes Zenzlai from this computer. Here is what will happen:
echo    1. You see the full list of what will be deleted, and how much space it frees.
echo    2. Nothing is deleted until you type YES. Anything else cancels.
echo    3. Only what Zenzlai itself installed is removed. Your own files are never touched.
echo    4. At the end, you put this folder in the Recycle Bin yourself.
echo  If Zenzlai is open, close its window first.
echo.

rem Use the program's own Python if it still works, else any Python 3.8 or newer.
set "PYEXE=%~dp0.venv\Scripts\python.exe"
set "PYARG="
if not exist "%PYEXE%" goto :other_python
"%PYEXE%" -c "import sys" >nul 2>nul
if not errorlevel 1 goto :have_python

:other_python
set "PYEXE="
py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)" >nul 2>nul
if not errorlevel 1 set "PYEXE=py" & set "PYARG=-3"
if defined PYEXE goto :have_python
python3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)" >nul 2>nul
if not errorlevel 1 set "PYEXE=python3"
if defined PYEXE goto :have_python
python -c "import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)" >nul 2>nul
if not errorlevel 1 set "PYEXE=python"
if defined PYEXE goto :have_python
goto :by_hand

:have_python
set "PYTHONUTF8=1"
"%PYEXE%" %PYARG% -B "%~dp0app\uninstall.py" --leftovers "%~dp0state\leftovers.txt" %*
set "RC=%errorlevel%"
if "%RC%"=="2" goto :cancelled
if not "%RC%"=="0" goto :not_done

echo.
echo  Removing the program's own Python files...
rem Folders that Python could not remove while it was running from them (listed by Python, UTF-8).
chcp 65001 >nul
if exist "%~dp0state\leftovers.txt" for /f "usebackq delims=" %%D in ("%~dp0state\leftovers.txt") do rmdir /s /q "%%D"
if exist "%~dp0.venv" rmdir /s /q "%~dp0.venv"
if exist "%~dp0.venv" goto :venv_left
if exist "%~dp0state" rmdir /s /q "%~dp0state"
if exist "%~dp0state" goto :venv_left

rem Leave this folder, so that the window does not keep it in use.
cd /d "%USERPROFILE%"
echo.
echo  Zenzlai has been removed from this computer.
echo.
echo  LAST STEP, for you: close this window, then put this folder in the Recycle Bin:
echo.
rem Folder names are printed through "for" so that characters such as ampersands are shown, not run.
for %%I in ("%~dp0.") do echo      %%~fI
echo.
echo  (Right-click the folder "Zenzlai" and choose Delete.)
echo.
pause
exit /b 0

:cancelled
cd /d "%USERPROFILE%"
echo.
echo  Nothing was deleted.
echo.
pause
exit /b 1

:not_done
cd /d "%USERPROFILE%"
echo.
echo  Zenzlai was not removed completely (see the messages above).
echo  Nothing else was deleted. You can double-click Uninstall.cmd again.
echo.
pause
exit /b 1

:venv_left
cd /d "%USERPROFILE%"
echo.
echo  A few program files could not be deleted. Close other windows that use Zenzlai,
echo  then double-click Uninstall.cmd again.
echo.
pause
exit /b 1

:by_hand
set "DATADIR="
set "LA_CFG=%~dp0state\config.json"
if exist "%LA_CFG%" for /f "usebackq delims=" %%D in (`powershell -NoProfile -Command "try { (Get-Content -Raw -LiteralPath $env:LA_CFG | ConvertFrom-Json).data_root } catch { }"`) do set "DATADIR=%%D"
if not defined DATADIR set "DATADIR=%USERPROFILE%\Zenzlai-data"
cd /d "%USERPROFILE%"
echo.
echo  A working Python was not found on this computer, so the automatic clean-up cannot run.
echo  Please delete these folders by hand (right-click, Delete):
echo.
for %%I in ("%~dp0.") do echo    1. %%~fI
for %%I in ("%DATADIR%") do echo    2. %%~fI
echo       (the models and settings; if other files of yours are in it, keep those)
echo    3. The "Zenzlai" icon on your Desktop
echo.
echo  Close Zenzlai before you delete them.
if exist "%~dp0state\uv-installed-here" for %%I in ("%USERPROFILE%\.local\bin") do echo  Optional: Zenzlai also installed a helper called uv. If you do not use it for anything else, delete uv.exe and uvx.exe in %%~fI
echo.
pause
exit /b 1

:not_extracted
echo.
echo  This folder is not complete.
echo  Open the Zenzlai folder itself and double-click Uninstall.cmd there.
echo.
pause
exit /b 1
