from __future__ import annotations

import secrets
import sqlite3
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from sprite_core.bootstrap_runtime import bootstrap_runtime
from sprite_core.config import load_settings
from sprite_core.repo_updater import RepoUpdater, detect_license_warning, parse_github_url
from sprite_core.server import create_app
from sprite_core.vault import DpapiVault


def test_dpapi_vault_roundtrip_and_no_plaintext(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    vault = DpapiVault(tmp_path / "vault")
    fake_key = "sk-test-" + secrets.token_hex(12)
    saved = vault.set_secret("OPENAI_API_KEY", fake_key)
    assert saved["configured"] is True
    assert fake_key not in str(saved)

    blob = (tmp_path / "vault" / "OPENAI_API_KEY.dpapi").read_bytes()
    assert fake_key.encode("utf-8") not in blob
    assert vault.get_secret("OPENAI_API_KEY") == fake_key

    summary = vault.status_summary()
    assert fake_key not in str(summary)
    assert any(item["key_name"] == "OPENAI_API_KEY" and item["configured"] for item in summary)

    assert vault.delete_secret("OPENAI_API_KEY") is True
    assert vault.get_secret("OPENAI_API_KEY") is None

    # Vault secret must take precedence over a stale environment variable
    monkeypatch.setenv("OPENAI_API_KEY", "sk-stale-" + secrets.token_hex(12))
    fresh_key = "sk-vault-" + secrets.token_hex(12)
    vault.set_secret("OPENAI_API_KEY", fresh_key)
    assert vault.get_secret("OPENAI_API_KEY") == fresh_key
    summary2 = vault.status_summary()
    oa = next(item for item in summary2 if item["key_name"] == "OPENAI_API_KEY")
    assert oa["source"] == "dpapi_vault"
    with pytest.raises(ValueError, match="Unsupported"):
        vault.set_secret("INVALID_KEY", fake_key)


def test_repo_updater_validation_license_and_ingest(tmp_path: Path) -> None:
    assert parse_github_url("https://github.com/RasaHQ/rasa.git") == (
        "RasaHQ",
        "rasa",
        "https://github.com/RasaHQ/rasa.git",
    )
    with pytest.raises(ValueError, match="github.com"):
        parse_github_url("file:///etc/passwd")
    with pytest.raises(ValueError, match="github.com"):
        parse_github_url("https://evil.example/a/b;rm -rf /")

    sample = tmp_path / "vendor" / "demo"
    sample.mkdir(parents=True)
    (sample / "LICENSE").write_text("MIT License\nCopyright 2026", encoding="utf-8")
    (sample / "pyproject.toml").write_text("[project]\nname='demo'\n", encoding="utf-8")
    assert detect_license_warning(sample) == ("MIT", False)

    schema_sql = (Path(__file__).resolve().parents[2] / "05_memory_and_context" / "sprite_memory" / "schema.sql").read_text(encoding="utf-8")
    conn = sqlite3.connect(":memory:")
    conn.executescript(schema_sql)

    updater = RepoUpdater(tmp_path / "vendor", tmp_path / "skills", tmp_path / "ingested.json")
    fake_ok = MagicMock(returncode=0, stdout="abc1234\n", stderr="")
    with (
        patch("sprite_core.repo_updater.shutil.which", return_value="C:/git.exe"),
        patch("sprite_core.repo_updater._git_run", return_value=fake_ok),
    ):
        res = updater.ingest_or_update("https://github.com/RasaHQ/demo.git", conn)
        assert res["ok"] is True
        assert res["repo"]["license"] == "MIT"
        assert (tmp_path / "skills" / "ingested" / "demo" / "SKILL.md").is_file()
        assert len(updater.list_ingested()) == 1
        dup = updater.ingest_or_update("https://github.com/RasaHQ/demo.git", conn)
        assert dup["action"] == "already_indexed" and dup["duplicate_skipped"] is True
        upd = updater.update_all(conn)
        assert upd["ok"] is True and upd["updated"] == 1

        # Distinct folder whose remote URL points to same upstream keeps its folder label
        fork_dir = tmp_path / "vendor" / "demo-rs"
        (fork_dir / ".git").mkdir(parents=True)
        (fork_dir / "README.md").write_text("# Demo RS\nFast Rust runtime.\n", encoding="utf-8")
        with patch(
            "sprite_core.repo_updater._git_run",
            side_effect=[
                MagicMock(returncode=0, stdout="https://github.com/RasaHQ/demo.git\n", stderr=""),
                MagicMock(returncode=0, stdout="def5678\n", stderr=""),
            ],
        ):
            synced = updater.sync_vendor_dir(conn)
        assert synced["ok"] is True and synced["synced_new"] == 1
        names = sorted(r["repo"] for r in updater.list_ingested())
        assert names == ["demo", "demo-rs"]
        assert (tmp_path / "skills" / "ingested" / "demo-rs" / "SKILL.md").is_file()
    conn.close()


@pytest.mark.asyncio
async def test_media_studio_video_pack(tmp_path: Path) -> None:
    from sprite_core.media_studio import create_video_pack

    with (
        patch("sprite_core.media_studio.neural_tts_available", return_value=False),
        patch("sprite_core.media_studio.shutil.which", return_value=None),
    ):
        out = await create_video_pack("AI Productivity", "Build faster locally. Stay private.", tmp_path / "media")
    assert out["ok"] is True
    assert len(out["slides"]) == 2
    assert Path(out["slides"][0]).is_file()
    assert (Path(out["pack_dir"]) / "metadata.json").is_file()
    assert (Path(out["pack_dir"]) / "script.md").is_file()


def test_keys_and_repos_api_routes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    rt = bootstrap_runtime(load_settings(), db_path=tmp_path / "api.db")
    rt.vault = DpapiVault(tmp_path / "vault")
    tok = secrets.token_urlsafe(12)
    app = create_app(rt.settings, runtime=rt, session_token=tok)
    client = TestClient(app)
    hdr = {"Authorization": f"Bearer {tok}"}

    fake_key = "sk-api-" + secrets.token_hex(12)
    assert client.post("/api/v1/keys", json={"key_name": "OPENAI_API_KEY", "value": fake_key}, headers=hdr).json()["ok"] is True
    listed = client.get("/api/v1/keys").json()
    assert fake_key not in str(listed)
    assert client.delete("/api/v1/keys/OPENAI_API_KEY", headers=hdr).json()["ok"] is True
    assert client.get("/api/v1/repos").status_code == 200
    assert client.post("/api/v1/repos/ingest", json={"url": "http://bad.invalid/x/y"}, headers=hdr).status_code == 400
    rt.memory.close()
