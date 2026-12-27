from __future__ import annotations

import asyncio
import json
import webbrowser
from datetime import UTC, datetime, timedelta

import typer
import uvicorn

from sprite_core.bootstrap_runtime import bootstrap_runtime
from sprite_core.config import load_settings
from sprite_core.models import ApprovalToken
from sprite_core.server import create_app
from sprite_core.system_tools import check_internet, get_system_telemetry, scan_installed_apps
from sprite_models.ollama_adapter import OllamaAdapter

app = typer.Typer(help="SpriteAssistant unified CLI gateway")


@app.command()
def doctor(json_out: bool = typer.Option(False, "--json", help="Emit JSON diagnostics")) -> None:
    """Inspect core configuration, local Ollama availability, skills, and hardware."""
    cfg = load_settings()
    ollama_health = asyncio.run(OllamaAdapter().health())
    telemetry = get_system_telemetry(probe_network=False)
    payload = {
        "ok": True,
        "hardware_tier": cfg.hardware_tier,
        "bind_host": cfg.bind_host,
        "server_port": cfg.server_port,
        "hot_load_unsigned_code": cfg.policy.allow_hot_load_unsigned_code,
        "ollama": ollama_health,
        "online": check_internet(timeout_s=0.8),
        "installed_apps": len(scan_installed_apps(limit=120)),
        "telemetry": telemetry,
    }
    if json_out:
        typer.echo(json.dumps(payload, indent=2))
    else:
        typer.echo(f"SpriteAssistant tier={cfg.hardware_tier} bind={cfg.bind_host}:{cfg.server_port}")
        typer.echo(f"Ollama ok={ollama_health.get('ok')} models={ollama_health.get('models', [])}")


@app.command()
def ask(prompt: str) -> None:
    """Send a single prompt through the unified SpriteBrain (safe tools + Ollama)."""
    try:
        rt = bootstrap_runtime()
        out = asyncio.run(rt.brain.respond(prompt))
        rt.memory.close()
        typer.echo(str(out.get("reply", "")))
    except Exception as exc:
        typer.echo(f"[Sprite] Error: {exc} — make sure Ollama is running ('ollama serve').")


@app.command()
def chat(model: str = typer.Option("qwen3.5:2b", "--model", help="Active Ollama model")) -> None:
    """Start interactive Sprite / Spidey terminal REPL with memory, tools, and HITL prompts."""
    rt = bootstrap_runtime()
    rt.brain.set_model(model)
    typer.echo(f"✦ Sprite // Spider-Protocol Brain (model={rt.brain.active_model}, mode={rt.brain.routing_mode})")
    typer.echo(f"  Skills indexed: {len(rt.skill_loader.tier0_index())} | Commands: /status /skills /memory /apps /model <name> /mode offline|hybrid /kill exit")
    try:
        while True:
            try:
                user_line = input("Sprite › ").strip()
            except (EOFError, KeyboardInterrupt):
                break
            if not user_line:
                continue
            low = user_line.lower()
            if low in {"exit", "quit", "/exit", "/quit"}:
                break
            if low == "/status":
                typer.echo(json.dumps(get_system_telemetry(probe_network=True), indent=2))
                continue
            if low == "/skills":
                for s in rt.skill_loader.tier0_index():
                    typer.echo(f"  - {s['name']} [{s['domain']}]: {s['trigger']}")
                continue
            if low == "/memory":
                for f in rt.memory.search_facts("", user_id="owner", limit=20):
                    typer.echo(f"  - {f['category']}.{f['key']}: {f['value']}")
                continue
            if low == "/apps":
                typer.echo("  " + ", ".join(sorted(scan_installed_apps(limit=80))[:40]))
                continue
            if low.startswith("/model "):
                rt.brain.set_model(user_line.split(" ", 1)[1].strip())
                typer.echo(f"  Active model -> {rt.brain.active_model}")
                continue
            if low.startswith("/mode "):
                try:
                    mode = rt.brain.set_mode(user_line.split(" ", 1)[1].strip())
                    typer.echo(f"  Routing mode -> {mode}")
                except ValueError as exc:
                    typer.echo(f"  {exc}")
                continue
            if low == "/kill":
                asyncio.run(rt.router.kill("cli_kill"))
                typer.echo("  Emergency stop active.")
                continue

            res = asyncio.run(rt.brain.respond(user_line))
            typer.echo(f"Sprite: {res.get('reply', '')}")
            pending = res.get("pending_proposal")
            if pending:
                confirm = input("Approve this action? [y/N]: ").strip().lower()
                if confirm in {"y", "yes"}:
                    pid = str(pending["proposal_id"])
                    prop = next((p for p in rt.router.pending_proposals() if p.proposal_id == pid), None)
                    if prop is not None:
                        tok = ApprovalToken(
                            proposal_id=pid,
                            args_sha256=prop.args_sha256(),
                            approver_channel="cli",
                            expires_at=datetime.now(UTC) + timedelta(seconds=30),
                        )
                        ran = asyncio.run(rt.router.execute_proposal(prop, tok))
                        typer.echo(f"  Result: {ran}")
                else:
                    typer.echo("  Action rejected.")
    finally:
        rt.memory.close()


@app.command()
def serve(
    port: int = typer.Option(8000, "--port", help="Loopback server port"),
    open_browser: bool = typer.Option(False, "--open", help="Open HUD in default browser"),
) -> None:
    """Start unified SpriteAssistant API + Spider-Protocol Orb HUD on 127.0.0.1."""
    url = f"http://127.0.0.1:{port}"
    typer.echo(f"✦ SpriteAssistant live at {url} (loopback only)")
    if open_browser:
        webbrowser.open(url)
    uvicorn.run(create_app(), host="127.0.0.1", port=port)


@app.command()
def kill(reason: str = "cli_emergency_stop") -> None:
    """Emit local emergency stop record."""
    typer.echo(json.dumps({"killed": True, "reason": reason}))


if __name__ == "__main__":
    app()
