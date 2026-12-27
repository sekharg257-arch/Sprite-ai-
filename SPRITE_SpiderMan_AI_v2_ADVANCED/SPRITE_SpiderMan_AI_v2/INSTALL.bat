@echo off
title SPRITE v2 Installer - Spider Protocol
color 0C
cd /d "%~dp0"
echo.
echo    ================================================
echo      SPIDER PROTOCOL INSTALLING SPRITE v2...
echo    ================================================
echo.
py --version
if errorlevel 1 (
  echo  [X] Python not found. Install from https://www.python.org/downloads/
  echo      Tick "Add python.exe to PATH", then run this again.
  pause & exit /b 1
)
if not exist ".venv\Scripts\python.exe" (
  echo  Creating isolated environment (.venv)...
  py -m venv .venv
)
echo  Installing libraries (1-3 minutes)...
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt
echo.
echo  Running health check...
".venv\Scripts\python.exe" sprite_ai.py --doctor
echo.
echo  Done, boss! Double-click START_SPRITE.bat
echo  Optional LOCAL brain: install Ollama from https://ollama.com then: ollama pull llama3.2
echo.
pause
