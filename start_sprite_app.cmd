@echo off
title SpriteAssistant Desktop
cd /d C:\SpriteAssistant
start "Sprite news" /min .venv\Scripts\python.exe morning.py

REM Pin Ollama strictly to RTX 3050 GPU 0 with minimal RAM/VRAM footprint
set CUDA_VISIBLE_DEVICES=0
set OLLAMA_MAX_LOADED_MODELS=1
set OLLAMA_NUM_PARALLEL=1
set OLLAMA_KEEP_ALIVE=2m

REM Start Ollama silently only if not already listening on 11434
powershell -NoProfile -Command "try { Invoke-WebRequest -Uri 'http://127.0.0.1:11434/api/tags' -TimeoutSec 2 -UseBasicParsing | Out-Null; exit 0 } catch { exit 1 }"
if errorlevel 1 (
    start "" /min "C:\Users\sekha\AppData\Local\Programs\Ollama\ollama.exe" serve
    timeout /t 2 /nobreak >nul
)

REM Start SpriteAssistant Core silently only if not already listening on 8000
powershell -NoProfile -Command "try { Invoke-WebRequest -Uri 'http://127.0.0.1:8000/api/v1/health' -TimeoutSec 1 -UseBasicParsing | Out-Null; exit 0 } catch { exit 1 }"
if errorlevel 1 (
    start "" /min C:\SpriteAssistant\.venv\Scripts\sprite.exe serve --port 8000
    powershell -NoProfile -Command "for ($i=0; $i -lt 25; $i++) { try { Invoke-WebRequest -Uri 'http://127.0.0.1:8000/api/v1/health' -TimeoutSec 1 -UseBasicParsing | Out-Null; break } catch { Start-Sleep -Milliseconds 300 } }"
)

REM Launch frameless standalone Desktop Window (Edge --app mode = zero browser tabs, low RAM)
set WIN_FLAGS=--window-size=1260,780
if /i "%1"=="fullscreen" set WIN_FLAGS=--start-fullscreen
if exist "C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe" (
    start "" "C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe" --app=http://127.0.0.1:8000 %WIN_FLAGS% --disable-extensions
) else if exist "C:\Program Files\Microsoft\Edge\Application\msedge.exe" (
    start "" "C:\Program Files\Microsoft\Edge\Application\msedge.exe" --app=http://127.0.0.1:8000 %WIN_FLAGS% --disable-extensions
) else (
    start "" "http://127.0.0.1:8000"
)

