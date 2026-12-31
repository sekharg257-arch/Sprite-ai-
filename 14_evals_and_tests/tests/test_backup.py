from __future__ import annotations

import json
import zipfile
from pathlib import Path

from sprite_core.backup import create_backup, list_backups, restore_backup
from sprite_memory.store import ThreeTierMemory


def test_backup_excludes_vault_prunes_and_roundtrips(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    vault_dir = data_dir / "vault"
    vault_dir.mkdir()
    secret_blob = vault_dir / "OPENAI_API_KEY.dpapi"
    secret_blob.write_bytes(b"SECRET_DPAPI_BYTES")

    settings_file = data_dir / "brain_settings.json"
    settings_file.write_text(json.dumps({"model": "qwen3.5:2b"}), encoding="utf-8")

    mem = ThreeTierMemory(data_dir / "sprite_memory.db")
    mem.remember_fact("owner", "pref", "theme", "stark")
    mem.record_decision("owner", "backup", "Use SQLite online backup")
    mem.close()

    res1 = create_backup(data_dir, keep=2)
    res2 = create_backup(data_dir, keep=2)
    res3 = create_backup(data_dir, keep=2)
    assert res3["ok"] is True
    assert res3["kept"] == 2
    assert res3["excluded"] == ["vault/*.dpapi"]
    assert res3["bytes"] > 0

    listed = list_backups(data_dir)
    assert len(listed) == 2
    assert not Path(res1["backup_path"]).exists()
    assert Path(res2["backup_path"]).exists()

    latest_zip = Path(res3["backup_path"])
    with zipfile.ZipFile(latest_zip, "r") as zf:
        names = zf.namelist()
        assert "sprite_memory.db" in names
        assert "brain_settings.json" in names
        assert "backup_manifest.json" in names
        assert all(".dpapi" not in n and "vault" not in n.lower() for n in names)

    # Inject synthetic hostile entries into a copy to ensure restore refuses vault/dpapi/zip-slip
    poison_zip = tmp_path / "poison.zip"
    with zipfile.ZipFile(latest_zip, "r") as src, zipfile.ZipFile(poison_zip, "w") as dst:
        for item in src.infolist():
            dst.writestr(item, src.read(item))
        dst.writestr("vault/EVIL.dpapi", b"bad")
        dst.writestr("../escape.txt", b"bad")

    restore_dir = tmp_path / "restored"
    (restore_dir / "vault").mkdir(parents=True)
    live_vault = restore_dir / "vault" / "KEEP.dpapi"
    live_vault.write_bytes(b"LIVE")

    restored = restore_backup(poison_zip, restore_dir)
    assert restored["ok"] is True
    assert "sprite_memory.db" in restored["restored"]
    assert "brain_settings.json" in restored["restored"]
    assert "vault/EVIL.dpapi" in restored["skipped"]
    assert "../escape.txt" in restored["skipped"]
    assert live_vault.read_bytes() == b"LIVE"
    assert not (restore_dir / "vault" / "EVIL.dpapi").exists()

    reopened = ThreeTierMemory(restore_dir / "sprite_memory.db")
    assert reopened.search_facts("stark")[0]["value"] == "stark"
    assert reopened.search_decisions("SQLite")[0]["topic"] == "backup"
    reopened.close()

    assert restore_backup(tmp_path / "missing.zip", restore_dir)["ok"] is False
    assert list_backups(tmp_path / "empty_dir") == []
