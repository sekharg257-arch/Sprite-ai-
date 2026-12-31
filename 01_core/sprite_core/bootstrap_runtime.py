from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sprite_core.backup import create_backup
from sprite_core.bots import BotRegistry
from sprite_core.brain import SpriteBrain
from sprite_core.brain_v2_paths import extract_decision_query
from sprite_core.config import SpriteSettings, load_settings
from sprite_core.engines import RepoEngineRegistry
from sprite_core.gesture_engine import OpenCVGestureEngine
from sprite_core.job_queue import JobQueue
from sprite_core.mcp_bus import MCPToolSpec
from sprite_core.models import RiskTier
from sprite_core.repo_index import RepoKnowledgeIndex
from sprite_core.repo_updater import RepoUpdater
from sprite_core.router import SpriteRouter
from sprite_core.self_dev import SelfDevAgent
from sprite_core.self_heal import SelfHealEngine
from sprite_core.system_tools import (
    USER_FOLDERS,
    get_system_telemetry,
    list_dir_safe,
    open_app,
    open_folder_path,
    open_url_action,
    run_approved_terminal,
    run_readonly_terminal,
    scan_installed_apps,
    write_approved_file,
    write_note,
)
from sprite_core.twring_bridge import SpriteRing
from sprite_core.vault import ALLOWED_API_KEYS, CLOUDFLARE_DEFAULT_MODEL, DpapiVault
from sprite_core.vision_eyes import see_and_describe
from sprite_core.whatsapp_desktop import (
    search_whatsapp_contact,
    select_whatsapp_result,
    send_whatsapp_desktop,
)
from sprite_core.winai_bridge import WinAiUnifiedEngine
from sprite_memory.store import ThreeTierMemory
from sprite_models.ollama_adapter import OllamaAdapter
from sprite_models.openai_compat_adapter import OpenAICompatAdapter
from sprite_skills.indexer import index_skills
from sprite_skills.loader import ProgressiveSkillLoader

PROJECT_ROOT = Path(__file__).resolve().parents[2]


@dataclass
class SpriteRuntime:
    settings: SpriteSettings
    router: SpriteRouter
    memory: ThreeTierMemory
    skill_loader: ProgressiveSkillLoader
    brain: SpriteBrain
    vault: DpapiVault
    repo_updater: RepoUpdater
    repo_index: RepoKnowledgeIndex
    engines: RepoEngineRegistry
    gestures: OpenCVGestureEngine
    twring: SpriteRing
    self_dev: SelfDevAgent
    self_heal: SelfHealEngine
    job_queue: JobQueue
    bots: BotRegistry
    winai: WinAiUnifiedEngine
    data_dir: Path
    skills_dir: Path
    hud_dist_dir: Path


def _sync_live_repo_fact(memory: ThreeTierMemory, repo_updater: RepoUpdater, skill_loader: ProgressiveSkillLoader) -> None:
    repos = repo_updater.list_ingested()
    total_skills = skill_loader.total_count()
    names = ", ".join(sorted(str(r.get("repo", "")) for r in repos[:25]))
    more = f" (+{len(repos) - 25} more)" if len(repos) > 25 else ""
    memory.remember_fact(
        "owner",
        "architecture",
        "repos_pinned",
        f"{len(repos)} GitHub repos indexed in 13_vendor_reference/ ({total_skills} FTS5 skills): {names}{more}",
        source="live_sync",
    )


def _seed_initial_facts(memory: ThreeTierMemory) -> None:
    if memory.search_facts("", user_id="owner", limit=1):
        return
    seeds = (
        ("hardware", "device", "Dell G15 5530 · RTX 3050 6GB VRAM · 16GB RAM · Windows 11"),
        ("assistant", "identity", "Sprite (wake words: Sprite / Spidey) — Spider-Protocol JARVIS OS"),
        ("architecture", "skydive_guides", "Includes Founder_Labs_Skydive_Guide.pdf (Observe-Plan-Act-Verify, single-action approval) & syam_skydive (Hey Syam voice control, English/Hindi/Hinglish)"),
        ("policy", "safety", "Loopback 127.0.0.1 only, zero shell=True, Tier-2/3 HITL approvals with SHA-256 args binding, unsigned custom skills blocked"),
    )
    for cat, key, val in seeds:
        memory.remember_fact("owner", cat, key, val, source="bootstrap")


def _register_core_tools(
    router: SpriteRouter,
    memory: ThreeTierMemory,
    notes_dir: Path,
    engines: RepoEngineRegistry | None = None,
    self_dev: SelfDevAgent | None = None,
    vault: DpapiVault | None = None,
    vision_dir: Path | None = None,
    gestures: OpenCVGestureEngine | None = None,
    twring: SpriteRing | None = None,
    self_heal: SelfHealEngine | None = None,
) -> None:
    async def _telemetry(args: dict[str, Any]) -> str:
        return json.dumps(get_system_telemetry(probe_network=bool(args.get("probe_network", True))))

    async def _list_apps(args: dict[str, Any]) -> str:
        apps = scan_installed_apps(limit=int(args.get("limit", 40)))
        return f"Detected {len(apps)} apps: " + ", ".join(sorted(apps)[:35])

    async def _open_app(args: dict[str, Any]) -> dict[str, Any]:
        return open_app(str(args.get("app_name", "")), workspace_root=PROJECT_ROOT)

    async def _open_folder(args: dict[str, Any]) -> dict[str, Any]:
        key = str(args.get("folder_name", "")).lower()
        target = USER_FOLDERS.get(key)
        return open_folder_path(target) if target else {"ok": False, "error": f"unknown_folder:{key}"}

    async def _open_url(args: dict[str, Any]) -> dict[str, Any]:
        return open_url_action(str(args.get("url", "")))

    async def _ro_term(args: dict[str, Any]) -> dict[str, Any]:
        return run_readonly_terminal(str(args.get("cmd_key", "")), cwd=PROJECT_ROOT)

    async def _approved_term(args: dict[str, Any]) -> dict[str, Any]:
        return run_approved_terminal(str(args.get("command_line", "")), cwd=PROJECT_ROOT)

    async def _write_note(args: dict[str, Any]) -> dict[str, Any]:
        return write_note(notes_dir, str(args.get("title", "Note")), str(args.get("body", "")))

    async def _write_file(args: dict[str, Any]) -> dict[str, Any]:
        return write_approved_file(str(args.get("path", "")), str(args.get("content", "")))

    async def _list_dir(args: dict[str, Any]) -> dict[str, Any]:
        return list_dir_safe(str(args.get("path", "")))

    async def _mem_remember(args: dict[str, Any]) -> dict[str, Any]:
        return dict(memory.remember_fact("owner", str(args.get("category", "note")), str(args.get("key", "entry")), str(args.get("value", ""))))

    async def _mem_recall(args: dict[str, Any]) -> list[dict[str, Any]]:
        return [dict(item) for item in memory.search_facts(str(args.get("query", "")), user_id="owner", limit=int(args.get("limit", 8)))]

    async def _wa_send(args: dict[str, Any]) -> dict[str, Any]:
        return send_whatsapp_desktop(
            str(args.get("contact", "")),
            str(args.get("message", "")),
            press_enter=bool(args.get("press_enter", True)),
            select_index=int(args.get("select_index", 1)),
            dry_run=bool(args.get("dry_run", False)),
        )

    async def _wa_search(args: dict[str, Any]) -> dict[str, Any]:
        return search_whatsapp_contact(
            str(args.get("contact", "")),
            select_index=int(args.get("select_index", 1)),
            dry_run=bool(args.get("dry_run", False)),
        )

    async def _wa_select(args: dict[str, Any]) -> dict[str, Any]:
        return select_whatsapp_result(
            int(args.get("index", 1)),
            str(args.get("contact", "")),
            dry_run=bool(args.get("dry_run", False)),
        )

    specs = (
        MCPToolSpec("local", "system_telemetry", "Read RTX 3050 VRAM, RAM, Disk, and network status", {}, RiskTier.READ_ONLY, handler=_telemetry),
        MCPToolSpec("local", "list_installed_apps", "Scan Windows Start Menu & built-in apps", {}, RiskTier.READ_ONLY, handler=_list_apps),
        MCPToolSpec("local", "list_dir_safe", "List files inside a directory", {}, RiskTier.READ_ONLY, handler=_list_dir),
        MCPToolSpec("local", "safe_terminal_read", "Run allowlisted read-only terminal command", {}, RiskTier.READ_ONLY, handler=_ro_term),
        MCPToolSpec("local", "memory_recall", "Search persistent 3-tier memory", {}, RiskTier.READ_ONLY, handler=_mem_recall),
        MCPToolSpec("local", "open_app", "Launch an installed Windows app or protocol URI", {}, RiskTier.SCOPED_WRITE, handler=_open_app),
        MCPToolSpec("local", "open_folder", "Open an allowlisted user folder", {}, RiskTier.SCOPED_WRITE, handler=_open_folder),
        MCPToolSpec("local", "open_url_action", "Open validated https/mailto/whatsapp compose link", {}, RiskTier.SCOPED_WRITE, handler=_open_url),
        MCPToolSpec("local", "write_note", "Save a markdown note under data/notes/", {}, RiskTier.SCOPED_WRITE, handler=_write_note),
        MCPToolSpec("local", "memory_remember", "Save a redacted fact into SQLite memory", {}, RiskTier.SCOPED_WRITE, handler=_mem_remember),
        MCPToolSpec("local", "run_approved_terminal", "Run HITL-approved terminal command (argv only)", {}, RiskTier.MUTATION, handler=_approved_term),
        MCPToolSpec("local", "write_approved_file", "Write HITL-approved file path", {}, RiskTier.MUTATION, handler=_write_file),
        MCPToolSpec("local", "whatsapp_search_desktop", "Open WhatsApp Desktop and search/open a contact chat (no message sent)", {}, RiskTier.SCOPED_WRITE, handler=_wa_search),
        MCPToolSpec("local", "whatsapp_select_result", "Select the Nth matching contact from WhatsApp Desktop search results (1-10)", {}, RiskTier.SCOPED_WRITE, handler=_wa_select),
        MCPToolSpec("local", "whatsapp_send_desktop", "Search contact in WhatsApp Desktop, paste full message, and send (HITL Tier-2)", {}, RiskTier.MUTATION, handler=_wa_send),
    )
    router.mcp.register_server("local", {"transport": "in-process", "trust": "local"})
    for spec in specs:
        router.mcp.register_tool(spec)

    if engines is not None:
        async def _eng_status(args: dict[str, Any]) -> dict[str, Any]:
            return engines.summary_counts()

        async def _eng_windows(args: dict[str, Any]) -> dict[str, Any]:
            return engines.list_open_windows(limit=int(args.get("limit", 25)))

        async def _eng_active_win(args: dict[str, Any]) -> dict[str, Any]:
            return engines.active_window_title()

        async def _eng_focus_win(args: dict[str, Any]) -> dict[str, Any]:
            return engines.focus_window(str(args.get("query", "")))

        async def _eng_shot(args: dict[str, Any]) -> dict[str, Any]:
            return engines.capture_screen()

        async def _eng_adb(args: dict[str, Any]) -> dict[str, Any]:
            return engines.adb_devices()

        async def _eng_watch(args: dict[str, Any]) -> dict[str, Any]:
            if args.get("start"):
                engines.start_watcher()
            return {"running": engines.watcher_running(), "events": engines.recent_watch_events(int(args.get("limit", 12)))}

        async def _eng_repo_search(args: dict[str, Any]) -> dict[str, Any]:
            return engines.search_repo_files(str(args.get("repo", "")), str(args.get("query", "")), max_hits=int(args.get("max_hits", 8)))

        async def _eng_repo_read(args: dict[str, Any]) -> dict[str, Any]:
            return engines.read_repo_file(str(args.get("repo", "")), str(args.get("rel_path", "")))

        async def _eng_whisper(args: dict[str, Any]) -> dict[str, Any]:
            return engines.whisper_transcribe_file(str(args.get("audio_path", "")), model_size=str(args.get("model_size", "base.en")))

        engine_specs = (
            MCPToolSpec("local", "engine_status", "Summary counts of live, searchable, setup-needed, and isolated repo engines", {}, RiskTier.READ_ONLY, handler=_eng_status),
            MCPToolSpec("local", "engine_list_windows", "List open Windows titles via Windows-Use/pygetwindow", {}, RiskTier.READ_ONLY, handler=_eng_windows),
            MCPToolSpec("local", "engine_active_window", "Read active focused window title via Windows-Use/pygetwindow", {}, RiskTier.READ_ONLY, handler=_eng_active_win),
            MCPToolSpec("local", "engine_adb_devices", "List connected Android devices via adb.exe (scrcpy bridge)", {}, RiskTier.READ_ONLY, handler=_eng_adb),
            MCPToolSpec("local", "engine_watch_events", "Read live filesystem events from watchdog observer", {}, RiskTier.READ_ONLY, handler=_eng_watch),
            MCPToolSpec("local", "engine_repo_search", "Search real source/doc files inside any vendored repo", {}, RiskTier.READ_ONLY, handler=_eng_repo_search),
            MCPToolSpec("local", "engine_repo_read_file", "Read a safe, redacted file inside any vendored repo", {}, RiskTier.READ_ONLY, handler=_eng_repo_read),
            MCPToolSpec("local", "engine_whisper_transcribe", "Transcribe local audio file offline via faster-whisper (CPU int8)", {}, RiskTier.READ_ONLY, handler=_eng_whisper),
            MCPToolSpec("local", "engine_focus_window", "Bring a matching open window to the foreground", {}, RiskTier.SCOPED_WRITE, handler=_eng_focus_win),
            MCPToolSpec("local", "engine_capture_screen", "Capture a PNG screenshot via mss/Pillow into data/screenshots/", {}, RiskTier.SCOPED_WRITE, handler=_eng_shot),
        )
        for espec in engine_specs:
            router.mcp.register_tool(espec)

    if self_dev is not None:
        async def _sd_search(args: dict[str, Any]) -> dict[str, Any]:
            return self_dev.search_project_code(str(args.get("query", "")))

        async def _sd_history(args: dict[str, Any]) -> list[dict[str, Any]]:
            return self_dev.list_history()

        async def _sd_apply(args: dict[str, Any]) -> dict[str, Any]:
            return self_dev.apply_draft(str(args.get("draft_id", "")), run_verify=bool(args.get("run_verify", True)))

        async def _sd_rollback(args: dict[str, Any]) -> dict[str, Any]:
            did = args.get("draft_id")
            return self_dev.rollback_edit(str(did) if did else None)

        for sd_spec in (
            MCPToolSpec("local", "self_dev_search", "Search editable SpriteAssistant project source code", {}, RiskTier.READ_ONLY, handler=_sd_search),
            MCPToolSpec("local", "self_dev_history", "List Self-Dev edit backups and verification history", {}, RiskTier.READ_ONLY, handler=_sd_history),
            MCPToolSpec("local", "self_dev_apply_draft", "Apply approved Self-Dev patch with backup, lint/type/build check, and auto-rollback", {}, RiskTier.MUTATION, handler=_sd_apply),
            MCPToolSpec("local", "self_dev_rollback", "Rollback an applied Self-Dev edit from its backup snapshot", {}, RiskTier.MUTATION, handler=_sd_rollback),
        ):
            router.mcp.register_tool(sd_spec)

    if vault is not None:
        async def _vision_cam(args: dict[str, Any]) -> dict[str, Any]:
            shared = gestures.get_latest_jpeg() if gestures is not None else None
            return await see_and_describe(
                "camera",
                question=str(args.get("question", "")),
                api_key=vault.get_secret("GEMINI_API_KEY"),
                save_dir=vision_dir,
                memory=memory,
                remember=bool(args.get("remember", False)),
                frame_override_jpeg=shared,
            )

        async def _vision_scr(args: dict[str, Any]) -> dict[str, Any]:
            return await see_and_describe(
                "screen",
                question=str(args.get("question", "")),
                api_key=vault.get_secret("GEMINI_API_KEY"),
                save_dir=vision_dir,
                memory=memory,
                remember=bool(args.get("remember", False)),
            )

        router.mcp.register_tool(MCPToolSpec("local", "vision_look_camera", "Capture webcam frame via OpenCV, identify objects/text via Gemini Vision, and optionally remember it", {}, RiskTier.SCOPED_WRITE, handler=_vision_cam))
        router.mcp.register_tool(MCPToolSpec("local", "vision_look_screen", "Capture screen via mss/OpenCV, describe visible UI/text via Gemini Vision, and optionally remember it", {}, RiskTier.SCOPED_WRITE, handler=_vision_scr))

    if gestures is not None:
        async def _gest_start(args: dict[str, Any]) -> dict[str, Any]:
            return gestures.start(
                camera_index=int(args.get("camera_index", 0)),
                show_window=bool(args.get("show_window", True)),
            )

        async def _gest_stop(args: dict[str, Any]) -> dict[str, Any]:
            return gestures.stop()

        async def _gest_status(args: dict[str, Any]) -> dict[str, Any]:
            return gestures.status()

        router.mcp.register_tool(MCPToolSpec("local", "opencv_gesture_start", "Open live CPU OpenCV camera preview window with spatial hand-gesture control (0 MB VRAM)", {}, RiskTier.SCOPED_WRITE, handler=_gest_start))
        router.mcp.register_tool(MCPToolSpec("local", "opencv_gesture_stop", "Close live OpenCV camera preview window and release webcam", {}, RiskTier.SCOPED_WRITE, handler=_gest_stop))
        router.mcp.register_tool(MCPToolSpec("local", "opencv_gesture_status", "Read live OpenCV hand-gesture engine status and FPS", {}, RiskTier.READ_ONLY, handler=_gest_status))

    if twring is not None:
        async def _tw_status(args: dict[str, Any]) -> dict[str, Any]:
            return twring.status()

        async def _tw_ring(args: dict[str, Any]) -> dict[str, Any]:
            return await twring.ring_owner(str(args.get("reason", "")), wait=bool(args.get("wait", False)))

        async def _tw_msg(args: dict[str, Any]) -> dict[str, Any]:
            raw_files = args.get("files")
            files = [str(f) for f in raw_files] if isinstance(raw_files, list) else []
            return twring.message_owner(str(args.get("text", "")), files=files)

        async def _tw_replies(args: dict[str, Any]) -> dict[str, Any]:
            return await twring.check_replies(mark_read=bool(args.get("mark_read", True)))

        async def _tw_words(args: dict[str, Any]) -> dict[str, Any]:
            raw = args.get("words")
            words = [str(w) for w in raw] if isinstance(raw, list) else []
            return twring.add_words(words)

        async def _tw_log_req(args: dict[str, Any]) -> dict[str, Any]:
            return twring.log_call_request(str(args.get("text", "")))

        async def _tw_list_req(args: dict[str, Any]) -> dict[str, Any]:
            return twring.list_call_requests(include_done=bool(args.get("include_done", False)))

        router.mcp.register_tool(MCPToolSpec("local", "twring_status", "Check SpriteRing DND, rings/hr limit, custom words, call requests, and remote api.twring.com/mcp status", {}, RiskTier.READ_ONLY, handler=_tw_status))
        router.mcp.register_tool(MCPToolSpec("local", "twring_ring_owner", "Ring owner with <=140-char spoken reason (6/hr cap, respects DND)", {}, RiskTier.SCOPED_WRITE, handler=_tw_ring))
        router.mcp.register_tool(MCPToolSpec("local", "twring_message_owner", "Send persistent owner chat update with optional files (<=5, <=10MB)", {}, RiskTier.SCOPED_WRITE, handler=_tw_msg))
        router.mcp.register_tool(MCPToolSpec("local", "twring_check_replies", "Read unread owner replies from local SpriteRing or remote Twring MCP", {}, RiskTier.READ_ONLY, handler=_tw_replies))
        router.mcp.register_tool(MCPToolSpec("local", "twring_add_words", "Teach Sprite custom speech-recognition words/names (up to 40)", {}, RiskTier.SCOPED_WRITE, handler=_tw_words))
        router.mcp.register_tool(MCPToolSpec("local", "twring_log_request", "Save a spoken task into data/twring_requests.md (secrets redacted)", {}, RiskTier.SCOPED_WRITE, handler=_tw_log_req))
        router.mcp.register_tool(MCPToolSpec("local", "twring_list_requests", "List open call requests from data/twring_requests.md", {}, RiskTier.READ_ONLY, handler=_tw_list_req))

    if self_heal is not None:
        async def _sh_status(args: dict[str, Any]) -> dict[str, Any]:
            return self_heal.status()

        async def _sh_config(args: dict[str, Any]) -> dict[str, Any]:
            return self_heal.configure(
                auto_runtime_heal=args.get("auto_runtime_heal"),
                auto_apply_code_patches=args.get("auto_apply_code_patches"),
                vision_diagnostics=args.get("vision_diagnostics"),
                max_attempts_per_hour=args.get("max_attempts_per_hour"),
            )

        async def _sh_vision(args: dict[str, Any]) -> dict[str, Any]:
            return await self_heal.diagnose_with_vision(str(args.get("question", "")))

        async def _sh_run(args: dict[str, Any]) -> dict[str, Any]:
            err_text = str(args.get("error", "")).strip() or "runtime health check"
            return await self_heal.recover_runtime(err_text, context="mcp")

        router.mcp.register_tool(MCPToolSpec("local", "self_heal_status", "Read Self-Heal circuit breaker, mode flags, and recent healed incidents", {}, RiskTier.READ_ONLY, handler=_sh_status))
        router.mcp.register_tool(MCPToolSpec("local", "self_heal_configure", "Toggle runtime auto-heal, auto-apply verified patches, or vision diagnostics", {}, RiskTier.SCOPED_WRITE, handler=_sh_config))
        router.mcp.register_tool(MCPToolSpec("local", "self_heal_vision_check", "Inspect screen via Vision for error dialogs, red toasts, or stack traces", {}, RiskTier.SCOPED_WRITE, handler=_sh_vision))
        router.mcp.register_tool(MCPToolSpec("local", "self_heal_run", "Run bounded Tier-A runtime recovery (Ollama GPU-0, DB/FTS index, camera lock)", {}, RiskTier.SCOPED_WRITE, handler=_sh_run))


def _register_v2_tools(router: SpriteRouter, memory: ThreeTierMemory, backup_dir: Path) -> None:
    async def _dec_record(args: dict[str, Any]) -> dict[str, Any]:
        return dict(
            memory.record_decision(
                "owner",
                str(args.get("topic", "decision")),
                str(args.get("decision", "")),
                rationale=str(args.get("rationale", "")),
                tags=str(args.get("tags", "")),
            )
        )

    async def _dec_search(args: dict[str, Any]) -> list[dict[str, Any]]:
        raw_q = str(args.get("query", ""))
        topic_q, since_iso, until_iso, label = extract_decision_query(raw_q)
        if not label:
            topic_q, since_iso, until_iso = raw_q, None, None
        return [
            dict(item)
            for item in memory.search_decisions(
                query=topic_q,
                user_id="owner",
                since_iso=since_iso,
                until_iso=until_iso,
                limit=int(args.get("limit", 20)),
            )
        ]

    async def _backup_create(args: dict[str, Any]) -> dict[str, Any]:
        return create_backup(backup_dir)

    router.mcp.register_tool(
        MCPToolSpec("local", "decisions_record", "Record a dated decision in persistent memory", {}, RiskTier.SCOPED_WRITE, handler=_dec_record)
    )
    router.mcp.register_tool(
        MCPToolSpec("local", "decisions_search", "Search past decisions with natural-language time windows", {}, RiskTier.READ_ONLY, handler=_dec_search)
    )
    router.mcp.register_tool(
        MCPToolSpec("local", "backup_create", "Create a local redacted backup excluding vault secrets", {}, RiskTier.SCOPED_WRITE, handler=_backup_create)
    )


def bootstrap_runtime(
    settings: SpriteSettings | None = None,
    *,
    db_path: Path | None = None,
    root: Path = PROJECT_ROOT,
) -> SpriteRuntime:
    """Wire core spine, persistent memory, progressive skills, hybrid models, and safe MCP tools."""
    cfg = settings or load_settings()
    data_dir = root / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    skills_dir = root / "11_skills_registry"
    hud_dist_dir = root / "10_ui_hud" / "dist"

    router = SpriteRouter(cfg)
    memory = ThreeTierMemory(db_path or (data_dir / "sprite_memory.db"), max_l1_tokens=cfg.budgets.max_memory_tokens)
    _seed_initial_facts(memory)

    if skills_dir.is_dir():
        index_skills(skills_dir, memory.conn)
    skill_loader = ProgressiveSkillLoader(
        memory.conn,
        max_index_tokens=cfg.budgets.max_skill_index_tokens,
        max_active_skills=cfg.budgets.max_active_skills,
        max_active_tokens=cfg.budgets.max_active_skill_tokens,
    )

    ollama = OllamaAdapter(model="qwen3.5:2b", num_ctx=2048, keep_alive="2m", timeout_seconds=90.0)
    router.registries.models.register("ollama", ollama)

    vault = DpapiVault(data_dir / "vault")
    for env_key, meta in ALLOWED_API_KEYS.items():
        def _get_key(k: str = env_key) -> str | None:
            return vault.get_secret(k)

        router.registries.models.register(
            meta["provider"],
            OpenAICompatAdapter(
                meta["base_url"],
                meta["default_model"],
                api_key_env=env_key,
                key_provider=_get_key,
            ),
        )

    def _get_cf_token() -> str | None:
        return vault.get_secret("CLOUDFLARE_API_TOKEN") if vault.cloudflare_base_url() else None

    router.registries.models.register(
        "cloudflare",
        OpenAICompatAdapter(
            "",
            CLOUDFLARE_DEFAULT_MODEL,
            api_key_env="CLOUDFLARE_API_TOKEN",
            key_provider=_get_cf_token,
            base_url_provider=vault.cloudflare_base_url,
        ),
    )

    repo_updater = RepoUpdater(
        vendor_root=root / "13_vendor_reference",
        skills_root=skills_dir,
        manifest_path=data_dir / "ingested_repos.json",
    )
    engines_dir = db_path.parent if db_path else data_dir
    job_queue = JobQueue(db_path or (data_dir / "sprite_memory.db"))
    bots = BotRegistry(state_path=engines_dir / "bot_stats.json")
    winai = WinAiUnifiedEngine(engines_dir, root=root, vault=vault)

    async def _cancel_jobs() -> None:
        job_queue.cancel_active("kill_switch")

    async def _winai_kill() -> None:
        if winai.available and not winai.is_killed():
            winai.bump_kill("kill_switch")

    router.add_kill_callback(_cancel_jobs)
    router.add_kill_callback(_winai_kill)
    repo_index = RepoKnowledgeIndex(root / "13_vendor_reference", engines_dir / "repo_fts_index.db")
    engines = RepoEngineRegistry(
        vendor_root=root / "13_vendor_reference",
        state_path=engines_dir / "engine_states.json",
        data_dir=engines_dir,
        repo_index=repo_index,
    )
    self_dev = SelfDevAgent(project_root=root, backup_root=engines_dir / "self_dev_backups")
    gestures = OpenCVGestureEngine()
    twring = SpriteRing(engines_dir, token_provider=lambda: vault.get_secret("TWRING_TOKEN"))
    self_heal = SelfHealEngine(
        project_root=root,
        data_dir=engines_dir,
        self_dev=self_dev,
        engines=engines,
        skill_loader=skill_loader,
        vault=vault,
        gestures=gestures,
        memory=memory,
        skills_dir=skills_dir,
        repo_index=repo_index,
    )
    _sync_live_repo_fact(memory, repo_updater, skill_loader)
    _register_core_tools(router, memory, data_dir / "notes", engines=engines, self_dev=self_dev, vault=vault, vision_dir=engines_dir / "vision", gestures=gestures, twring=twring, self_heal=self_heal)
    _register_v2_tools(router, memory, engines_dir)
    brain = SpriteBrain(
        router,
        memory,
        skill_loader,
        active_model="auto",
        routing_mode="hybrid",
        repo_updater=repo_updater,
        engines=engines,
        self_dev=self_dev,
        self_heal=self_heal,
        job_queue=job_queue,
        bots=bots,
        winai=winai,
        repo_mode="all",
        max_active_skills=8,
        num_ctx=2048,
        settings_path=engines_dir / "brain_settings.json",
    )
    return SpriteRuntime(
        settings=cfg,
        router=router,
        memory=memory,
        skill_loader=skill_loader,
        brain=brain,
        vault=vault,
        repo_updater=repo_updater,
        repo_index=repo_index,
        engines=engines,
        gestures=gestures,
        twring=twring,
        self_dev=self_dev,
        self_heal=self_heal,
        job_queue=job_queue,
        bots=bots,
        winai=winai,
        data_dir=data_dir,
        skills_dir=skills_dir,
        hud_dist_dir=hud_dist_dir,
    )
