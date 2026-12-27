from __future__ import annotations

import sys
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[2]
for sub in ("01_core", "02_models", "05_memory_and_context", "11_skills_registry"):
    p = str(ROOT / sub)
    if p not in sys.path:
        sys.path.insert(0, p)

from sprite_core.bootstrap_runtime import bootstrap_runtime  # noqa: E402
from sprite_core.brain_helpers import (  # noqa: E402
    clean_for_voice,
    extract_memory_tags,
    pick_strongest_adapter,
    safe_calculate,
    strip_wake,
)
from sprite_core.config import load_settings  # noqa: E402
from sprite_core.repo_index import RepoKnowledgeIndex  # noqa: E402
from sprite_core.self_heal import SelfHealEngine  # noqa: E402


class _FakeModel:
    def __init__(self, reply: str = "Got it.") -> None:
        self.reply = reply
        self.calls: list[dict[str, Any]] = []

    def has_key(self) -> bool:
        return True

    async def generate(self, messages: list[dict[str, str]], **kwargs: Any) -> str:
        self.calls.append({"messages": messages, "kwargs": kwargs})
        return self.reply


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Hey Sprite, open WhatsApp", "open WhatsApp"),
        ("Uh Spidey please check time", "check time"),
        ("ok jarvis could you calculate 2+2", "calculate 2+2"),
        ("can you play lofi", "play lofi"),
        ("hmm Sprite, what time is it", "what time is it"),
    ],
)
def test_eval_wake_and_filler_stripping(raw: str, expected: str) -> None:
    assert strip_wake(raw) == expected


@pytest.mark.parametrize(
    ("expr", "expected"),
    [
        ("25 * 4", 100.0),
        ("100 / 4 + 5", 30.0),
        ("2 ^ 8", 256.0),
        ("1000 ** 1000", None),
        ("__import__('os').system('calc')", None),
    ],
)
def test_eval_safe_calculator_blocks_code_injection(expr: str, expected: float | None) -> None:
    assert safe_calculate(expr) == expected


def test_eval_voice_cleaner_and_memory_tags() -> None:
    dirty = "Hello **Sekhar**! `done` 🕷️ [SAVE_MEMORY: user.city = Hyderabad]"
    cleaned, tags = extract_memory_tags(dirty)
    assert tags == [("user", "city", "Hyderabad")]
    spoken = clean_for_voice(cleaned)
    assert "**" not in spoken and "`" not in spoken and "🕷" not in spoken


def test_eval_smart_patch_model_routing_prefers_strongest() -> None:
    weak = _FakeModel("weak")
    strong = _FakeModel("strong")
    adapter, name, kwargs = pick_strongest_adapter([(weak, "ollama"), (strong, "gemini")])
    assert name == "gemini" and adapter is strong and kwargs == {}

    adapter2, name2, kwargs2 = pick_strongest_adapter([(weak, "ollama")], local_fallback_model="qwen2.5:7b")
    assert name2 == "ollama" and kwargs2["model"] == "qwen2.5:7b"


def test_eval_repo_fts_index_build_search_and_redaction(tmp_path: Path) -> None:
    vendor = tmp_path / "vendor"
    (vendor / "public-apis").mkdir(parents=True)
    (vendor / "public-apis" / "README.md").write_text(
        "# Public APIs\nOpenWeather weather forecast API free tier key=sk-FakeSecretKey123456789012\n",
        encoding="utf-8",
    )
    (vendor / "hermes-official-plugins").mkdir(parents=True)
    (vendor / "hermes-official-plugins" / "README.md").write_text(
        "# Hermes Plugins\nSpotify playback automation and HomeAssistant smart control.\n",
        encoding="utf-8",
    )
    idx = RepoKnowledgeIndex(vendor, tmp_path / "repo_fts.db")
    built = idx.build()
    assert built["ok"] is True and built["repos_indexed"] == 2 and built["chunks_indexed"] >= 2

    hit = idx.search("OpenWeather forecast")
    assert hit["ok"] is True and hit["source"] == "fts5"
    assert hit["hits"][0]["repo"] == "public-apis"
    assert "sk-FakeSecretKey" not in hit["hits"][0]["snippet"]

    scoped = idx.search("Spotify", repo="hermes-official-plugins")
    assert len(scoped["hits"]) == 1 and scoped["hits"][0]["repo"] == "hermes-official-plugins"

    weird = idx.search('("unclosed" OR :::')
    assert weird["ok"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("prompt", "expected_tool"),
    [
        ("can you hear me?", "presence_check"),
        ("what time is it", "clock"),
        ("calculate 12 * 12", "calculator"),
        ("list skills", "skills_list"),
        ("self heal status", "self_heal_status"),
        ("turn on auto patch self heal", "self_heal_configure"),
        ("turn off auto patch self heal", "self_heal_configure"),
        ("my name is Sekhar", "memory_remember"),
        ("what do you remember", "memory_recall"),
    ],
)
async def test_eval_real_voice_command_routing(tmp_path: Path, prompt: str, expected_tool: str) -> None:
    rt = bootstrap_runtime(load_settings(), db_path=tmp_path / "eval.db")
    rt.router.registries.models.register("ollama", _FakeModel("Okay."))
    try:
        res = await rt.brain.respond(prompt)
        assert res["ok"] is True
        assert res["tool"] == expected_tool
    finally:
        rt.memory.close()


@pytest.mark.asyncio
async def test_eval_whatsapp_multiturn_typo_and_safety(tmp_path: Path) -> None:
    rt = bootstrap_runtime(load_settings(), db_path=tmp_path / "wa.db")
    rt.router.registries.models.register("ollama", _FakeModel("Okay."))
    try:
        res = await rt.brain.respond("Text Topper Manju like hello on whatapp")
        assert res["tool"] == "whatsapp_confirm_send"
        assert res["pending_proposal"] is not None
        cancel = await rt.brain.respond("cancel")
        assert cancel["tool"] == "whatsapp_cancelled"
        with patch("sprite_core.bootstrap_runtime.search_whatsapp_contact", return_value={"ok": True}) as mock_s:
            s_res = await rt.brain.respond("search for Amma in WhatsApp")
            assert s_res["tool"] == "whatsapp_search"
            mock_s.assert_called_once_with("Amma", select_index=1, dry_run=False)
        await rt.router.kill("eval_stop")
        blocked = await rt.brain.respond("what time is it")
        assert blocked["ok"] is False
        rt.router.reset_kill()
    finally:
        rt.memory.close()


@pytest.mark.asyncio
async def test_eval_self_heal_uses_fts5_and_signals_reload(tmp_path: Path) -> None:
    vendor = tmp_path / "vendor"
    (vendor / "superpowers").mkdir(parents=True)
    (vendor / "superpowers" / "README.md").write_text("Fix runtime ValueError with validation guards.\n", encoding="utf-8")
    idx = RepoKnowledgeIndex(vendor, tmp_path / "fts.db")
    idx.build()

    engine = SelfHealEngine(tmp_path, tmp_path / "data", repo_index=idx)
    refs = engine.search_healing_references("ValueError", "validation failed")
    assert "superpowers" in refs["repos_checked"]

    engine.request_supervised_reload("verified patch", "01_core/demo.py")
    req = engine.consume_reload_request()
    assert req is not None and req["path"] == "01_core/demo.py"
    assert engine.consume_reload_request() is None


@pytest.mark.asyncio
async def test_eval_context_overflow_and_compound_vscode_regression(tmp_path: Path) -> None:
    from sprite_models.ollama_adapter import _compact_messages

    # 1. Context compaction trims oversized system prompt + tail cleanly
    huge = [{"role": "system", "content": "X" * 10000}] + [
        {"role": "user" if i % 2 == 0 else "assistant", "content": f"turn {i} " + "y" * 100}
        for i in range(12)
    ]
    compacted = _compact_messages(huge, sys_char_cap=1200, max_tail=4)
    assert len(compacted) == 5
    assert len(compacted[0]["content"]) == 1200
    assert "turn 11" in compacted[-1]["content"]

    # 2. Self-heal does NOT falsely report Ollama restarted on HTTP 400 context overflow
    engine = SelfHealEngine(tmp_path, tmp_path / "data")
    rec = await engine.recover_runtime("Ollama 400 for model 'qwen3.5:2b': the prompt is longer than the context length")
    assert rec["recovered"] is False
    assert "prompt_compaction_recommended" in rec["actions"]

    # 3. Compound typo command "cna you open vs code build app for fruitshop" opens VS Code
    rt = bootstrap_runtime(load_settings(), db_path=tmp_path / "vs.db")
    rt.router.registries.models.register("ollama", _FakeModel("Okay."))
    try:
        with (
            patch("sprite_core.bootstrap_runtime.open_app", return_value={"ok": True, "launched": "vscode"}) as mock_open,
            patch(
                "sprite_core.project_scaffolder.scaffold_and_open_app",
                return_value={
                    "ok": True,
                    "project_dir": str(tmp_path / "fruitshop"),
                    "template": "html_shop",
                    "files": ["index.html"],
                    "opened_vscode": False,
                    "error": "",
                },
            ) as mock_scaffold,
        ):
            res = await rt.brain.respond("cna you open vs code build app for fruitshop")
            assert res["tool"] == "open_app"
            assert "vscode" in res["reply"].lower()
            mock_open.assert_called_once()
            mock_scaffold.assert_called_once()
    finally:
        rt.memory.close()
