from __future__ import annotations

import secrets
from pathlib import Path

from fastapi.testclient import TestClient

from sprite_core.bootstrap_runtime import bootstrap_runtime
from sprite_core.config import load_settings
from sprite_core.server import create_app


def test_hud_dist_and_full_api_lifecycle_e2e(tmp_path: Path) -> None:
    rt = bootstrap_runtime(load_settings(), db_path=tmp_path / "e2e.db")
    tok = secrets.token_urlsafe(12)
    client = TestClient(create_app(rt.settings, runtime=rt, session_token=tok))
    hdr = {"Authorization": f"Bearer {tok}"}

    # Built HUD HTML served cleanly
    index = client.get("/")
    assert index.status_code == 200
    assert "text/html" in index.headers.get("content-type", "")

    # Loopback session & core telemetry/health endpoints
    assert client.get("/api/v1/session").json()["token"] == tok
    health = client.get("/api/v1/health").json()
    assert health["ok"] is True
    assert health["hot_load_unsigned_code"] is False
    assert health["engines_summary"]["total"] >= 50

    assert client.get("/api/v1/skills").json()["total"] >= 50
    assert len(client.get("/api/v1/repos").json()["repos"]) >= 50
    assert len(client.get("/api/v1/self-dev/files").json()["files"]) >= 5

    # Kill-switch -> resume lifecycle
    assert client.post("/api/v1/kill", json={"reason": "e2e_test"}, headers=hdr).json()["killed"] is True
    blocked = client.post("/api/v1/chat", json={"prompt": "hello"}, headers=hdr).json()
    assert blocked["ok"] is False
    assert client.post("/api/v1/resume", headers=hdr).json()["killed"] is False
    rt.memory.close()
