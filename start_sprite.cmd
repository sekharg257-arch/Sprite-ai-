@echo off
title SpriteAssistant - Spider-Protocol Launcher (GPU 0)
cd /d C:\SpriteAssistant

REM Pin Ollama strictly to RTX 3050 GPU 0 with lean RAM/VRAM limits
set CUDA_VISIBLE_DEVICES=0
set OLLAMA_MAX_LOADED_MODELS=1
set OLLAMA_NUM_PARALLEL=1
set OLLAMA_KEEP_ALIVE=2m

echo [Sprite] Stopping any stale Sprite server on port 8000...
powershell -NoProfile -Command "Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue | ForEach-Object { Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue }"

echo [Sprite] Checking local Ollama server...
powershell -NoProfile -Command "try { Invoke-WebRequest -Uri 'http://127.0.0.1:11434/api/tags' -TimeoutSec 2 -UseBasicParsing | Out-Null; exit 0 } catch { exit 1 }"
if errorlevel 1 (
    echo [Sprite] Starting Ollama pinned to GPU 0...
    start "Ollama Server (GPU 0)" /min "C:\Users\sekha\AppData\Local\Programs\Ollama\ollama.exe" serve
    timeout /t 3 /nobreak >nul
) else (
    echo [Sprite] Ollama already running.
)

echo [Sprite] Launching SpriteAssistant Core + Spider-Protocol Orb HUD at http://127.0.0.1:8000 ...
C:\SpriteAssistant\.venv\Scripts\sprite.exe serve --port 8000 --open
