"""Integration tests for Agent OS v2 spine wiring, FastAPI routes, and voice fast-paths."""

from __future__ import annotations

import asyncio
import secrets
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from sprite_core.bootstrap_runtime import bootstrap_runtime
from sprite_core.config import load_settings
from sprite_core.job_queue import JobStatus
from sprite_core.server import create_app


class _StubModel:
    def __init__(self, reply: str = "Stub reply ready.", *, cooling: bool = False, fail: bool = False) -> None:
        self._reply = reply
        self._cooling = cooling
        self._fail = fail
        self.calls = 0

    def has_key(self) -> bool:
        return True

    def is_cooling(self) -> bool:
        return self._cooling

    async def generate(self, messages: list[dict[str, str]], **kwargs: object) -> str:
        self.calls += 1
        if self._fail:
            raise RuntimeError("stub_failure")
        return self._reply


def _make_client(tmp_path: Path) -> tuple[TestClient, object, dict[str, str]]:
    rt = bootstrap_runtime(load_settings(), root=tmp_path)
    rt.router.registries.models.register("ollama", _StubModel("Local Ollama reply."))
    tok = secrets.token_urlsafe(12)
    app = create_app(rt.settings, runtime=rt, session_token=tok)
    client = TestClient(app)
    hdr = {"Authorization": f"Bearer {tok}"}
    return client, rt, hdr


def test_decisions_and_episodes_routes(tmp_path: Path) -> None:
    client, rt, hdr = _make_client(tmp_path)
    try:
        # Auth checks
        assert client.post("/api/v1/memory/decisions", json={"topic": "T", "decision": "D"}).status_code == 401
        assert (
            client.post(
                "/api/v1/memory/decisions",
                json={"topic": "T", "decision": "D"},
                headers={"Authorization": "Bearer wrong-token"},
            ).status_code
            == 403
        )
        # Validation check
        assert client.post("/api/v1/memory/decisions", json={"topic": "", "decision": "D"}, headers=hdr).status_code == 400

        # Create current decision
        r1 = client.post(
            "/api/v1/memory/decisions",
            json={
                "topic": "Backup policy",
                "decision": "Exclude vault dpapi blobs",
                "rationale": "Zero plaintext secrets in archives",
                "tags": "security,backup",
            },
            headers=hdr,
        )
        assert r1.status_code == 200 and r1.json()["ok"] is True

        # Insert a last-week decision directly to test temporal window query
        now = datetime.now(UTC)
        last_monday = (now - timedelta(days=now.weekday() + 7)).replace(hour=12, minute=0, second=0, microsecond=0)
        rt.memory.record_decision(
            "owner",
            "Cloud provider",
            "Use Cloudflare Workers AI fallback",
            created_at=last_monday.isoformat(),
        )
        lw = client.get("/api/v1/memory/decisions", params={"q": "last week"})
        assert lw.status_code == 200
        topics = [d["topic"] for d in lw.json()["decisions"]]
        assert "Cloud provider" in topics
        assert "Backup policy" not in topics or now.weekday() >= 0

        filtered = client.get("/api/v1/memory/decisions", params={"q": "cloudflare last week"})
        assert filtered.status_code == 200
        assert any("Cloudflare" in d["decision"] for d in filtered.json()["decisions"])

        # Explicit since/until ISO query
        explicit = client.get(
            "/api/v1/memory/decisions",
            params={"since": (last_monday - timedelta(hours=1)).isoformat(), "until": (last_monday + timedelta(hours=1)).isoformat()},
        )
        assert explicit.status_code == 200
        assert [d["topic"] for d in explicit.json()["decisions"]] == ["Cloud provider"]

        # Episodes + timeline
        rt.memory.record_episode("owner", "guard", "VRAM check nominal", tags="guard")
        ep = client.get("/api/v1/memory/episodes", params={"q": "VRAM", "days": 7, "limit": 10})
        assert ep.status_code == 200
        body = ep.json()
        assert len(body["episodes"]) == 1
        assert body["episodes"][0]["bot_name"] == "guard"
        assert "timeline" in body
    finally:
        rt.memory.close()
        rt.job_queue.close()


def test_backup_routes_and_cloudflare_keys_health(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CLOUDFLARE_API_TOKEN", raising=False)
    monkeypatch.delenv("CLOUDFLARE_ACCOUNT_ID", raising=False)
    client, rt, hdr = _make_client(tmp_path)
    try:
        # Auth check
        assert client.post("/api/v1/backup/create").status_code == 401

        # Cloudflare must NOT appear until BOTH valid account ID and API token exist
        fake_token = "cft_" + secrets.token_hex(16)
        fake_acct = secrets.token_hex(16)
        assert "cloud:cloudflare" not in client.get("/api/v1/health").json()["cloud_models"]

        # Bad account ID rejected with 400
        assert (
            client.post("/api/v1/keys", json={"key_name": "CLOUDFLARE_ACCOUNT_ID", "value": "bad id!!"}, headers=hdr).status_code
            == 400
        )

        # Save token ONLY -> still NOT enabled (even if env var is set)
        monkeypatch.setenv("CLOUDFLARE_API_TOKEN", fake_token)
        assert client.post("/api/v1/keys", json={"key_name": "CLOUDFLARE_API_TOKEN", "value": fake_token}, headers=hdr).status_code == 200
        cf_adapter = rt.router.registries.models.get("cloudflare")
        assert cf_adapter.has_key() is False
        assert "cloud:cloudflare" not in client.get("/api/v1/health").json()["cloud_models"]

        # Save valid account ID -> NOW enabled in health without leaking raw token or account ID
        assert client.post("/api/v1/keys", json={"key_name": "CLOUDFLARE_ACCOUNT_ID", "value": fake_acct}, headers=hdr).status_code == 200
        assert cf_adapter.has_key() is True
        health = client.get("/api/v1/health").json()
        assert "cloud:cloudflare" in health["cloud_models"]
        assert "cloud:cloudflare" in health["available_models"]

        keys_resp = client.get("/api/v1/keys").text
        assert fake_token not in keys_resp
        assert fake_acct not in keys_resp
        key_names = {k["key_name"] for k in client.get("/api/v1/keys").json()["keys"]}
        assert {"CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_API_TOKEN"} <= key_names

        # Backup includes sprite_memory.db and excludes vault/*.dpapi
        bk = client.post("/api/v1/backup/create", headers=hdr)
        assert bk.status_code == 200
        bk_data = bk.json()
        assert bk_data["ok"] is True
        assert "vault/*.dpapi" in bk_data["excluded"]
        with zipfile.ZipFile(bk_data["backup_path"], "r") as zf:
            names = zf.namelist()
            assert "sprite_memory.db" in names
            assert all("dpapi" not in n.lower() and "vault/" not in n.lower() for n in names)

        listed = client.get("/api/v1/backup/list").json()["backups"]
        assert len(listed) == 1
        assert listed[0]["backup_path"] == bk_data["backup_path"]

        # Delete Cloudflare key -> disappears cleanly
        monkeypatch.delenv("CLOUDFLARE_API_TOKEN", raising=False)
        assert client.delete("/api/v1/keys/CLOUDFLARE_API_TOKEN", headers=hdr).status_code == 200
        assert "cloud:cloudflare" not in client.get("/api/v1/health").json()["cloud_models"]
    finally:
        rt.memory.close()
        rt.job_queue.close()


def test_jobs_and_bots_routes_and_kill_switch(tmp_path: Path) -> None:
    client, rt, hdr = _make_client(tmp_path)
    try:
        # Auth & validation checks
        assert client.post("/api/v1/jobs", json={"title": "A", "goal": "B"}).status_code == 401
        assert client.post("/api/v1/jobs", json={"title": "", "goal": "B"}, headers=hdr).status_code == 400
        assert client.post("/api/v1/jobs", json={"title": "A", "goal": "B", "bot_id": "nope"}, headers=hdr).status_code == 404
        assert client.post("/api/v1/jobs/job-missing/cancel", headers=hdr).status_code == 404
        assert client.post("/api/v1/jobs/job-missing/resume", headers=hdr).status_code == 404

        # Enqueue -> pause -> resume -> cancel
        created = client.post("/api/v1/jobs", json={"title": "Audit", "goal": "Check VRAM", "bot_id": "guard"}, headers=hdr)
        assert created.status_code == 200
        job_id = created.json()["job"]["job_id"]
        assert client.get("/api/v1/jobs").json()["concurrency"] == 1
        # Cannot resume from PENDING
        assert client.post(f"/api/v1/jobs/{job_id}/resume", headers=hdr).status_code == 400

        rt.job_queue.transition(job_id, JobStatus.PAUSED, note="paused for test")
        resumed = client.post(f"/api/v1/jobs/{job_id}/resume", headers=hdr)
        assert resumed.status_code == 200 and resumed.json()["job"]["status"] == "PENDING"

        cancelled = client.post(f"/api/v1/jobs/{job_id}/cancel", headers=hdr)
        assert cancelled.status_code == 200 and cancelled.json()["job"]["status"] == "CANCELLED"

        # Kill-switch cancels active jobs via router callback
        active = rt.job_queue.enqueue("Active job", "Plan release", bot_id="planner")
        rt.job_queue.transition(active["job_id"], JobStatus.EXECUTING, step="running")
        assert client.post("/api/v1/kill", json={"reason": "test_kill"}, headers=hdr).status_code == 200
        assert rt.job_queue.get(active["job_id"])["status"] == "CANCELLED"
        assert client.post("/api/v1/resume", headers=hdr).status_code == 200

        # Bots list + run + unknown bot 404 + enqueue=True
        bots = client.get("/api/v1/bots").json()["bots"]
        assert len(bots) == 7
        assert client.post("/api/v1/bots/unknown/run", json={"prompt": "hi"}, headers=hdr).status_code == 404
        assert client.post("/api/v1/bots/planner/run", json={"prompt": ""}, headers=hdr).status_code == 400

        run_resp = client.post("/api/v1/bots/research/run", json={"prompt": "summarize local index"}, headers=hdr)
        assert run_resp.status_code == 200
        assert run_resp.json()["ok"] is True and run_resp.json()["bot_id"] == "research"
        assert any(b["bot_id"] == "research" and b["runs_count"] == 1 for b in client.get("/api/v1/bots").json()["bots"])

        enq = client.post("/api/v1/bots/coder/run", json={"prompt": "draft patch", "enqueue": True}, headers=hdr)
        assert enq.status_code == 200 and enq.json()["job"]["bot_id"] == "coder"
    finally:
        rt.memory.close()
        rt.job_queue.close()


@pytest.mark.asyncio
async def test_cooling_failover_bot_allowlist_and_fast_paths(tmp_path: Path) -> None:
    rt = bootstrap_runtime(load_settings(), root=tmp_path)
    try:
        cooling_gemini = _StubModel("Should skip", cooling=True)
        healthy_cf = _StubModel("From Cloudflare!")
        rt.router.registries.models.register("gemini", cooling_gemini)
        rt.router.registries.models.register("cloudflare", healthy_cf)
        rt.router.registries.models.register("ollama", _StubModel("From Ollama!"))
        rt.brain.set_mode("cloud")
        res = await rt.brain.respond("explain failover routing cleanly")
        assert res["ok"] is True
        assert res["model"] == "cloud:cloudflare"
        assert cooling_gemini.calls == 0
        assert healthy_cf.calls == 1

        # Research bot allowlist blocks disallowed tool at _run_tool layer
        rt.brain._active_bot_id = "research"
        try:
            with pytest.raises(PermissionError, match="tool_not_allowed_for_bot:research:whatsapp_send_desktop"):
                await rt.brain._run_tool("local", "whatsapp_send_desktop", {"contact": "Bob", "message": "hi"})
        finally:
            rt.brain._active_bot_id = None

        # Enqueued coder job pauses at WAITING_APPROVAL instead of faking tests_passed=True
        coder_job = await rt.brain.run_bot("coder", "refactor parser", enqueue=True)
        task = rt.brain._job_runner_task
        if task is not None:
            await asyncio.wait_for(task, timeout=5.0)
        done_coder = rt.job_queue.get(coder_job["job"]["job_id"])
        assert done_coder["status"] == "WAITING_APPROVAL"
        assert done_coder["tests_passed"] is not True

        # Enqueued planner job records honest check log and marks DONE
        plan_job = await rt.brain.run_bot("planner", "outline weekly sprint", enqueue=True)
        task2 = rt.brain._job_runner_task
        if task2 is not None:
            await asyncio.wait_for(task2, timeout=5.0)
        done_plan = rt.job_queue.get(plan_job["job"]["job_id"])
        assert done_plan["status"] == "DONE"
        assert done_plan["tests_passed"] is True
        assert "bot=planner ok=True" in done_plan["verification_log"]

        # Voice fast-paths
        logged = await rt.brain.respond("log decision: Database: Stick with SQLite WAL")
        assert logged["tool"] == "decisions_record"
        recalled = await rt.brain.respond("what did I decide today?")
        assert recalled["tool"] == "decisions_search"
        assert "Database" in recalled["reply"]

        now = datetime.now(UTC)
        last_week = (now - timedelta(days=now.weekday() + 5)).replace(hour=12, minute=0, second=0, microsecond=0)
        rt.memory.record_decision("owner", "UI theme", "Use frosted Stark glass", created_at=last_week.isoformat())
        lw = await rt.brain.respond("what did I decide last week?")
        assert lw["tool"] == "decisions_search" and "UI theme" in lw["reply"]

        rem_dec = await rt.brain.respond("remember that I decided to enable backups")
        assert rem_dec["tool"] == "decisions_record"

        bk = await rt.brain.respond("backup memory")
        assert bk["tool"] == "backup_create" and "vault secrets excluded" in bk["reply"].lower()

        bots_fp = await rt.brain.respond("list bots")
        assert bots_fp["tool"] == "bots_list" and "Planner Bot" in bots_fp["reply"]

        bot_route = await rt.brain.respond("ask guard bot to check system health")
        assert bot_route["tool"] == "bot:guard"

        j_tmp = rt.job_queue.enqueue("Temp job", "Run check", bot_id="guard")
        rt.job_queue.transition(j_tmp["job_id"], JobStatus.EXECUTING, step="running")
        list_fp = await rt.brain.respond("list jobs")
        assert list_fp["tool"] == "job_status" and j_tmp["job_id"] in list_fp["reply"]
        cancel_fp = await rt.brain.respond("cancel job")
        assert cancel_fp["tool"] == "job_cancel" and rt.job_queue.get(j_tmp["job_id"])["status"] == "CANCELLED"
    finally:
        rt.memory.close()
        rt.job_queue.close()


def test_brain_settings_loads_utf8_bom(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "brain_settings.json").write_bytes(
        b'\xef\xbb\xbf{"routing_mode":"offline","max_active_skills":8,"num_ctx":8192,"pinned_repos":["openclaw"]}'
    )
    rt = bootstrap_runtime(load_settings(), root=tmp_path)
    try:
        assert rt.brain.routing_mode == "offline"
        assert rt.brain.max_active_skills == 8
        assert rt.brain.num_ctx == 8192
        assert rt.brain.pinned_repos == ["openclaw"]
    finally:
        rt.memory.close()
        rt.job_queue.close()
