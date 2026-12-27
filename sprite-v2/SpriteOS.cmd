@echo off
setlocal EnableExtensions
cd /d "%~dp0"

set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"

if not defined SPRITE_ULTRON_REPO (
  if exist "OpenUltron\.venv\Scripts\python.exe" (
    set "SPRITE_ULTRON_REPO=%CD%\OpenUltron"
  ) else if exist "..\OpenUltron\.venv\Scripts\python.exe" (
    set "SPRITE_ULTRON_REPO=%CD%\..\OpenUltron"
  )
)

echo [1/3] Starting Sprite backend...
"%PY%" sprite_app.py backend start --detach
if errorlevel 2 goto :fail

echo [2/3] Waiting for backend health...
"%PY%" sprite_app.py backend wait --timeout 60
if errorlevel 1 goto :fail

echo [3/3] Launching SPRITE v2...
"%PY%" sprite_app.py gui
if errorlevel 1 goto :fail
goto :eof

:fail
echo.
echo Backend did not start. Check the log:
echo   %USERPROFILE%\.sprite\logs\ultron-backend.log
echo.
echo Try:  "%PY%" sprite_app.py doctor
pause
