"""Parameterized skill package synthesizer and sample skill generators.

IMPORTANT: Static AST checks performed here are defense-in-depth ONLY and are NOT a
security boundary (Upgrade #9). Untrusted skill execution MUST pass through isolated
OS/process execution in ``skill_forge.sandbox_runner``.
"""

from __future__ import annotations

import ast
import os
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from common.schemas import SideEffectClass, canonical_json_bytes, sha256_hex
from skill_forge.registry import SkillManifest, SkillRegistry, SkillStatus

_SAFE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_FORBIDDEN_CALL_NAMES = frozenset({"eval", "exec", "compile", "__import__"})
_FORBIDDEN_ATTR_CALLS = frozenset({"os.system", "os.popen", "pickle.loads", "pickle.load"})
_FORBIDDEN_IMPORTS = frozenset({"ctypes", "pickle", "marshal"})

_BATCH_ORGANIZER_CODE = '''"""Idempotent file organizer with SHA-256 JSON undo log."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _safe_child(root: Path, rel_path: str) -> Path:
    resolved_root = root.resolve()
    candidate = (resolved_root / rel_path).resolve()
    if not candidate.is_relative_to(resolved_root):
        raise ValueError(f"path escapes target_dir: {rel_path}")
    return candidate


def _write_json_atomic(path: Path, payload: Any) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(json.dumps(payload, indent=2, sort_keys=True).encode("utf-8"))
    os.replace(tmp, path)


def _unique_dest(dest: Path, src_sha: str) -> tuple[Path, bool]:
    if not dest.exists():
        return dest, False
    if _sha256_file(dest) == src_sha:
        return dest, True
    counter = 1
    while True:
        candidate = dest.with_name(f"{dest.stem}_{counter}{dest.suffix}")
        if not candidate.exists():
            return candidate, False
        if _sha256_file(candidate) == src_sha:
            return candidate, True
        counter += 1


def _rollback(root: Path, undo_path: Path) -> dict[str, Any]:
    if not undo_path.is_file():
        return {"ok": True, "action": "rollback", "restored": [], "skipped": []}
    records = json.loads(undo_path.read_text(encoding="utf-8"))
    restored: list[dict[str, str]] = []
    skipped: list[str] = []
    created_dirs: set[Path] = set()
    for item in reversed(records):
        src = _safe_child(root, str(item["src"]))
        dst = _safe_child(root, str(item["dst"]))
        expected = str(item["sha256"])
        if not dst.is_file():
            skipped.append(str(item["dst"]))
            continue
        actual = _sha256_file(dst)
        if actual != expected:
            raise RuntimeError(f"SHA-256 mismatch on rollback for {item['dst']}")
        src.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(dst), str(src))
        restored.append({"from": str(item["dst"]), "to": str(item["src"])})
        created_dirs.add(dst.parent)
    for bucket in sorted(created_dirs, key=lambda p: len(p.parts), reverse=True):
        if bucket != root.resolve() and bucket.is_dir() and not any(bucket.iterdir()):
            bucket.rmdir()
    undo_path.unlink(missing_ok=True)
    return {"ok": True, "action": "rollback", "restored": restored, "skipped": skipped}


def run(params: dict[str, Any]) -> dict[str, Any]:
    root = Path(str(params["target_dir"])).resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"target_dir not found: {root}")
    undo_name = str(params.get("undo_log_name", ".winai_undo_log.json"))
    undo_path = _safe_child(root, undo_name)
    if bool(params.get("rollback", False)):
        return _rollback(root, undo_path)
    dry_run = bool(params.get("dry_run", False))
    moves: list[dict[str, str]] = []
    skipped: list[str] = []
    for entry in sorted(root.iterdir(), key=lambda p: p.name):
        if not entry.is_file() or entry.name == undo_name or entry.name.endswith(".tmp"):
            continue
        bucket = entry.suffix[1:].lower() if entry.suffix else "no_ext"
        src_sha = _sha256_file(entry)
        raw_dest = _safe_child(root, f"{bucket}/{entry.name}")
        dest, identical = _unique_dest(raw_dest, src_sha)
        if identical:
            skipped.append(entry.name)
            continue
        rel_src = entry.relative_to(root).as_posix()
        rel_dst = dest.relative_to(root).as_posix()
        moves.append({"src": rel_src, "dst": rel_dst, "sha256": src_sha})
        if not dry_run:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(entry), str(dest))
            if _sha256_file(dest) != src_sha:
                raise RuntimeError(f"post-move SHA-256 mismatch for {rel_dst}")
    if moves and not dry_run:
        existing = json.loads(undo_path.read_text(encoding="utf-8")) if undo_path.is_file() else []
        _write_json_atomic(undo_path, [*existing, *moves])
    return {
        "ok": True,
        "action": "organize",
        "dry_run": dry_run,
        "moved": moves,
        "skipped": skipped,
        "undo_log": undo_name if undo_path.is_file() else None,
    }


def main() -> int:
    raw = sys.stdin.read().strip()
    params = json.loads(raw) if raw else {}
    print(json.dumps(run(params), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''

_BATCH_ORGANIZER_TEST = '''"""Standalone isolated test for batch_file_organizer."""

from __future__ import annotations

import hashlib
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import skill  # noqa: E402


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_organize_idempotent_and_rollback() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "notes.txt").write_text("alpha", encoding="utf-8")
        (root / "data.csv").write_text("a,b\\n1,2\\n", encoding="utf-8")
        (root / "README").write_text("no ext", encoding="utf-8")
        before = {p.name: _digest(p) for p in root.iterdir() if p.is_file()}

        first = skill.run({"target_dir": str(root)})
        assert first["ok"] is True
        assert len(first["moved"]) == 3
        assert (root / "txt" / "notes.txt").is_file()
        assert (root / "csv" / "data.csv").is_file()
        assert (root / "no_ext" / "README").is_file()
        undo_log = root / ".winai_undo_log.json"
        assert undo_log.is_file()
        assert len(json.loads(undo_log.read_text(encoding="utf-8"))) == 3

        second = skill.run({"target_dir": str(root)})
        assert second["ok"] is True
        assert second["moved"] == []

        rolled = skill.run({"target_dir": str(root), "rollback": True})
        assert rolled["ok"] is True
        assert len(rolled["restored"]) == 3
        assert not undo_log.exists()
        assert not (root / "txt").exists()
        after = {p.name: _digest(p) for p in root.iterdir() if p.is_file()}
        assert after == before


if __name__ == "__main__":
    test_organize_idempotent_and_rollback()
    print("batch_file_organizer: OK")
'''

_EXCEL_SUMMARY_CODE = '''"""Zero-COM CSV/row summary generator producing JSON and CSV reports."""

from __future__ import annotations

import csv
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any


def _to_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        num = float(text)
    except ValueError:
        return None
    if num != num or num in (float("inf"), float("-inf")):
        return None
    return num


def _load_rows(params: dict[str, Any]) -> tuple[list[dict[str, Any]], str]:
    input_csv = params.get("input_csv")
    if input_csv:
        path = Path(str(input_csv)).resolve()
        raw = path.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        with path.open("r", encoding="utf-8", newline="") as handle:
            rows = [dict(row) for row in csv.DictReader(handle)]
        return rows, digest
    raw_rows = params.get("rows")
    if not isinstance(raw_rows, list):
        raise ValueError("either input_csv or rows list must be provided")
    rows = [dict(item) for item in raw_rows]
    canonical = json.dumps(rows, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return rows, hashlib.sha256(canonical).hexdigest()


def _write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def _summarize_columns(
    rows: list[dict[str, Any]],
    numeric_columns: list[str] | None,
) -> dict[str, dict[str, float | int]]:
    if not rows:
        return {}
    all_cols = list(numeric_columns) if numeric_columns else sorted({k for r in rows for k in r})
    summary: dict[str, dict[str, float | int]] = {}
    for col in all_cols:
        values = [v for v in (_to_float(row.get(col)) for row in rows) if v is not None]
        if not values:
            continue
        total = sum(values)
        summary[col] = {
            "count": len(values),
            "sum": round(total, 6),
            "avg": round(total / len(values), 6),
            "min": round(min(values), 6),
            "max": round(max(values), 6),
        }
    return summary


def run(params: dict[str, Any]) -> dict[str, Any]:
    rows, input_sha256 = _load_rows(params)
    requested_cols = params.get("numeric_columns")
    cols = [str(c) for c in requested_cols] if requested_cols else None
    columns = _summarize_columns(rows, cols)
    report: dict[str, Any] = {
        "ok": True,
        "row_count": len(rows),
        "input_sha256": input_sha256,
        "columns": columns,
    }
    output_json = params.get("output_json")
    if output_json:
        payload = json.dumps(report, indent=2, sort_keys=True).encode("utf-8")
        _write_atomic(Path(str(output_json)), payload)
    output_csv = params.get("output_csv")
    if output_csv:
        lines = ["column,count,sum,avg,min,max"]
        for col in sorted(columns):
            stats = columns[col]
            lines.append(
                f"{col},{stats['count']},{stats['sum']},{stats['avg']},{stats['min']},{stats['max']}"
            )
        _write_atomic(Path(str(output_csv)), ("\\n".join(lines) + "\\n").encode("utf-8"))
    return report


def main() -> int:
    raw = sys.stdin.read().strip()
    params = json.loads(raw) if raw else {}
    print(json.dumps(run(params), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''

_EXCEL_SUMMARY_TEST = '''"""Standalone isolated test for excel_summary_report."""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import skill  # noqa: E402


def test_csv_and_inline_summary() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        csv_in = root / "sales.csv"
        csv_in.write_text("item,qty,revenue\\na,2,10.5\\nb,4,29.5\\n", encoding="utf-8")
        out_json = root / "report.json"
        out_csv = root / "report.csv"

        first = skill.run({
            "input_csv": str(csv_in),
            "output_json": str(out_json),
            "output_csv": str(out_csv),
        })
        assert first["ok"] is True
        assert first["row_count"] == 2
        assert first["columns"]["qty"] == {
            "count": 2, "sum": 6.0, "avg": 3.0, "min": 2.0, "max": 4.0,
        }
        assert first["columns"]["revenue"]["sum"] == 40.0
        assert json.loads(out_json.read_text(encoding="utf-8")) == first
        assert "revenue,2,40.0,20.0,10.5,29.5" in out_csv.read_text(encoding="utf-8")

        second = skill.run({
            "input_csv": str(csv_in),
            "output_json": str(out_json),
            "output_csv": str(out_csv),
        })
        assert second == first

        inline = skill.run({"rows": [{"score": 10}, {"score": 20}]})
        assert inline["columns"]["score"]["avg"] == 15.0


if __name__ == "__main__":
    test_csv_and_inline_summary()
    print("excel_summary_report: OK")
'''

_REPO_STATUS_CODE = '''"""Read-only folder and git-HEAD status briefing generator."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

DEFAULT_IGNORED = (
    ".git",
    "__pycache__",
    ".venv",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "node_modules",
)


def _read_git_head(root: Path) -> str | None:
    head = root / ".git" / "HEAD"
    if not head.is_file():
        return None
    text = head.read_text(encoding="utf-8", errors="replace").strip()
    if text.startswith("ref: refs/heads/"):
        return text.removeprefix("ref: refs/heads/")
    return text[:12]


def run(params: dict[str, Any]) -> dict[str, Any]:
    root = Path(str(params["repo_dir"])).resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"repo_dir not found: {root}")
    large_threshold = int(params.get("large_file_bytes", 102400))
    top_n = max(1, int(params.get("top_n", 5)))
    ignored = set(params.get("ignore_dirs") or DEFAULT_IGNORED)
    by_ext: dict[str, dict[str, int]] = {}
    large_files: list[dict[str, Any]] = []
    total_files = 0
    total_bytes = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in ignored)
        base = Path(dirpath)
        for name in sorted(filenames):
            path = base / name
            if not path.is_file():
                continue
            size = path.stat().st_size
            ext = path.suffix.lower() if path.suffix else "<no_ext>"
            bucket = by_ext.setdefault(ext, {"count": 0, "bytes": 0})
            bucket["count"] += 1
            bucket["bytes"] += size
            total_files += 1
            total_bytes += size
            if size >= large_threshold:
                large_files.append({"path": path.relative_to(root).as_posix(), "bytes": size})
    large_files.sort(key=lambda item: (-int(item["bytes"]), str(item["path"])))
    return {
        "ok": True,
        "git_branch": _read_git_head(root),
        "total_files": total_files,
        "total_bytes": total_bytes,
        "by_extension": {k: by_ext[k] for k in sorted(by_ext)},
        "large_files": large_files[:top_n],
    }


def main() -> int:
    raw = sys.stdin.read().strip()
    params = json.loads(raw) if raw else {}
    print(json.dumps(run(params), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''

_REPO_STATUS_TEST = '''"""Standalone isolated test for repo_status_briefing."""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import skill  # noqa: E402


def test_repo_status_briefing_readonly() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / ".git").mkdir()
        (root / ".git" / "HEAD").write_text("ref: refs/heads/main\\n", encoding="utf-8")
        (root / ".git" / "config").write_text("ignored", encoding="utf-8")
        (root / "app.py").write_text("print('hi')\\n", encoding="utf-8")
        (root / "README.md").write_text("# Demo\\n", encoding="utf-8")
        (root / "blob.bin").write_bytes(b"x" * 2048)

        snapshot_before = sorted(
            p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()
        )
        result = skill.run({"repo_dir": str(root), "large_file_bytes": 1024, "top_n": 3})
        snapshot_after = sorted(
            p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()
        )

        assert result["ok"] is True
        assert result["git_branch"] == "main"
        assert result["total_files"] == 3
        assert result["by_extension"][".py"]["count"] == 1
        assert result["by_extension"][".md"]["count"] == 1
        assert result["by_extension"][".bin"]["bytes"] == 2048
        assert result["large_files"] == [{"path": "blob.bin", "bytes": 2048}]
        assert snapshot_after == snapshot_before


if __name__ == "__main__":
    test_repo_status_briefing_readonly()
    print("repo_status_briefing: OK")
'''


@dataclass(frozen=True)
class _SampleTemplate:
    skill_id: str
    name: str
    description: str
    triggers: tuple[str, ...]
    side_effect_class: SideEffectClass
    params_schema: dict[str, Any]
    pre_condition: str
    post_condition: str
    rollback_hint: str
    code: str
    test_code: str


_SAMPLE_TEMPLATES: dict[str, _SampleTemplate] = {
    "batch_file_organizer": _SampleTemplate(
        skill_id="batch_file_organizer",
        name="Batch File Organizer",
        description="Organize top-level files into extension folders with SHA-256 JSON undo log.",
        triggers=(
            "organize files",
            "batch file organizer",
            "sort files by extension",
        ),
        side_effect_class=SideEffectClass.LOCAL_WRITE,
        params_schema={
            "type": "object",
            "required": ["target_dir"],
            "properties": {
                "target_dir": {"type": "string"},
                "rollback": {"type": "boolean", "default": False},
                "dry_run": {"type": "boolean", "default": False},
                "undo_log_name": {"type": "string", "default": ".winai_undo_log.json"},
            },
        },
        pre_condition="target_dir exists and is a readable/writable directory",
        post_condition="files organized by extension with matching SHA-256 undo log",
        rollback_hint="Re-run with rollback=True to restore exact SHA-256 verified pre-images",
        code=_BATCH_ORGANIZER_CODE,
        test_code=_BATCH_ORGANIZER_TEST,
    ),
    "excel_summary_report": _SampleTemplate(
        skill_id="excel_summary_report",
        name="Excel Summary Report",
        description="Compute deterministic CSV/row totals, avg, min, max JSON and CSV summaries.",
        triggers=(
            "excel summary",
            "spreadsheet summary report",
            "csv summary report",
        ),
        side_effect_class=SideEffectClass.LOCAL_WRITE,
        params_schema={
            "type": "object",
            "properties": {
                "input_csv": {"type": "string"},
                "rows": {"type": "array"},
                "output_json": {"type": "string"},
                "output_csv": {"type": "string"},
                "numeric_columns": {"type": "array", "items": {"type": "string"}},
            },
        },
        pre_condition="input_csv exists or inline rows list is provided",
        post_condition="JSON/CSV summary files written atomically with exact numeric stats",
        rollback_hint="Re-generate or remove output_json/output_csv; input source is untouched",
        code=_EXCEL_SUMMARY_CODE,
        test_code=_EXCEL_SUMMARY_TEST,
    ),
    "repo_status_briefing": _SampleTemplate(
        skill_id="repo_status_briefing",
        name="Repo Status Briefing",
        description="Read-only file count, extension breakdown, git branch, and large-file report.",
        triggers=(
            "repo status",
            "repository status briefing",
            "folder status summary",
        ),
        side_effect_class=SideEffectClass.READ,
        params_schema={
            "type": "object",
            "required": ["repo_dir"],
            "properties": {
                "repo_dir": {"type": "string"},
                "large_file_bytes": {"type": "integer", "default": 102400},
                "top_n": {"type": "integer", "default": 5},
                "ignore_dirs": {"type": "array", "items": {"type": "string"}},
            },
        },
        pre_condition="repo_dir exists and is readable",
        post_condition="read-only summary JSON returned with zero filesystem changes",
        rollback_hint="No rollback needed; strictly read-only inspection",
        code=_REPO_STATUS_CODE,
        test_code=_REPO_STATUS_TEST,
    ),
}


class UnsafeSkillPatternError(ValueError):
    """Raised by defense-in-depth static screening when obvious unsafe constructs appear."""


class SynthesizedSkillPackage(BaseModel):
    """Immutable synthesized skill bundle written into staging before sandbox validation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    manifest: SkillManifest
    code: str
    test_code: str
    output_dir: Path


def _call_name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        return f"{node.value.id}.{node.attr}"
    return None


def _screen_static_patterns(source: str, label: str) -> None:
    """Defense-in-depth static AST check ONLY — NOT a sandbox or security boundary."""
    try:
        tree = ast.parse(source, filename=label)
    except SyntaxError as exc:
        raise UnsafeSkillPatternError(f"syntax error in {label}: {exc}") from exc
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".", 1)[0]
                if root in _FORBIDDEN_IMPORTS:
                    raise UnsafeSkillPatternError(f"forbidden import {alias.name!r} in {label}")
        elif isinstance(node, ast.ImportFrom) and node.module:
            root = node.module.split(".", 1)[0]
            if root in _FORBIDDEN_IMPORTS:
                raise UnsafeSkillPatternError(f"forbidden import from {node.module!r} in {label}")
        elif isinstance(node, ast.Call):
            name = _call_name(node.func)
            if name in _FORBIDDEN_CALL_NAMES or name in _FORBIDDEN_ATTR_CALLS:
                raise UnsafeSkillPatternError(f"forbidden call {name!r} in {label}")
            for kw in node.keywords:
                if (
                    kw.arg == "shell"
                    and isinstance(kw.value, ast.Constant)
                    and kw.value.value is True
                ):
                    raise UnsafeSkillPatternError(f"forbidden shell=True in {label}")


def _write_bytes_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


class SkillSynthesizer:
    """Stage parameterized skill bundles and register them as DRAFT in SkillRegistry.

    Note: static checks in this module are defense-in-depth ONLY. Real execution
    isolation happens exclusively inside ``skill_forge.sandbox_runner``.
    """

    def __init__(
        self,
        staging_root: Path | str,
        registry: SkillRegistry | None = None,
    ) -> None:
        self._staging_root = Path(staging_root).resolve()
        self._staging_root.mkdir(parents=True, exist_ok=True)
        self._registry = registry

    def _resolve_output_dir(self, skill_id: str, version: int) -> Path:
        if not _SAFE_ID_RE.match(skill_id):
            raise ValueError(f"unsafe skill_id {skill_id!r}")
        if version < 1:
            raise ValueError("version must be >= 1")
        candidate = (self._staging_root / skill_id / f"v{version}").resolve()
        if not candidate.is_relative_to(self._staging_root):
            raise ValueError("staging output path escapes staging_root")
        return candidate

    def _stage_and_register(
        self,
        manifest: SkillManifest,
        output_dir: Path,
        code_bytes: bytes,
        test_bytes: bytes,
        parent_version: int | None,
    ) -> SkillManifest:
        manifest_bytes = manifest.model_dump_json(indent=2).encode("utf-8")
        _write_bytes_atomic(output_dir / "manifest.json", manifest_bytes)
        _write_bytes_atomic(output_dir / "skill.py", code_bytes)
        _write_bytes_atomic(output_dir / "test_skill.py", test_bytes)
        if self._registry is None:
            return manifest
        if parent_version is not None:
            return self._registry.propose_repair(manifest.skill_id, parent_version, manifest)
        return self._registry.register_draft(manifest)

    def synthesize(
        self,
        *,
        skill_id: str,
        version: int,
        name: str,
        description: str,
        triggers: tuple[str, ...],
        side_effect_class: SideEffectClass,
        code: str,
        test_code: str,
        params_schema: dict[str, Any],
        pre_condition: str,
        post_condition: str,
        rollback_hint: str,
        schema_fingerprint: str | None = None,
        egress_allowed: bool = False,
        parent_version: int | None = None,
    ) -> SynthesizedSkillPackage:
        """Screen statically, write manifest.json/skill.py/test_skill.py, and register DRAFT."""
        _screen_static_patterns(code, f"{skill_id}/skill.py")
        _screen_static_patterns(test_code, f"{skill_id}/test_skill.py")
        output_dir = self._resolve_output_dir(skill_id, version)
        code_bytes = code.encode("utf-8")
        test_bytes = test_code.encode("utf-8")
        fingerprint = schema_fingerprint or sha256_hex(canonical_json_bytes(params_schema))
        manifest = SkillManifest(
            skill_id=skill_id, version=version, name=name, description=description,
            triggers=triggers, side_effect_class=side_effect_class,
            egress_allowed=egress_allowed, code_sha256=sha256_hex(code_bytes),
            schema_fingerprint=fingerprint, params_schema=params_schema,
            pre_condition=pre_condition, post_condition=post_condition,
            rollback_hint=rollback_hint, status=SkillStatus.DRAFT,
            created_at=datetime.now(UTC).isoformat(),
        )
        registered = self._stage_and_register(
            manifest, output_dir, code_bytes, test_bytes, parent_version
        )
        return SynthesizedSkillPackage(
            manifest=registered, code=code, test_code=test_code, output_dir=output_dir
        )


def build_sample_skill_package(
    skill_name: str,
    *,
    staging_root: Path | str,
    registry: SkillRegistry | None = None,
    version: int = 1,
    schema_fingerprint: str | None = None,
    parent_version: int | None = None,
) -> SynthesizedSkillPackage:
    """Synthesize one of the 3 built-in zero-dependency sample skills into staging_root."""
    template = _SAMPLE_TEMPLATES.get(skill_name)
    if template is None:
        known = ", ".join(sorted(_SAMPLE_TEMPLATES))
        raise ValueError(f"unknown sample skill {skill_name!r}; expected one of: {known}")
    synthesizer = SkillSynthesizer(staging_root=staging_root, registry=registry)
    return synthesizer.synthesize(
        skill_id=template.skill_id,
        version=version,
        name=template.name,
        description=template.description,
        triggers=template.triggers,
        side_effect_class=template.side_effect_class,
        code=template.code,
        test_code=template.test_code,
        params_schema=template.params_schema,
        pre_condition=template.pre_condition,
        post_condition=template.post_condition,
        rollback_hint=template.rollback_hint,
        schema_fingerprint=schema_fingerprint,
        parent_version=parent_version,
    )
