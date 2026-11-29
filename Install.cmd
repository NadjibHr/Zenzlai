@echo off
setlocal EnableExtensions DisableDelayedExpansion
title Zenzlai - Install
cd /d "%~dp0"

rem The version of the "uv" helper that is installed when this computer does not have uv yet.
rem To move to a newer uv, replace the number below by another release number from
rem https://github.com/astral-sh/uv/releases (the download address further down is built from it).
set "UV_VERSION=0.13.10"

rem Paths are handed to uv through these variables, written with doubled percent signs after
rem "call": call then reads them only once, so a folder name with percent signs, carets,
rem ampersands, brackets, exclamation marks or spaces reaches uv unchanged, whether uv is a
rem program (uv.exe) or a script.
set "LA_VENV=%~dp0.venv"
set "LA_PY=%~dp0.venv\Scripts\python.exe"
set "LA_REQ=%~dp0requirements.txt"

if not exist "%~dp0app\server.py" goto :not_extracted

echo.
echo  Zenzlai - installation
echo  =======================
echo  This window sets up Zenzlai. It needs an internet connection the first time.
echo.

set "UV="
rem The full path of a uv found on the PATH (the first one, as cmd itself would pick it).
for /f "delims=" %%P in ('where uv 2^>nul') do if not defined UV set "UV=%%P"
rem A name with letters the console cannot show comes back garbled: then let cmd find uv by name.
if defined UV if not exist "%UV%" set "UV=uv"
if not defined UV if exist "%USERPROFILE%\.local\bin\uv.exe" set "UV=%USERPROFILE%\.local\bin\uv.exe"
if not defined UV if exist "%USERPROFILE%\.cargo\bin\uv.exe" set "UV=%USERPROFILE%\.cargo\bin\uv.exe"
if defined UV goto :have_uv

echo  [1/3] Installing the "uv" helper (one time only, no admin rights needed)...
powershell -NoProfile -ExecutionPolicy ByPass -c "$env:UV_NO_MODIFY_PATH='1'; irm https://astral.sh/uv/%UV_VERSION%/install.ps1 | iex"
if exist "%USERPROFILE%\.local\bin\uv.exe" set "UV=%USERPROFILE%\.local\bin\uv.exe"
if not defined UV if defined XDG_BIN_HOME if exist "%XDG_BIN_HOME%\uv.exe" set "UV=%XDG_BIN_HOME%\uv.exe"
if not defined UV goto :uv_failed
rem Remember that this installer put uv here, so Uninstall can remove it again.
if not exist "%~dp0state" mkdir "%~dp0state"
type nul > "%~dp0state\uv-installed-here"
goto :uv_ready

:have_uv
echo  [1/3] The "uv" helper is already installed.

:uv_ready
rem An existing Python is used only if it really starts (its base Python may have been removed).
if not exist "%LA_PY%" goto :make_venv
"%LA_PY%" -c "import sys" >nul 2>nul
if not errorlevel 1 goto :venv_ready
echo  [2/3] The prepared Python does not work any more. Preparing it again (this can take a minute)...
goto :make_venv_now

:make_venv
echo  [2/3] Preparing Python 3.12 (this can take a minute)...

:make_venv_now
if exist "%LA_VENV%" rmdir /s /q "%LA_VENV%"
call "%%UV%%" venv --python 3.12 "%%LA_VENV%%"
if errorlevel 1 goto :venv_failed
goto :deps

:venv_ready
echo  [2/3] Python is already prepared.

:deps
echo  [3/3] Installing the components...
call "%%UV%%" pip install --python "%%LA_PY%%" -r "%%LA_REQ%%"
if errorlevel 1 goto :deps_failed

rem A "Zenzlai" icon on the Desktop that starts the app. Not essential: failures are ignored.
set "LA_DIR=%~dp0"
powershell -NoProfile -ExecutionPolicy ByPass -c "try { $d = $env:LA_SHORTCUT_DIR; if (-not $d) { $d = [Environment]::GetFolderPath('Desktop') }; $s = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $d 'Zenzlai.lnk')); $s.TargetPath = (Join-Path $env:LA_DIR 'Start.cmd'); $s.WorkingDirectory = $env:LA_DIR.TrimEnd(''); $s.IconLocation = (Join-Path $env:LA_DIR 'app\web\icon.ico') + ',0'; $s.Description = 'Zenzlai'; $s.Save() } catch { }" >nul 2>nul
if exist "%USERPROFILE%\Desktop\Zenzlai.lnk" echo  A "Zenzlai" icon was added to your Desktop.

echo.
echo  Installation finished. Starting Zenzlai...
echo.
rem The last command, on purpose without "call" (which would read the folder name twice):
rem Start.cmd takes over this window, including its messages if something goes wrong.
"%~dp0Start.cmd"

:not_extracted
echo.
echo  This folder is not complete.
echo  If you opened the zip file directly, first extract it:
echo  right-click the zip file, choose "Extract All...", then open the extracted folder
echo  and double-click Install.cmd again.
goto :fail

:uv_failed
echo.
echo  The "uv" helper could not be installed.
echo  Check that this computer is connected to the internet, then run Install.cmd again.
goto :fail

:venv_failed
echo.
echo  Python 3.12 could not be prepared.
echo  Check the internet connection and the free disk space, then run Install.cmd again.
goto :fail

:deps_failed
echo.
echo  The components could not be installed.
echo  Check the internet connection, then run Install.cmd again.
echo  Running it again is safe: it continues where it stopped.
goto :fail

:fail
echo.
pause
exit /b 1
