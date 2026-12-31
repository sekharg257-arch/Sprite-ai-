from __future__ import annotations

from pathlib import Path

import pytest

from sprite_core.bots import BOT_SPECS_BY_ID, CORE_BOT_SPECS, BotRegistry


def test_exactly_seven_approved_core_bots_and_api_shape() -> None:
    reg = BotRegistry()
    bots = reg.list_bots()
    assert len(CORE_BOT_SPECS) == 7
    assert [b["bot_id"] for b in bots] == [
        "planner",
        "coder",
        "research",
        "comms",
        "memory",
        "guard",
        "creator",
    ]
    expected_keys = {
        "bot_id",
        "name",
        "description",
        "icon",
        "allowed_tools",
        "requires_confirm",
        "memory_scope",
        "last_used_at",
        "runs_count",
    }
    for bot in bots:
        assert set(bot.keys()) == expected_keys
        assert isinstance(bot["allowed_tools"], list)
        assert bot["runs_count"] == 0
        assert bot["last_used_at"] is None


def test_strict_least_privilege_allowlist_isolation() -> None:
    reg = BotRegistry()
    assert reg.can_use_tool("research", "engine_repo_search") is True
    assert reg.can_use_tool("research", "engine_repo_read_file") is True
    assert reg.can_use_tool("research", "whatsapp_send_desktop") is False
    assert reg.can_use_tool("research", "self_dev_apply_draft") is False

    assert reg.can_use_tool("planner", "decisions_search") is True
    assert reg.can_use_tool("planner", "whatsapp_send_desktop") is False

    assert reg.can_use_tool("comms", "whatsapp_send_desktop") is True
    assert reg.can_use_tool("comms", "self_dev_rollback") is False

    assert reg.can_use_tool("guard", "self_heal_run") is True
    assert reg.can_use_tool("guard", "creator_studio_pack") is False

    assert reg.can_use_tool("creator", "creator_studio_pack") is True
    assert reg.can_use_tool("creator", "backup_create") is False

    assert reg.can_use_tool("memory", "decisions_record") is True
    assert reg.can_use_tool("memory", "open_app") is False

    assert reg.can_use_tool("coder", "self_dev_apply_draft") is True
    assert reg.can_use_tool("coder", "whatsapp_search_desktop") is False

    assert reg.can_use_tool("unknown", "memory_recall") is False
    assert reg.can_use_tool("coder", "") is False


def test_requires_confirm_flags_match_spec() -> None:
    assert BOT_SPECS_BY_ID["planner"].requires_confirm is False
    assert BOT_SPECS_BY_ID["coder"].requires_confirm is True
    assert BOT_SPECS_BY_ID["research"].requires_confirm is False
    assert BOT_SPECS_BY_ID["comms"].requires_confirm is True
    assert BOT_SPECS_BY_ID["memory"].requires_confirm is False
    assert BOT_SPECS_BY_ID["guard"].requires_confirm is False
    assert BOT_SPECS_BY_ID["creator"].requires_confirm is True


def test_route_prompt_prefixes_and_keyword_classification() -> None:
    reg = BotRegistry()

    spec, rest = reg.route_prompt("coder bot: refactor router tests")
    assert spec is not None and spec.bot_id == "coder"
    assert rest == "refactor router tests"

    spec, rest = reg.route_prompt("ask research bot to search fastapi auth")
    assert spec is not None and spec.bot_id == "research"
    assert rest == "search fastapi auth"

    spec, rest = reg.route_prompt("guard bot status")
    assert spec is not None and spec.bot_id == "guard"
    assert rest == "status"

    spec, rest = reg.route_prompt("@comms draft whatsapp reply")
    assert spec is not None and spec.bot_id == "comms"
    assert rest == "draft whatsapp reply"

    spec = reg.classify_bot("what did I decide last week about storage?")
    assert spec is not None and spec.bot_id == "memory"

    spec = reg.classify_bot("make a shorts video pack with hashtags")
    assert spec is not None and spec.bot_id == "creator"

    spec = reg.classify_bot("check vram and run self-heal watchdog")
    assert spec is not None and spec.bot_id == "guard"

    assert reg.classify_bot("good morning") is None
    assert reg.route_prompt("   ") == (None, "")


def test_record_run_persists_usage_and_handles_bad_state_file(tmp_path: Path) -> None:
    state_file = tmp_path / "bots_state.json"
    state_file.write_text("{corrupt json", encoding="utf-8")

    reg = BotRegistry(state_path=state_file)
    reg.record_run("guard")
    reg.record_run("guard")
    with pytest.raises(KeyError, match="unknown_bot"):
        reg.record_run("nope")

    reloaded = BotRegistry(state_path=state_file)
    guard = next(b for b in reloaded.list_bots() if b["bot_id"] == "guard")
    assert guard["runs_count"] == 2
    assert isinstance(guard["last_used_at"], str)


def test_build_system_prompt_is_compact_and_lists_exact_tools() -> None:
    reg = BotRegistry()
    for spec in CORE_BOT_SPECS:
        prompt = reg.build_system_prompt(spec.bot_id)
        assert len(prompt) < 600
        assert spec.name in prompt
        assert spec.bot_id in prompt
        for tool in spec.allowed_tools:
            assert tool in prompt
        if spec.bot_id == "research":
            assert "untrusted_repo" in prompt
        if spec.requires_confirm:
            assert "confirmation" in prompt.lower()

    long_ctx = "x" * 5000
    with_ctx = reg.build_system_prompt("planner", base_context=long_ctx)
    assert len(with_ctx) < 1700

    with pytest.raises(KeyError, match="unknown_bot"):
        reg.build_system_prompt("ghost")
