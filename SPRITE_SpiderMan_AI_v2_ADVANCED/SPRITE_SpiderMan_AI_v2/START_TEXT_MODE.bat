@echo off
title SPRITE v2 - Text Mode (no mic needed)
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" ".venv\Scripts\python.exe" sprite_ai.py --cli
if not exist ".venv\Scripts\python.exe" py sprite_ai.py --cli
pause
