"""License firewall enforcing AGPL / Elastic-2.0 isolation in core manifests."""
from __future__ import annotations

import json
import sys
from pathlib import Path

try:
    import tomllib
except ImportError:  # pragma: no cover
    import tomli as tomllib  # type: ignore

ROOT = Path(__file__).resolve().parent.parent

FORBIDDEN_CORE_PACKAGES = {
    "openviking",
    "openviking-server",
    "open-interpreter",  # Legacy Python AGPL fork — use Apache-2.0 Rust binary via WSL2/Docker
    "iii",
    "iii-engine",
    "agentmemory",
    "agentmemory-iii",
    "react-gitspider",
    "skydive",
}


def _extract_pkg_name(dep: str) -> str:
    for sep in (">=", "<=", "==", "!=", "~=", ">", "<", ";", "[", " "):
        if sep in dep:
            dep = dep.split(sep, 1)[0]
    return dep.strip().lower()


def audit_manifests(root: Path = ROOT) -> list[str]:
    violations: list[str] = []
    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        deps: list[str] = list(data.get("project", {}).get("dependencies", []))
        for group_deps in data.get("project", {}).get("optional-dependencies", {}).values():
            deps.extend(group_deps)
        for dep in deps:
            name = _extract_pkg_name(str(dep))
            if name in FORBIDDEN_CORE_PACKAGES:
                violations.append(f"pyproject.toml: forbidden core dependency '{name}' (must stay isolated sidecar)")

    pkg_json = root / "10_ui_hud" / "package.json"
    if pkg_json.is_file():
        pdata = json.loads(pkg_json.read_text(encoding="utf-8"))
        for section in ("dependencies", "devDependencies", "optionalDependencies"):
            for name in pdata.get(section, {}):
                if str(name).lower() in FORBIDDEN_CORE_PACKAGES:
                    violations.append(f"10_ui_hud/package.json ({section}): forbidden dependency '{name}'")
    return violations


def main() -> int:
    violations = audit_manifests(ROOT)
    if violations:
        for v in violations:
            print(f"[FAIL] {v}", file=sys.stderr)
        return 1
    print("[PASS] license_audit: core manifests clean (no AGPL/Elastic-2.0 direct deps)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
