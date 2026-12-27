#!/usr/bin/env python3
"""SPRITE v2 — Spider Protocol CLI."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import webbrowser
from dataclasses import asdict
from pathlib import Path

from sprite import __version__
from sprite import memory as memory_mod
from sprite.backend import Backend, UltronNotFound, ultron_argv
from sprite.client import UltronClient, UltronError
from sprite.config import CONFIG_PATH, SpriteConfig, load_config
from sprite.security import redact

RESET = "\033[0m" if sys.stdout.isatty() else ""
BOLD = "\033[1m" if sys.stdout.isatty() else ""


def eprint(*args, **kwargs) -> None:
    print(*args, file=sys.stderr, **kwargs)


def resolve_repo(args, cfg: SpriteConfig) -> Path | None:
    repo = getattr(args, "repo", None)
    if repo:
        return Path(repo).expanduser()
    if cfg.repo:
        return Path(cfg.repo).expanduser()
    return None


def ensure_backend(client: UltronClient, cfg: SpriteConfig, repo) -> bool:
    try:
        client.health()
        return True
    except UltronError:
        pass
    try:
        Backend(cfg, repo).ensure_running(wait=True)
        return True
    except (UltronNotFound, UltronError, OSError) as exc:
        eprint(f"error: cannot start backend: {exc}")
        return False


def cmd_chat(args, cfg: SpriteConfig) -> int:
    repo = resolve_repo(args, cfg)
    client = UltronClient(cfg.base_url, cfg.timeout)
    model = args.model or cfg.model or None
    do_redact = cfg.redact and not args.no_redact

    prompt = " ".join(args.prompt).strip() if args.prompt else ""
    if not prompt and not sys.stdin.isatty():
        prompt = sys.stdin.read().strip()

    if not prompt:
        return repl(client, cfg, repo, model, args.system, do_redact)

    if not ensure_backend(client, cfg, repo):
        return 2

    messages: list[dict[str, str]] = []
    if args.system:
        messages.append({"role": "system", "content": args.system})

    clean, findings = redact(prompt, do_redact)
    if findings:
        eprint(f"[security] redacted: {', '.join(sorted(set(findings)))}")
    messages.append({"role": "user", "content": clean})

    try:
        if args.stream:
            for chunk in client.chat(
                messages, model=model, temperature=args.temperature,
                max_tokens=args.max_tokens, stream=True,
            ):
                sys.stdout.write(chunk)
                sys.stdout.flush()
            sys.stdout.write("\n")
        else:
            out = client.chat(
                messages, model=model, temperature=args.temperature,
                max_tokens=args.max_tokens,
            )
            assert isinstance(out, str)
            out, _ = redact(out, do_redact)
            if args.json:
                print(json.dumps({"content": out}, ensure_ascii=False))
            else:
                print(out)
    except UltronError as exc:
        eprint(f"error: {exc}")
        return 1
    return 0


def repl(client: UltronClient, cfg: SpriteConfig, repo, model: str | None,
         system: str | None, do_redact: bool) -> int:
    if not ensure_backend(client, cfg, repo):
        return 2

    history: list[dict[str, str]] = []
    if system:
        history.append({"role": "system", "content": system})

    print(f"{BOLD}Sprite v{__version__}{RESET} — model: {model or '(auto)'} — type /help")
    while True:
        try:
            line = input(f"{BOLD}sprite>{RESET} ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not line:
            continue
        if line in ("/exit", "/quit"):
            break
        if line == "/help":
            print("/exit  /clear  /model [name]  /history")
            continue
        if line == "/clear":
            history = [m for m in history if m["role"] == "system"]
            print("(history cleared)")
            continue
        if line.startswith("/model"):
            parts = line.split(maxsplit=1)
            model = parts[1].strip() if len(parts) > 1 else None
            print("model:", model or "(auto)")
            continue
        if line == "/history":
            for m in history:
                print(f"{m['role']}: {m['content'][:200]}")
            continue

        clean, findings = redact(line, do_redact)
        if findings:
            eprint(f"[security] redacted: {', '.join(sorted(set(findings)))}")
        history.append({"role": "user", "content": clean})

        try:
            out = client.chat(history, model=model)
            assert isinstance(out, str)
            out, _ = redact(out, do_redact)
            history.append({"role": "assistant", "content": out})
            print(out)
        except UltronError as exc:
            eprint(f"error: {exc}")
    return 0


def cmd_backend(args, cfg: SpriteConfig) -> int:
    backend = Backend(cfg, resolve_repo(args, cfg))
    action = args.action

    if action == "start":
        try:
            backend.ensure_running(wait=not args.detach, timeout=args.timeout)
        except UltronNotFound as exc:
            eprint(str(exc))
            return 2
        except (UltronError, OSError) as exc:
            eprint(f"error: {exc}")
            return 1
        if args.detach:
            print(f"Backend launched. Log: {backend.log_path}")
        else:
            print(f"Backend healthy at {cfg.base_url}")
        return 0

    if action == "stop":
        print("Stopped." if backend.stop() else "No backend PID found.")
        return 0

    if action == "status":
        print(f"running: {backend.is_running()}")
        print(f"healthy: {backend.is_healthy()}")
        print(f"base_url: {cfg.base_url}")
        return 0 if backend.is_healthy() else 1

    if action == "wait":
        try:
            backend.wait_until_healthy(args.timeout)
        except UltronError as exc:
            eprint(f"error: {exc}")
            return 1
        print(f"Backend healthy at {cfg.base_url}")
        return 0

    if action == "logs":
        print(backend.tail_log(args.lines))
        return 0
    return 1


def cmd_serve(args, cfg: SpriteConfig) -> int:
    backend = Backend(cfg, resolve_repo(args, cfg))
    try:
        return backend.run_foreground()
    except UltronNotFound as exc:
        eprint(str(exc))
        return 2


def cmd_voice(args, cfg: SpriteConfig) -> int:
    backend = Backend(cfg, resolve_repo(args, cfg))
    try:
        backend.ensure_running(wait=True)
        backend.start_desktop()
    except (UltronNotFound, UltronError, OSError) as exc:
        eprint(f"error: {exc}")
        return 1
    print("Voice layer launched (orb + HUD).")
    return 0


def cmd_hud(args, cfg: SpriteConfig) -> int:
    url = getattr(args, "url", None) or "http://localhost:5173/ultron"
    print(f"Opening {url}")
    webbrowser.open(url)
    return 0


def cmd_gui(args, cfg: SpriteConfig) -> int:
    try:
        import tkinter as tk
        from sprite.gui import SpriteGUI
    except Exception as exc:
        eprint(f"Tkinter unavailable ({exc}); opening browser HUD instead.")
        return cmd_hud(args, cfg)

    try:
        root = tk.Tk()
    except Exception as exc:
        eprint(f"No display available ({exc}); opening browser HUD instead.")
        return cmd_hud(args, cfg)

    SpriteGUI(root, cfg, resolve_repo(args, cfg))
    root.mainloop()
    return 0


def cmd_desktop(args, cfg: SpriteConfig) -> int:
    from sprite.desktop.executor import execute
    from sprite.desktop.planner import plan_from_text
    from sprite.desktop.safety import needs_confirmation

    text = args.task or " ".join(args.prompt)
    if not text:
        eprint('usage: sprite desktop "open Notepad and type hello"')
        return 2

    client = UltronClient(cfg.base_url, cfg.timeout)
    if not ensure_backend(client, cfg, resolve_repo(args, cfg)):
        return 2

    actions = plan_from_text(text, client)
    if not actions:
        print("No desktop actions planned.")
        return 1

    for action in actions:
        print(f"→ {action.kind} {action.params}")
        if needs_confirmation(action) and not args.yes:
            try:
                answer = input("  execute? [y/N] ")
            except EOFError:
                answer = "n"
            if answer.lower() != "y":
                print("  skipped")
                continue
        result = execute(action)
        print(f"  {'OK' if result.ok else 'FAIL'}: {result.detail}")
        if not result.ok and args.stop_on_error:
            return 1
    return 0


def cmd_memory(args, cfg: SpriteConfig) -> int:
    repo = resolve_repo(args, cfg)
    action = args.memory_action
    try:
        if action == "index":
            cp = memory_mod.index_path(cfg, repo, args.path,
                                       args.chunk_size, args.chunk_overlap)
        elif action == "search":
            cp = memory_mod.search(cfg, repo, args.query, args.k)
        else:
            memory_mod.status()
            return 0
    except UltronNotFound as exc:
        eprint(str(exc))
        return 2
    except subprocess.TimeoutExpired:
        eprint("error: memory command timed out")
        return 1

    if cp.stdout:
        print(cp.stdout.rstrip())
    if cp.stderr:
        eprint(cp.stderr.rstrip())
    return cp.returncode


def cmd_doctor(args, cfg: SpriteConfig) -> int:
    print(f"Sprite {__version__}")
    state = "exists" if CONFIG_PATH.exists() else "defaults"
    print(f"config: {CONFIG_PATH} ({state})")
    print(f"base_url: {cfg.base_url}")

    repo = resolve_repo(args, cfg)
    backend = Backend(cfg, repo)
    try:
        print("ultron argv:", " ".join(ultron_argv(cfg, repo)))
    except UltronNotFound as exc:
        print(f"ultron: {exc}")

    try:
        health = UltronClient(cfg.base_url, 5.0).health()
        print("health:", health)
    except UltronError as exc:
        print(f"health: down — {exc}")

    print("backend pid:", backend.pid if backend.is_running() else "(none)")
    print("log:", backend.log_path)

    if args.ultron:
        try:
            return subprocess.call([*ultron_argv(cfg, repo), "doctor"])
        except UltronNotFound as exc:
            eprint(str(exc))
            return 2
    return 0


def cmd_config(args, cfg: SpriteConfig) -> int:
    if args.config_action == "path":
        print(CONFIG_PATH)
        return 0
    print(json.dumps(asdict(cfg), indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sprite",
        description="SPRITE v2 — Spider Protocol. Local-first voice OS agent.",
    )
    parser.add_argument("--version", action="version",
                        version=f"sprite {__version__}")
    parser.add_argument("--config", help="path to sprite.toml")
    parser.add_argument("--repo", help="path to the OpenUltron checkout")

    sub = parser.add_subparsers(dest="command")

    chat = sub.add_parser("chat", aliases=["ask"])
    chat.add_argument("prompt", nargs="*")
    chat.add_argument("--model")
    chat.add_argument("--system")
    chat.add_argument("--temperature", type=float, default=0.7)
    chat.add_argument("--max-tokens", type=int, default=1024)
    chat.add_argument("--stream", action="store_true")
    chat.add_argument("--no-redact", action="store_true")
    chat.add_argument("--json", action="store_true")

    sub.add_parser("serve", help="run `ultron serve` in the foreground")

    backend = sub.add_parser("backend")
    backend.add_argument("action", choices=["start", "stop", "status", "wait", "logs"])
    backend.add_argument("--detach", action="store_true")
    backend.add_argument("--timeout", type=float, default=45.0)
    backend.add_argument("--lines", type=int, default=40)

    sub.add_parser("voice", help="launch the OpenUltron orb + HUD")
    sub.add_parser("gui", help="launch the Tkinter Sprite GUI")
    hud = sub.add_parser("hud")
    hud.add_argument("--url")

    desk = sub.add_parser("desktop", help="plan and execute desktop actions")
    desk.add_argument("prompt", nargs="*")
    desk.add_argument("--task")
    desk.add_argument("--yes", action="store_true")
    desk.add_argument("--stop-on-error", action="store_true")

    mem = sub.add_parser("memory")
    mem_sub = mem.add_subparsers(dest="memory_action", required=True)
    mi = mem_sub.add_parser("index")
    mi.add_argument("path")
    mi.add_argument("--chunk-size", type=int)
    mi.add_argument("--chunk-overlap", type=int)
    ms = mem_sub.add_parser("search")
    ms.add_argument("query")
    ms.add_argument("-k", type=int)
    mem_sub.add_parser("status")

    doctor = sub.add_parser("doctor")
    doctor.add_argument("--ultron", action="store_true")

    config = sub.add_parser("config")
    config.add_argument("config_action", choices=["show", "path"])

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    cfg = load_config(Path(args.config).expanduser() if args.config else None)

    if args.command in (None, "gui"):
        return cmd_gui(args, cfg)

    handlers = {
        "chat": cmd_chat, "ask": cmd_chat,
        "serve": cmd_serve, "backend": cmd_backend,
        "voice": cmd_voice, "gui": cmd_gui, "hud": cmd_hud,
        "desktop": cmd_desktop,
        "memory": cmd_memory, "doctor": cmd_doctor, "config": cmd_config,
    }
    handler = handlers.get(args.command)
    if handler is None:
        parser.print_help()
        return 2

    try:
        return handler(args, cfg)
    except UltronError as exc:
        eprint(f"error: {exc}")
        return 1
    except KeyboardInterrupt:
        print()
        return 130


if __name__ == "__main__":
    sys.exit(main())
