from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sprite_core.models import ApprovalToken, RiskTier, ToolProposal
from sprite_core.policy import redact_secrets, verify_approval

_SKILL_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,48}$")
_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

FORBIDDEN_IMPORTS = frozenset(
    {
        "os",
        "sys",
        "subprocess",
        "shutil",
        "socket",
        "ctypes",
        "importlib",
        "pathlib",
        "urllib",
        "http",
        "requests",
        "httpx",
        "pickle",
        "marshal",
        "pty",
    }
)

FORBIDDEN_CALLS = frozenset(
    {
        "eval",
        "exec",
        "__import__",
        "compile",
        "open",
        "getattr",
        "setattr",
        "delattr",
        "globals",
        "locals",
        "breakpoint",
        "input",
    }
)


@dataclass(frozen=True)
class AuditReport:
    ok: bool
    violations: tuple[str, ...]


def _validate_skill_name(name: str) -> str:
    cleaned = name.strip().lower()
    if not _SKILL_NAME_RE.match(cleaned):
        raise ValueError(f"Invalid skill name {name!r}; must match ^[a-z0-9][a-z0-9_-]{{1,48}}$")
    return cleaned


def static_audit_python(source: str) -> AuditReport:
    """AST static gate blocking dynamic execution, OS/network imports, and secret leakage."""
    violations: list[str] = []
    if redact_secrets(source) != source:
        violations.append("plaintext_secret_detected")
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return AuditReport(ok=False, violations=(f"syntax_error: {exc.msg}",))

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".", 1)[0]
                if root in FORBIDDEN_IMPORTS:
                    violations.append(f"forbidden_import: {root}")
        elif isinstance(node, ast.ImportFrom):
            mod = (node.module or "").split(".", 1)[0]
            if mod in FORBIDDEN_IMPORTS:
                violations.append(f"forbidden_import: {mod}")
            if node.level > 0:
                violations.append("forbidden_relative_import")
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in FORBIDDEN_CALLS:
                violations.append(f"forbidden_call: {node.func.id}")
            elif isinstance(node.func, ast.Attribute) and node.func.attr in FORBIDDEN_CALLS:
                violations.append(f"forbidden_call: {node.func.attr}")
        elif isinstance(node, ast.Attribute) and node.attr.startswith("__") and node.attr.endswith("__"):
            violations.append(f"forbidden_dunder_access: {node.attr}")

    return AuditReport(ok=not violations, violations=tuple(sorted(set(violations))))


class SkillForgePipeline:
    """4-stage quarantined pipeline: stage -> static AST audit -> isolated check -> signed promote."""

    def __init__(self, staging_root: Path, custom_signed_root: Path) -> None:
        self.staging_root = staging_root
        self.custom_signed_root = custom_signed_root

    def stage_skill(self, skill_name: str, skill_md: str, helper_py: str | None = None) -> Path:
        name = _validate_skill_name(skill_name)
        safe_md = redact_secrets(skill_md)
        target = self.staging_root / name
        target.mkdir(parents=True, exist_ok=True)
        (target / "SKILL.md").write_text(safe_md, encoding="utf-8")
        if helper_py is not None:
            (target / "helper.py").write_text(helper_py, encoding="utf-8")
        return target

    def static_audit(self, skill_name: str) -> AuditReport:
        name = _validate_skill_name(skill_name)
        staged = self.staging_root / name
        md_path = staged / "SKILL.md"
        if not md_path.is_file():
            return AuditReport(ok=False, violations=("missing_skill_md",))
        violations: list[str] = []
        md_text = md_path.read_text(encoding="utf-8")
        if redact_secrets(md_text) != md_text:
            violations.append("plaintext_secret_in_skill_md")
        helper = staged / "helper.py"
        if helper.is_file():
            py_report = static_audit_python(helper.read_text(encoding="utf-8"))
            violations.extend(py_report.violations)
        return AuditReport(ok=not violations, violations=tuple(sorted(set(violations))))

    def sandbox_compile_check(self, skill_name: str, *, timeout_seconds: float = 5.0) -> dict[str, Any]:
        """Runs AST compile check in an isolated child interpreter (-I -S), never in-process."""
        audit = self.static_audit(skill_name)
        if not audit.ok:
            return {"ok": False, "stage": "static_audit", "violations": list(audit.violations)}
        helper = self.staging_root / _validate_skill_name(skill_name) / "helper.py"
        if not helper.is_file():
            return {"ok": True, "stage": "compile_check", "has_helper": False}
        script = "import ast, sys; ast.parse(open(sys.argv[1], encoding='utf-8').read())"
        proc = subprocess.run(  # noqa: S603
            [sys.executable, "-I", "-S", "-c", script, str(helper)],
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
            creationflags=_CREATE_NO_WINDOW,
        )
        return {
            "ok": proc.returncode == 0,
            "stage": "compile_check",
            "has_helper": True,
            "stderr": redact_secrets(proc.stderr),
        }

    def build_promotion_proposal(self, proposal_id: str, skill_name: str) -> ToolProposal:
        name = _validate_skill_name(skill_name)
        md_path = self.staging_root / name / "SKILL.md"
        digest = hashlib.sha256(md_path.read_text(encoding="utf-8").encode("utf-8")).hexdigest()
        return ToolProposal(
            proposal_id=proposal_id,
            tool_name="skill_forge_promote_signed",
            server_id="skill_forge",
            args={"skill_name": name, "sha256": digest},
            risk_tier=RiskTier.DESTRUCTIVE,
            summary=f"Sign and promote declarative skill '{name}' into custom_signed/",
            source_trust="user",
        )

    def promote_signed(
        self,
        skill_name: str,
        proposal: ToolProposal,
        token: ApprovalToken | None,
    ) -> dict[str, Any]:
        """Promotes SKILL.md only after static audit + Tier-3 HITL approval; never hot-loads Python."""
        audit = self.static_audit(skill_name)
        if not audit.ok:
            return {"ok": False, "reason": "static_audit_failed", "violations": list(audit.violations)}
        allowed, reason = verify_approval(proposal, token, require_voiceprint_for_tier3=True)
        if not allowed:
            return {"ok": False, "reason": reason}
        name = _validate_skill_name(skill_name)
        src_md = self.staging_root / name / "SKILL.md"
        content = src_md.read_text(encoding="utf-8")
        digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
        if proposal.args.get("sha256") != digest:
            return {"ok": False, "reason": "staged_content_changed_after_proposal"}

        self.custom_signed_root.mkdir(parents=True, exist_ok=True)
        dest_dir = self.custom_signed_root / name
        dest_dir.mkdir(parents=True, exist_ok=True)
        (dest_dir / "SKILL.md").write_text(content, encoding="utf-8")

        manifest_path = self.custom_signed_root / "manifest.json"
        manifest: dict[str, str] = {}
        if manifest_path.is_file():
            loaded = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                manifest = {str(k): str(v) for k, v in loaded.items()}
        manifest[name] = digest
        manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")
        return {"ok": True, "skill_name": name, "sha256": digest, "hot_loaded": False}
