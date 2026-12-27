from __future__ import annotations

import json
import secrets
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from sprite_core.bootstrap_runtime import bootstrap_runtime
from sprite_core.config import load_settings
from sprite_core.self_dev import SelfDevAgent
from sprite_core.server import create_app


class _PatchStubModel:
    def __init__(self, target: str, replacement: str, summary: str = "Update greeting") -> None:
        self.payload = json.dumps({"summary": summary, "target": target, "replacement": replacement})

    async def generate(self, messages: list[dict[str, str]], **kwargs: object) -> str:
        return self.payload


@pytest.mark.asyncio
async def test_self_dev_draft_verify_auto_rollback_and_undo(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    mod = proj / "sample.py"
    original = 'def greet() -> str:\n    return "hi"\n'
    mod.write_text(original, encoding="utf-8")

    # Protected security file check
    sec_dir = proj / "01_core" / "sprite_core"
    sec_dir.mkdir(parents=True)
    (sec_dir / "policy.py").write_text("# secret guard\n", encoding="utf-8")

    agent = SelfDevAgent(proj, tmp_path / "backups")
    assert "sample.py" in agent.list_editable_files()
    assert "01_core/sprite_core/policy.py" not in agent.list_editable_files()
    with pytest.raises(ValueError, match="Protected"):
        agent.stage_patch("01_core/sprite_core/policy.py", "a", "b")
    with pytest.raises(ValueError, match="Invalid relative"):
        agent.read_project_file("../escape.py")

    # Unsafe shell=True, empty deletion, and plaintext secrets blocked
    assert agent.stage_patch("sample.py", 'return "hi"', "shell=True # bad")["ok"] is False
    assert agent.stage_patch("sample.py", 'return "hi"', "")["ok"] is False
    fake_tok = "sk-" + secrets.token_hex(12)
    assert agent.stage_patch("sample.py", 'return "hi"', f'return "{fake_tok}"')["ok"] is False

    # Model errors return clean JSON instead of raising unhandled 500
    class _BrokenModel:
        async def generate(self, messages: list[dict[str, str]], **kwargs: object) -> str:
            raise RuntimeError("ollama timeout")

    err_res = await agent.draft_patch_with_model("sample.py", "update greeting", _BrokenModel())
    assert err_res["ok"] is False and "ollama timeout" in err_res["error"]

    # Search works
    assert agent.search_project_code("greet")["hits"][0]["file"] == "sample.py"

    # Model-drafted patch -> apply -> failed verification auto-rolls back!
    stub_bad = _PatchStubModel('return "hi"', 'return "broken"')
    d_bad = await agent.draft_patch_with_model("sample.py", "break greeting", stub_bad)
    assert d_bad["ok"] is True and "--- a/sample.py" in d_bad["draft"]["diff"]
    with patch.object(
        agent,
        "verify_path",
        return_value={"ok": False, "checks": [{"cmd": "ruff", "ok": False, "rc": 1, "output": "err"}]},
    ):
        applied_bad = agent.apply_draft(d_bad["draft"]["draft_id"], run_verify=True)
    assert applied_bad["ok"] is False and applied_bad["rolled_back"] is True
    assert mod.read_text(encoding="utf-8") == original

    # Model-drafted patch -> apply -> verified -> manual undo restores original!
    stub_ok = _PatchStubModel('return "hi"', 'return "hello"')
    d_ok = await agent.draft_patch_with_model("sample.py", "say hello", stub_ok)
    assert d_ok["ok"] is True
    applied_ok = agent.apply_draft(d_ok["draft"]["draft_id"], run_verify=True)
    assert applied_ok["ok"] is True and applied_ok["rolled_back"] is False
    assert 'return "hello"' in mod.read_text(encoding="utf-8")

    rb = agent.rollback_edit(d_ok["draft"]["draft_id"])
    assert rb["ok"] is True and mod.read_text(encoding="utf-8") == original
    assert agent.rollback_edit(d_ok["draft"]["draft_id"])["ok"] is False


@pytest.mark.asyncio
async def test_self_dev_api_and_brain_routes(tmp_path: Path) -> None:
    rt = bootstrap_runtime(load_settings(), db_path=tmp_path / "sd.db")
    tok = secrets.token_urlsafe(12)
    app = create_app(rt.settings, runtime=rt, session_token=tok)
    client = TestClient(app)
    hdr = {"Authorization": f"Bearer {tok}"}

    files = client.get("/api/v1/self-dev/files").json()["files"]
    assert len(files) >= 5
    assert client.get("/api/v1/self-dev/read", params={"path": "01_core/sprite_core/vault.py"}).status_code == 400
    assert client.post("/api/v1/self-dev/apply", json={"draft_id": "x", "approved": False}, headers=hdr).status_code == 400
    assert client.post("/api/v1/self-dev/search", json={"query": "SpriteBrain"}, headers=hdr).json()["ok"] is True
    assert client.get("/api/v1/self-dev/history").status_code == 200

    assert (await rt.brain.respond("list edits"))["tool"] == "self_dev_history"
    assert (await rt.brain.respond("search code for SpriteBrain"))["tool"] == "self_dev_search"
    rb_prop = await rt.brain.respond("rollback last edit")
    assert rb_prop["tool"] == "self_dev_rollback" and rb_prop["pending_proposal"] is not None

    rt.memory.close()
