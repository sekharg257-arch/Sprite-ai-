# SPRITE v2 — Spider Protocol

Local-first Windows Voice OS Agent. Thin, zero-dependency front-end over
OpenUltron / OpenJarvis with a Skydive-style desktop control layer.

## Install

```powershell
git clone https://github.com/codeWithNitish01/OpenUltron.git C:\dev\OpenUltron
cd C:\dev\OpenUltron
uv sync --all-extras
ollama pull qwen3.5:2b
uv run ultron init --engine ollama --no-download --no-analytics --force

cd C:\dev\sprite-v2
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[desktop,dev]"
$env:SPRITE_ULTRON_REPO = "C:\dev\OpenUltron"
```

## Run

```powershell
python sprite_app.py doctor
python sprite_app.py chat "hello"
python sprite_app.py desktop "open Notepad and type hello" --yes
python sprite_app.py gui
.\SpriteOS.cmd
```
