@echo off
title SPRITE v2 - Spider-AI
color 0C
cd /d "%~dp0"
echo    SPIDER -- SPRITE v2 is waking up...
if exist ".venv\Scripts\python.exe" ".venv\Scripts\python.exe" sprite_ai.py
if not exist ".venv\Scripts\python.exe" py sprite_ai.py
if errorlevel 1 (
  echo  SPRITE hit an error. If libraries are missing, run INSTALL.bat first.
  pause
)
