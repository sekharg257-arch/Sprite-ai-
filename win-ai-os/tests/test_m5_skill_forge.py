"""Milestone 5 Skill Forge verification tests (lifecycle, sandbox, drift loop, Tier-0 cache)."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from brain.system1_router import CachedSkillMatcher, System1Router
from common.config import load_configs
from common.schemas import SideEffectClass, sha256_hex
from skill_forge.registry import (
    PromotionError,
    SkillManifest,
    SkillNotFoundError,
    SkillRegistry,
    SkillRegistryError,
    SkillStatus,
)
from skill_forge.samples import SAMPLE_SKILL_NAMES, forge_sample_skills, run_packaged_skill
from skill_forge.sandbox_runner import (
    SandboxProfile,
    SandboxRunner,
    build_docker_command,
    build_wsb_xml,
    build_wsl_bwrap_command,
)
from skill_forge.synthesizer import (
    SkillSynthesizer,
    SynthesizedSkillPackage,
    UnsafeSkillPatternError,
    build_sample_skill_package,
)

ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "config"


def _load_router(registry: SkillRegistry) -> System1Router:
    configs = load_configs(CONFIG_DIR)
    matcher: CachedSkillMatcher = registry
    return System1Router(configs.models, skill_matcher=matcher)


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _synth_inline(
    synth: SkillSynthesizer,
    skill_id: str,
    test_code: str,
    *,
    code: str = "def run(p):\n    return {'ok': True}\n",
    egress_allowed: bool = False,
) -> SynthesizedSkillPackage:
    return synth.synthesize(
        skill_id=skill_id,
        version=1,
        name=skill_id.replace("_", " ").title(),
        description=f"Test skill {skill_id}",
        triggers=(skill_id.replace("_", " "),),
        side_effect_class=SideEffectClass.READ,
        code=code,
        test_code=test_code,
        params_schema={"type": "object"},
        pre_condition="none",
        post_condition="none",
        rollback_hint="none",
        egress_allowed=egress_allowed,
    )


def test_full_lifecycle_all_sample_skills_and_tier0_routing(tmp_path: Path) -> None:
    staging = tmp_path / "staging"
    with SkillRegistry(tmp_path / "registry.sqlite") as registry:
        sandbox = SandboxRunner(registry=registry)
        router = _load_router(registry)
        for name in SAMPLE_SKILL_NAMES:
            pkg = build_sample_skill_package(name, staging_root=staging, registry=registry)
            assert pkg.manifest.status == SkillStatus.DRAFT
            disk_sha = sha256_hex((pkg.output_dir / "skill.py").read_bytes())
            assert disk_sha == pkg.manifest.code_sha256
            with pytest.raises(PromotionError):
                registry.approve(name, 1, approved_by="owner")
            assert router.route(pkg.manifest.triggers[0]).route != "skill_cache"

            val = sandbox.validate(pkg, work_dir=tmp_path / f"sb_{name}")
            assert val.ok is True, f"{name} failed: {val.stderr}"
            assert val.digest_verified is True
            assert registry.get(name, 1).status == SkillStatus.SANDBOX_PASSED
            assert router.route(pkg.manifest.triggers[0]).route != "skill_cache"

            approved = registry.approve(
                name, 1, approved_by="owner", expected_sha256=val.code_sha256
            )
            assert approved.status == SkillStatus.APPROVED
            hit = router.route(f"Please {pkg.manifest.triggers[0]} for this folder")
            assert (hit.tier, hit.route, hit.model_id, hit.off_laptop) == (
                0, "skill_cache", name, False,
            )
            assert hit.latency_ms < 10.0


def test_sample_batch_file_organizer_and_rollback(tmp_path: Path) -> None:
    with SkillRegistry(tmp_path / "skills.db") as registry:
        forged = forge_sample_skills(tmp_path / "staging", registry, SandboxRunner(registry))
        assert set(forged) == set(SAMPLE_SKILL_NAMES)
        assert all(p.manifest.status == SkillStatus.APPROVED for p in forged.values())

        inbox = tmp_path / "inbox"
        inbox.mkdir()
        (inbox / "a.txt").write_text("hello", encoding="utf-8")
        (inbox / "b.csv").write_text("k,v\nx,1\n", encoding="utf-8")
        (inbox / "LICENSE").write_text("MIT", encoding="utf-8")
        before = {p.name: _sha256_file(p) for p in inbox.iterdir() if p.is_file()}

        org1 = run_packaged_skill(forged["batch_file_organizer"], {"target_dir": str(inbox)})
        assert org1["ok"] is True and len(org1["moved"]) == 3
        assert (inbox / "txt" / "a.txt").is_file()
        assert (inbox / "csv" / "b.csv").is_file()
        assert (inbox / "no_ext" / "LICENSE").is_file()
        assert (inbox / ".winai_undo_log.json").is_file()

        org2 = run_packaged_skill(forged["batch_file_organizer"], {"target_dir": str(inbox)})
        assert org2["moved"] == []

        rolled = run_packaged_skill(
            forged["batch_file_organizer"], {"target_dir": str(inbox), "rollback": True}
        )
        assert rolled["ok"] is True and len(rolled["restored"]) == 3
        assert not (inbox / ".winai_undo_log.json").exists()
        assert not (inbox / "txt").exists()
        assert {p.name: _sha256_file(p) for p in inbox.iterdir() if p.is_file()} == before


def test_sample_excel_summary_and_repo_briefing(tmp_path: Path) -> None:
    with SkillRegistry(tmp_path / "skills.db") as registry:
        forged = forge_sample_skills(tmp_path / "staging", registry, SandboxRunner(registry))
        csv_in = tmp_path / "metrics.csv"
        csv_in.write_text("name,qty,amount\np1,3,12.5\np2,7,27.5\n", encoding="utf-8")
        out_json = tmp_path / "summary.json"
        out_csv = tmp_path / "summary.csv"
        rep1 = run_packaged_skill(
            forged["excel_summary_report"],
            {"input_csv": str(csv_in), "output_json": str(out_json), "output_csv": str(out_csv)},
        )
        assert rep1["row_count"] == 2
        assert rep1["columns"]["qty"] == {
            "count": 2, "sum": 10.0, "avg": 5.0, "min": 3.0, "max": 7.0,
        }
        assert rep1["columns"]["amount"]["sum"] == 40.0
        assert json.loads(out_json.read_text(encoding="utf-8")) == rep1
        assert "amount,2,40.0,20.0,12.5,27.5" in out_csv.read_text(encoding="utf-8")
        rep2 = run_packaged_skill(
            forged["excel_summary_report"],
            {"input_csv": str(csv_in), "output_json": str(out_json), "output_csv": str(out_csv)},
        )
        assert rep2 == rep1

        repo = tmp_path / "demo_repo"
        (repo / ".git").mkdir(parents=True)
        (repo / ".git" / "HEAD").write_text("ref: refs/heads/feature/m5\n", encoding="utf-8")
        (repo / "main.py").write_text("x = 1\n", encoding="utf-8")
        (repo / "big.dat").write_bytes(b"z" * 4096)
        brief = run_packaged_skill(
            forged["repo_status_briefing"],
            {"repo_dir": str(repo), "large_file_bytes": 1024, "top_n": 2},
        )
        assert brief["git_branch"] == "feature/m5"
        assert brief["total_files"] == 2
        assert brief["large_files"] == [{"path": "big.dat", "bytes": 4096}]


def test_sandbox_fail_closed_on_failure_timeout_and_tamper(tmp_path: Path) -> None:
    with SkillRegistry() as registry:
        synth = SkillSynthesizer(tmp_path / "staging", registry=registry)
        sandbox = SandboxRunner(registry=registry, max_output_bytes=128)

        bad = _synth_inline(synth, "failing_skill", "print('x' * 500)\nraise AssertionError('x')\n")
        res_bad = sandbox.validate(bad)
        assert res_bad.ok is False and res_bad.exit_code == 1
        assert len(res_bad.stdout.encode("utf-8")) <= 128
        assert registry.get("failing_skill", 1).status == SkillStatus.DRAFT
        with pytest.raises(PromotionError):
            registry.approve("failing_skill", 1, approved_by="owner")

        slow = _synth_inline(synth, "slow_skill", "import time\ntime.sleep(5)\n")
        res_slow = sandbox.validate(slow, timeout_s=0.3)
        assert res_slow.ok is False and res_slow.timed_out is True and res_slow.reason == "timeout"

        pre = _synth_inline(synth, "tampered_pre", "assert True\n")
        (pre.output_dir / "skill.py").write_text("def run(p):\n    return {}\n", encoding="utf-8")
        res_pre = sandbox.validate(pre)
        assert not res_pre.ok and not res_pre.digest_verified
        assert res_pre.reason == "pre_run_digest_mismatch"

        mid = _synth_inline(
            synth,
            "tampered_mid",
            "from pathlib import Path\nPath('skill.py').write_text('mutated', encoding='utf-8')\n",
        )
        res_mid = sandbox.validate(mid)
        assert not res_mid.ok and not res_mid.digest_verified
        assert res_mid.reason == "digest_tampered"


def test_sandbox_scrubbed_env_egress_and_profile_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_SECRET_ENV", "CANARY_SECRET_TOKEN_9876")
    with SkillRegistry() as registry:
        synth = SkillSynthesizer(tmp_path / "staging", registry=registry)
        sandbox = SandboxRunner(registry=registry)

        env_check = _synth_inline(
            synth,
            "env_check",
            "import os\n"
            "assert 'FAKE_SECRET_ENV' not in os.environ\n"
            "assert all('CANARY_SECRET_TOKEN_9876' not in v for v in os.environ.values())\n",
        )
        assert sandbox.validate(env_check).ok is True

        docker_runner = SandboxRunner(registry=registry, profile=SandboxProfile.DOCKER_NONE)
        assert docker_runner.validate(env_check).ok is False

        egress_pkg = _synth_inline(synth, "egress_skill", "assert True\n", egress_allowed=True)
        res_egress = sandbox.validate(egress_pkg)
        assert res_egress.ok is False and res_egress.reason == "egress_not_allowed"

        (env_check.output_dir / "test_skill.py").unlink()
        assert sandbox.validate(env_check).reason == "missing_skill_or_test_file"


def test_drift_auto_quarantine_and_self_repair_loop(tmp_path: Path) -> None:
    staging = tmp_path / "staging"
    with SkillRegistry(tmp_path / "drift.db") as registry:
        sandbox = SandboxRunner(registry=registry)
        router = _load_router(registry)

        v1 = build_sample_skill_package(
            "batch_file_organizer", staging_root=staging, registry=registry
        )
        assert sandbox.validate(v1).ok is True
        registry.approve("batch_file_organizer", 1, approved_by="owner")
        assert router.route("organize files now").model_id == "batch_file_organizer"

        m1 = registry.record_outcome("batch_file_organizer", 1, ok=False, post_condition_ok=False)
        assert m1.status == SkillStatus.APPROVED and m1.consecutive_failures == 1

        m2 = registry.record_outcome("batch_file_organizer", 1, ok=True, post_condition_ok=False)
        assert m2.status == SkillStatus.QUARANTINED and m2.consecutive_failures == 2
        assert router.route("organize files now").route != "skill_cache"

        v2 = build_sample_skill_package(
            "batch_file_organizer", staging_root=staging, registry=registry,
            version=2, parent_version=1,
        )
        assert v2.manifest.status == SkillStatus.DRAFT
        assert sandbox.validate(v2).ok is True
        assert registry.get("batch_file_organizer", 2).status == SkillStatus.SANDBOX_PASSED
        assert router.route("organize files now").route != "skill_cache"

        assert registry.approve("batch_file_organizer", 2, approved_by="owner").status == (
            SkillStatus.APPROVED
        )
        assert router.route("organize files now").model_id == "batch_file_organizer"


def test_drift_rolling_rate_fingerprint_and_supersede(tmp_path: Path) -> None:
    staging = tmp_path / "staging"
    with SkillRegistry(tmp_path / "drift_extra.db") as registry:
        sandbox = SandboxRunner(registry=registry)
        v1 = build_sample_skill_package(
            "excel_summary_report", staging_root=staging, registry=registry
        )
        assert sandbox.validate(v1).ok is True
        registry.approve("excel_summary_report", 1, approved_by="owner")
        for ok_flag in (False, True, True, True):
            res = registry.record_outcome(
                "excel_summary_report", 1, ok=ok_flag, post_condition_ok=ok_flag
            )
            assert res.status == SkillStatus.APPROVED
        drifted = registry.record_outcome(
            "excel_summary_report", 1, ok=False, post_condition_ok=True
        )
        assert drifted.status == SkillStatus.QUARANTINED
        assert drifted.success_rate == pytest.approx(0.6)

        v2 = build_sample_skill_package(
            "excel_summary_report", staging_root=staging, registry=registry,
            version=2, parent_version=1,
        )
        assert sandbox.validate(v2).ok is True
        registry.approve("excel_summary_report", 2, approved_by="owner")
        v3 = build_sample_skill_package(
            "excel_summary_report", staging_root=staging, registry=registry,
            version=3, parent_version=2,
        )
        assert sandbox.validate(v3).ok is True
        registry.approve("excel_summary_report", 3, approved_by="owner")
        assert registry.get("excel_summary_report", 2).status == SkillStatus.SUPERSEDED
        assert registry.get_approved("excel_summary_report") == registry.get(
            "excel_summary_report", 3
        )

        st = build_sample_skill_package(
            "repo_status_briefing", staging_root=staging, registry=registry
        )
        assert sandbox.validate(st).ok is True
        registry.approve("repo_status_briefing", 1, approved_by="owner")
        fp = registry.record_outcome(
            "repo_status_briefing", 1, ok=True, post_condition_ok=True,
            current_fingerprint="drifted-schema-v99",
        )
        assert fp.status == SkillStatus.QUARANTINED
        assert registry.match("repo status briefing") is None


def test_isolation_command_and_wsb_builders(tmp_path: Path) -> None:
    docker_cmd = build_docker_command(tmp_path, memory_mb=512, cpus=1.5, pids_limit=32)
    assert "--network=none" in docker_cmd and "--read-only" in docker_cmd
    assert "--cap-drop=ALL" in docker_cmd and "--security-opt=no-new-privileges" in docker_cmd
    assert "--memory=512m" in docker_cmd and "--cpus=1.5" in docker_cmd
    assert "--pids-limit=32" in docker_cmd and "-I" in docker_cmd
    assert any(part.endswith(":/workspace:ro") for part in docker_cmd)

    bwrap_cmd = build_wsl_bwrap_command(r"C:\Temp\skill_pkg")
    assert "--unshare-net" in bwrap_cmd and "--unshare-all" in bwrap_cmd
    assert "--ro-bind" in bwrap_cmd and "/mnt/c/Temp/skill_pkg" in bwrap_cmd
    assert "prlimit" in bwrap_cmd and "-I" in bwrap_cmd

    wsb_xml = build_wsb_xml(tmp_path / "pkg&1", memory_mb=1024)
    root = ET.fromstring(wsb_xml)  # noqa: S314 - parses internally generated XML string
    assert root.findtext("Networking") == "Disable"
    assert root.findtext("VGpu") == "Disable"
    assert root.findtext("ProtectedClient") == "Enable"
    assert root.findtext("./MappedFolders/MappedFolder/ReadOnly") == "true"
    assert "python -I" in (root.findtext("./LogonCommand/Command") or "")

    for fn in (build_docker_command, build_wsl_bwrap_command, build_wsb_xml):
        with pytest.raises(ValueError, match="egress"):
            fn(tmp_path, egress_allowed=True)
    with pytest.raises(ValueError, match="entrypoint"):
        build_docker_command(tmp_path, entrypoint="../evil.py")


def test_registry_wal_mode_and_promotion_guards(tmp_path: Path) -> None:
    db_path = tmp_path / "wal_check.sqlite"
    with SkillRegistry(db_path) as registry:
        conn = sqlite3.connect(str(db_path))
        try:
            mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
            sync = conn.execute("PRAGMA synchronous;").fetchone()[0]
        finally:
            conn.close()
        assert str(mode).lower() == "wal" and int(sync) == 2

        bad_manifest = SkillManifest(
            skill_id="sneaky", version=1, name="Sneaky", description="Invalid status.",
            triggers=("sneaky",), side_effect_class=SideEffectClass.READ,
            code_sha256="a" * 64, schema_fingerprint="fp1", pre_condition="none",
            post_condition="none", rollback_hint="none", status=SkillStatus.APPROVED,
            created_at="2026-01-01T00:00:00+00:00",
        )
        with pytest.raises(PromotionError):
            registry.register_draft(bad_manifest)
        with pytest.raises(SkillNotFoundError):
            registry.get("missing_skill")

        pkg = build_sample_skill_package(
            "repo_status_briefing", staging_root=tmp_path / "staging", registry=registry
        )
        with pytest.raises(SkillRegistryError):
            registry.register_draft(pkg.manifest)
        assert SandboxRunner(registry=registry).validate(pkg).ok is True
        with pytest.raises(PromotionError):
            registry.approve("repo_status_briefing", 1, approved_by="   ")
        with pytest.raises(PromotionError):
            registry.approve(
                "repo_status_briefing", 1, approved_by="owner", expected_sha256="0" * 64
            )
        assert len(registry.events("repo_status_briefing")) >= 2


def test_synthesizer_static_screening_rejects_unsafe_patterns(tmp_path: Path) -> None:
    with SkillRegistry() as registry:
        synth = SkillSynthesizer(tmp_path / "staging", registry=registry)
        for bad_code in (
            "eval('1+1')\n",
            "exec('x=1')\n",
            "import ctypes\n",
            "import subprocess\nsubprocess.run(['echo'], shell=True)\n",
        ):
            with pytest.raises(UnsafeSkillPatternError):
                _synth_inline(synth, "unsafe_sample", "assert True\n", code=bad_code)
