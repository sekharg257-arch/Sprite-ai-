@echo off
title SPRITE - Spider-AI
color 0C
cd /d "%~dp0"
echo.
echo    SPIDER -- SPRITE is waking up...
echo.
py sprite_ai.py
if errorlevel 1 (
  echo.
  echo  SPRITE hit an error. If libraries are missing, run INSTALL.bat first.
  echo.
  pause
)
