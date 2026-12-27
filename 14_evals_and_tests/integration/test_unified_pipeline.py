from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from sprite_core.bootstrap_runtime import bootstrap_runtime
from sprite_core.config import load_settings
from sprite_core.models import ApprovalToken
from sprite_core.server import create_app


class _EchoModel:
    async def generate(self, messages: list[dict[str, str]], **kwargs: object) -> str:
        return "Unified pipeline online. [SAVE_MEMORY: integration.verified = true]"


def test_unified_pipeline_spine_memory_skills_engines_and_hitl(tmp_path: Path) -> None:
    rt = bootstrap_runtime(load_settings(), db_path=tmp_path / "int.db")
    rt.router.registries.models.register("ollama", _EchoModel())
    rt.brain.set_mode("offline")
    tok = secrets.token_urlsafe(12)
    client = TestClient(create_app(rt.settings, runtime=rt, session_token=tok))
    hdr = {"Authorization": f"Bearer {tok}"}

    # 1. Chat turn uses all indexed repos/skills & saves memory
    chat = client.post("/api/v1/chat", json={"prompt": "explain my system architecture"}, headers=hdr).json()
    assert chat["ok"] is True
    assert chat["repo_mode"] == "all"
    assert chat["repos_used_count"] == rt.skill_loader.total_count()
    assert rt.memory.search_facts("verified", user_id="owner")

    # 2. Engine registry exposes live probes & repo search
    engines = client.get("/api/v1/engines").json()
    assert engines["summary"]["total"] >= 50
    assert engines["summary"]["live_ready"] >= 15

    # 3. Tier-2 HITL write requires exact SHA-256 args-bound token
    target = tmp_path / "hitl_out.txt"
    prop = rt.router.mcp.build_proposal(
        "p-int-1", "local", "write_approved_file", {"path": str(target), "content": "ok"}
    )
    rt.router.stage_proposal(prop)
    valid_tok = ApprovalToken(
        proposal_id="p-int-1",
        args_sha256=prop.args_sha256(),
        approver_channel="ui",
        expires_at=datetime.now(UTC) + timedelta(seconds=30),
    )
    with patch("sprite_core.bootstrap_runtime.write_approved_file", return_value={"ok": True}):
        out = client.post(
            "/api/v1/approve",
            json={"proposal_id": "p-int-1", "token": valid_tok.model_dump(mode="json")},
            headers=hdr,
        ).json()
    assert out["ok"] is True

    # 4. Audit log records actions cleanly
    audit = client.get("/api/v1/audit").json()
    assert len(audit["audit"]) >= 1
    rt.memory.close()
