"""End-to-end forging and isolated subprocess execution for the 3 built-in sample skills."""

from __future__ import annotations

import hmac
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from common.schemas import sha256_hex
from skill_forge.registry import SkillRegistry
from skill_forge.sandbox_runner import SandboxRunner, build_minimal_env
from skill_forge.synthesizer import SynthesizedSkillPackage, build_sample_skill_package

SAMPLE_SKILL_NAMES: tuple[str, ...] = (
    "batch_file_organizer",
    "excel_summary_report",
    "repo_status_briefing",
)


def forge_sample_skills(
    staging_root: Path | str,
    registry: SkillRegistry,
    sandbox: SandboxRunner,
    *,
    approved_by: str = "owner",
) -> dict[str, SynthesizedSkillPackage]:
    """Synthesize, sandbox-validate, and approve all 3 built-in sample skills."""
    forged: dict[str, SynthesizedSkillPackage] = {}
    for skill_name in SAMPLE_SKILL_NAMES:
        pkg = build_sample_skill_package(
            skill_name,
            staging_root=staging_root,
            registry=registry,
        )
        result = sandbox.validate(pkg)
        if not result.ok:
            raise RuntimeError(
                f"sample skill {skill_name!r} failed sandbox validation: {result.reason}"
            )
        approved_manifest = registry.approve(
            pkg.manifest.skill_id,
            pkg.manifest.version,
            approved_by=approved_by,
            expected_sha256=result.code_sha256,
        )
        forged[approved_manifest.skill_id] = pkg.model_copy(
            update={"manifest": approved_manifest}
        )
    return forged


def run_packaged_skill(
    pkg: SynthesizedSkillPackage,
    params: dict[str, Any],
    *,
    timeout_s: float = 15.0,
    python_executable: str | None = None,
) -> dict[str, Any]:
    """Execute a verified skill.py out-of-process with JSON stdin and scrubbed environment."""
    skill_path = pkg.output_dir / "skill.py"
    if not skill_path.is_file():
        raise FileNotFoundError(f"skill module missing: {skill_path}")
    actual_sha = sha256_hex(skill_path.read_bytes())
    if not hmac.compare_digest(actual_sha, pkg.manifest.code_sha256):
        raise RuntimeError(f"SHA-256 mismatch for {pkg.manifest.skill_id}@v{pkg.manifest.version}")
    python_bin = python_executable or sys.executable
    with tempfile.TemporaryDirectory(prefix="winai_skill_run_") as tmp_dir:
        tmp_path = Path(tmp_dir)
        completed = subprocess.run(  # noqa: S603
            [python_bin, "-I", str(skill_path)],
            input=json.dumps(params, sort_keys=True),
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=build_minimal_env(tmp_path),
            cwd=str(tmp_path),
            timeout=timeout_s,
            shell=False,
            check=False,
        )
    if completed.returncode != 0:
        raise RuntimeError(
            f"skill {pkg.manifest.skill_id} failed (rc={completed.returncode}): "
            f"{completed.stderr.strip()}"
        )
    payload = json.loads(completed.stdout)
    if not isinstance(payload, dict):
        raise RuntimeError(f"skill {pkg.manifest.skill_id} returned non-object JSON")
    return payload
