@echo off
title SPRITE Installer - Spider Protocol
color 0C
echo.
echo    ================================================
echo      SPIDER PROTOCOL INSTALLING SPRITE...
echo    ================================================
echo.
echo 1) Checking Python...
py --version
if errorlevel 1 (
  echo.
  echo  [X] Python not found!
  echo  Install Python 3.11+ from https://www.python.org/downloads/
  echo  IMPORTANT: tick "Add python.exe to PATH" during install, then run this again.
  echo.
  pause
  exit /b 1
)
echo.
echo 2) Installing voice + system libraries (1-2 minutes)...
py -m pip install --upgrade pip
py -m pip install -r requirements.txt
echo.
echo 3) Done! Double-click START_SPRITE.bat to meet SPRITE.
echo    Optional LOCAL brain: install Ollama from https://ollama.com
echo    then run:  ollama pull llama3.2
echo.
pause
