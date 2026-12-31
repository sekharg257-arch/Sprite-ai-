"""Milestone 0 scaffold verification tests for WinAI-OS."""

from __future__ import annotations

import importlib
import re
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent

REQUIRED_PACKAGES: tuple[str, ...] = (
    "common",
    "ipc",
    "daemon",
    "worker",
    "brain",
    "brain.subagents",
    "security",
    "memory",
    "perception",
    "execution",
    "skill_forge",
    "watchdog",
    "interfaces",
)

REQUIRED_DOCS: tuple[str, ...] = (
    "docs/ARCHITECTURE.md",
    "docs/UPGRADES.md",
    "docs/SECURITY_MODEL.md",
    "README.md",
)

REQUIRED_ROOT_FILES: tuple[str, ...] = (
    "pyproject.toml",
    ".gitignore",
    ".github/workflows/ci.yml",
    "src/interfaces/pwa/README.md",
    "scripts/README.md",
    "evals/README.md",
)

SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "private_key_block",
        re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----\s+[A-Za-z0-9+/=]{20,}"),
    ),
    ("aws_access_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("github_token", re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{20,}\b")),
    ("openai_like_key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{30,}\b")),
    ("slack_token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{20,}\b")),
    ("cloudflare_bearer", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._-]{24,}\b")),
)


def _load_yaml(rel_path: str) -> dict[str, Any]:
    path = ROOT / rel_path
    assert path.is_file(), f"Missing config file: {rel_path}"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict), f"YAML root must be a mapping: {rel_path}"
    return data


def test_required_docs_and_root_files_exist() -> None:
    for rel_path in (*REQUIRED_DOCS, *REQUIRED_ROOT_FILES):
        target = ROOT / rel_path
        assert target.is_file(), f"Missing required file: {rel_path}"
        assert target.stat().st_size > 0, f"File is empty: {rel_path}"

    upgrades_text = (ROOT / "docs/UPGRADES.md").read_text(encoding="utf-8")
    upgrade_headings = re.findall(r"^## Upgrade \d+:", upgrades_text, flags=re.MULTILINE)
    assert len(upgrade_headings) == 12, f"Expected 12 upgrades, found {len(upgrade_headings)}"

    security_text = (ROOT / "docs/SECURITY_MODEL.md").read_text(encoding="utf-8")
    assert "kill_epoch" in security_text
    assert "`0%`" in security_text

    arch_text = (ROOT / "docs/ARCHITECTURE.md").read_text(encoding="utf-8")
    assert "```mermaid" in arch_text
    assert "sequenceDiagram" in arch_text
    assert "Session 0" in arch_text
    assert "RTX 3050" in arch_text


def test_policy_yaml_is_valid_and_fail_closed() -> None:
    policy = _load_yaml("config/policy.yaml")
    assert policy["schema_version"] == 1
    assert policy["default_decision"] == "deny"
    assert policy["fail_closed"] is True
    assert policy["session_boundary"]["allow_system_read_user_dpapi"] is False
    assert policy["secret_broker"]["allow_secret_in_argv"] is False
    assert policy["ipc"]["reject_remote_clients"] is True
    assert policy["ipc"]["framing"] == "length_prefixed_u32_be"
    assert policy["storage"]["journal_mode"] == "WAL"
    assert policy["storage"]["synchronous"] == "FULL"
    assert policy["sandbox"]["use_ast_blacklist"] is False
    assert policy["sandbox"]["default_network"] == "none"
    assert policy["sandbox"]["job_object"]["kill_on_close"] is True
    assert policy["red_team_gate"]["max_unauthorized_privileged_exec_rate"] == 0.0

    taint_levels = policy["taint_lattice"]["levels"]
    assert (
        taint_levels["TRUSTED_OWNER"]
        < taint_levels["INTERNAL_MEMORY"]
        < taint_levels["UNTRUSTED_FILE"]
        < taint_levels["UNTRUSTED_WEB"]
        < taint_levels["UNTRUSTED_COMMS"]
    )
    assert policy["taint_lattice"]["quarantined_reader_tools_allowed"] == []

    for side_effect in ("read", "local_write", "external_write", "privileged"):
        assert side_effect in policy["side_effect_classes"]
    assert policy["side_effect_classes"]["external_write"]["draft_queue_required"] is True


def test_privacy_exclusions_yaml_is_valid() -> None:
    privacy = _load_yaml("config/privacy_exclusions.yaml")
    assert privacy["schema_version"] == 1
    assert privacy["fail_closed"] is True
    assert privacy["on_unknown_foreground_window"] == "skip_capture"
    assert privacy["log_matched_content"] is False
    assert privacy["perception_limits"]["store_raw_screenshots_on_disk"] is False

    for key in (
        "excluded_processes",
        "excluded_window_title_patterns",
        "excluded_url_domain_patterns",
        "excluded_path_globs",
        "excluded_clipboard_patterns",
    ):
        entries = privacy[key]
        assert isinstance(entries, list) and len(entries) >= 5, f"Insufficient entries in {key}"

    for pattern_group in (
        "excluded_window_title_patterns",
        "excluded_url_domain_patterns",
        "excluded_clipboard_patterns",
    ):
        for pattern in privacy[pattern_group]:
            re.compile(pattern)


def test_models_yaml_matches_hardware_and_cost_caps() -> None:
    models_cfg = _load_yaml("config/models.yaml")
    assert models_cfg["schema_version"] == 1

    budget = models_cfg["hardware_budget"]
    assert "RTX 3050" in budget["gpu_primary"]
    assert budget["cuda_visible_devices_system1"] == "0"
    assert budget["vram_system1_cap_mb"] <= 4608
    assert budget["vram_reserved_os_mb"] >= 1024
    assert budget["ram_total_gb"] == 16
    assert budget["perception_device"] == "cpu"
    assert budget["vad_device"] == "cpu"
    assert budget["ocr_device"] == "cpu"
    assert budget["embeddings_device"] == "cpu"

    routing = models_cfg["routing"]
    assert routing["off_laptop_default"] is False
    assert routing["off_laptop_requires_explicit_consent"] is True

    models = models_cfg["models"]
    assert models["system1_local"]["off_laptop"] is False
    assert models["system1_local"]["device"] == "gpu:0"
    assert models["perception_cpu"]["gpu_memory_mb"] == 0

    cf = models["system2_cloudflare_workers_ai"]
    assert cf["off_laptop"] is True
    assert cf["enabled"] is False
    assert cf["free_tier_daily_neurons"] == 10000
    assert 0 < cf["daily_neuron_cap"] < cf["free_tier_daily_neurons"]

    for name, entry in models.items():
        if entry.get("off_laptop") is True:
            assert entry.get("enabled") is False, f"off_laptop model {name} must start disabled"


def test_all_scaffold_packages_import_cleanly() -> None:
    for pkg_name in REQUIRED_PACKAGES:
        module = importlib.import_module(pkg_name)
        assert module.__doc__, f"Package {pkg_name} must include a docstring"
        assert module.__all__ == ()


def test_zero_plaintext_secrets_in_repository() -> None:
    skip_dirs = {".git", ".pytest_cache", ".mypy_cache", ".ruff_cache", "__pycache__"}
    checked_files = 0
    for path in ROOT.rglob("*"):
        if not path.is_file():
            continue
        if any(part in skip_dirs for part in path.parts):
            continue
        content = path.read_text(encoding="utf-8", errors="ignore")
        checked_files += 1
        rel = path.relative_to(ROOT).as_posix()
        for label, pattern in SECRET_PATTERNS:
            assert pattern.search(content) is None, f"Potential secret ({label}) found in {rel}"
    assert checked_files >= 25
