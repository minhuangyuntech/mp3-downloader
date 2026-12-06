@echo off
rem ============================================================
rem  MP3 Downloader - Windows launcher
rem  Double-click this file to start the program.
rem  First run: creates a virtual environment (venv) and installs
rem  the packages in requirements.txt. Later runs reinstall only
rem  when requirements.txt has changed.
rem  (Messages are in English: the Traditional Chinese console uses
rem   the Big5 code page, which garbles UTF-8 text in .bat files.)
rem ============================================================
setlocal EnableExtensions
cd /d "%~dp0"
title MP3 Downloader

set "VENV_PY=venv\Scripts\python.exe"
set "MARKER=venv\.requirements.installed"
if exist "%VENV_PY%" goto deps

echo [1/3] Creating virtual environment - venv ...
rem Prefer the "py" launcher from python.org, then "python" on PATH.
where py >nul 2>nul
if errorlevel 1 goto try_python
py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if errorlevel 1 goto try_python
set "BASE_PY=py -3"
goto make_venv

:try_python
where python >nul 2>nul
if errorlevel 1 goto no_python
python -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if errorlevel 1 goto no_python
set "BASE_PY=python"

:make_venv
%BASE_PY% -m venv venv
if errorlevel 1 goto venv_failed

:deps
fc /b requirements.txt "%MARKER%" >nul 2>nul
if not errorlevel 1 goto tools
echo [2/3] Installing packages - the first run may take a few minutes ...
"%VENV_PY%" -m pip install --upgrade pip
"%VENV_PY%" -m pip install -r requirements.txt
if errorlevel 1 goto pip_failed
copy /y requirements.txt "%MARKER%" >nul

:tools
where ffmpeg >nul 2>nul
if not errorlevel 1 goto check_js
echo [WARN] FFmpeg was not found. MP3 conversion, MP4 merging and editing need it.
echo        Install it with:  winget install Gyan.FFmpeg
echo        then close this window and run run.bat again.

:check_js
where deno >nul 2>nul
if not errorlevel 1 goto start
where node >nul 2>nul
if not errorlevel 1 goto start
echo [INFO] YouTube downloads need a JavaScript runtime: winget install DenoLand.Deno

:start
echo [3/3] Starting MP3 Downloader ...
"%VENV_PY%" mp3_downloader_gui.py %*
if errorlevel 1 goto app_failed
goto end

:no_python
echo [ERROR] Python 3.10 or newer was not found.
echo         Install it from https://www.python.org/downloads/
echo         or run:  winget install Python.Python.3.12
echo         Tick "Add python.exe to PATH" during setup, then run run.bat again.
goto fail

:venv_failed
echo [ERROR] Could not create the virtual environment in the venv folder.
goto fail

:pip_failed
echo [ERROR] Package installation failed. Check the network connection and the messages above.
echo         If the venv folder is broken, delete it and run run.bat again.
goto fail

:app_failed
echo.
echo [ERROR] The program exited with an error.
echo         See the messages above, or mp3_downloader_error.log in this folder.
goto fail

:fail
echo.
pause
endlocal
exit /b 1

:end
endlocal
exit /b 0
