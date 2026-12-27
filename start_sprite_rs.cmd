@echo off
setlocal
set "ROOT=%~dp0"
set "BIN=%ROOT%sprite_rs\target\release\sprite-rs.exe"
if not exist "%BIN%" (
  echo [sprite-rs] Binary not found: %BIN%
  echo Build it with: cd /d "%ROOT%sprite_rs" ^&^& cargo build --release
  exit /b 1
)
start "S.P.R.I.T.E. Rust Core" "%BIN%" serve --port 8000
timeout /t 2 /nobreak >nul
start "" msedge.exe --app=http://127.0.0.1:8000
