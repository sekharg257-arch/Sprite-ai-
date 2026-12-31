from __future__ import annotations

import json
import sqlite3
import tempfile
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_EXCLUDED_SPECS = ["vault/*.dpapi"]
_BACKUP_PREFIX = "sprite_backup_"
_BACKUP_SUFFIX = ".zip"
_MEMORY_DB_NAME = "sprite_memory.db"
_SETTINGS_NAME = "brain_settings.json"
_MANIFEST_NAME = "backup_manifest.json"
_ALLOWED_RESTORE_NAMES = frozenset({_MEMORY_DB_NAME, _SETTINGS_NAME, _MANIFEST_NAME})


def _snapshot_sqlite(src_db: Path, dst_db: Path) -> None:
    """Create a consistent SQLite snapshot using the built-in online backup API."""
    src_conn = sqlite3.connect(str(src_db))
    dst_conn = sqlite3.connect(str(dst_db))
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()


def _prune_old_backups(backup_root: Path, keep: int) -> list[Path]:
    existing = sorted(backup_root.glob(f"{_BACKUP_PREFIX}*{_BACKUP_SUFFIX}"))
    limit = max(1, int(keep))
    while len(existing) > limit:
        oldest = existing.pop(0)
        oldest.unlink(missing_ok=True)
    return existing


def create_backup(data_dir: Path, *, keep: int = 10) -> dict[str, Any]:
    """Snapshot memory DB and brain settings into a timestamped zip excluding vault secrets."""
    root = Path(data_dir)
    backup_root = root / "backups"
    backup_root.mkdir(parents=True, exist_ok=True)

    now = datetime.now(UTC)
    stamp = now.strftime("%Y%m%d_%H%M%S_%f")
    zip_path = backup_root / f"{_BACKUP_PREFIX}{stamp}{_BACKUP_SUFFIX}"
    included: list[str] = []

    with tempfile.TemporaryDirectory() as tmp_str:
        tmp_dir = Path(tmp_str)
        with zipfile.ZipFile(zip_path, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            db_src = root / _MEMORY_DB_NAME
            if db_src.is_file():
                snap = tmp_dir / _MEMORY_DB_NAME
                _snapshot_sqlite(db_src, snap)
                zf.write(snap, arcname=_MEMORY_DB_NAME)
                included.append(_MEMORY_DB_NAME)
            settings_src = root / _SETTINGS_NAME
            if settings_src.is_file():
                zf.write(settings_src, arcname=_SETTINGS_NAME)
                included.append(_SETTINGS_NAME)
            manifest = {
                "created_at": now.isoformat(),
                "files": included,
                "excluded": list(_EXCLUDED_SPECS),
            }
            zf.writestr(_MANIFEST_NAME, json.dumps(manifest, indent=2))

    remaining = _prune_old_backups(backup_root, keep)
    return {
        "ok": True,
        "backup_path": str(zip_path),
        "bytes": zip_path.stat().st_size,
        "kept": len(remaining),
        "excluded": list(_EXCLUDED_SPECS),
    }


def list_backups(data_dir: Path) -> list[dict[str, Any]]:
    """List local backup archives newest-first without touching vault files."""
    backup_root = Path(data_dir) / "backups"
    if not backup_root.is_dir():
        return []
    archives = sorted(backup_root.glob(f"{_BACKUP_PREFIX}*{_BACKUP_SUFFIX}"), reverse=True)
    items: list[dict[str, Any]] = []
    for path in archives:
        stat = path.stat()
        items.append(
            {
                "name": path.name,
                "path": str(path),
                "bytes": stat.st_size,
                "created_at": datetime.fromtimestamp(stat.st_mtime, tz=UTC).isoformat(),
                "excluded": list(_EXCLUDED_SPECS),
            }
        )
    return items


def restore_backup(backup_path: Path, target_dir: Path) -> dict[str, Any]:
    """Restore allowlisted non-vault files from a backup zip into target_dir."""
    archive = Path(backup_path)
    if not archive.is_file():
        return {"ok": False, "error": f"backup_not_found:{archive}"}
    dest = Path(target_dir)
    dest.mkdir(parents=True, exist_ok=True)
    restored: list[str] = []
    skipped: list[str] = []

    with zipfile.ZipFile(archive, mode="r") as zf:
        for info in zf.infolist():
            name = info.filename.replace("\\", "/")
            if (
                name not in _ALLOWED_RESTORE_NAMES
                or name.lower().endswith(".dpapi")
                or "vault/" in name.lower()
                or ".." in name
            ):
                skipped.append(name)
                continue
            target_file = (dest / name).resolve()
            if target_file.parent != dest.resolve():
                skipped.append(name)
                continue
            target_file.write_bytes(zf.read(info))
            restored.append(name)

    return {
        "ok": True,
        "target_dir": str(dest),
        "restored": restored,
        "skipped": skipped,
    }
