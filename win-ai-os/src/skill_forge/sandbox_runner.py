"""Fail-closed isolated sandbox runner and container/VM command builders (Upgrade #9)."""

from __future__ import annotations

import hmac
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from enum import StrEnum
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape

from pydantic import BaseModel, ConfigDict, Field

from common.schemas import sha256_hex
from skill_forge.registry import SkillRegistry
from skill_forge.synthesizer import SynthesizedSkillPackage

_ENTRY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}\.py$")
_WINDOWS_DRIVE_RE = re.compile(r"^([A-Za-z]):[\\/](.*)$")


class SandboxProfile(StrEnum):
    """Supported sandbox isolation profiles (egress disabled by default)."""

    SUBPROCESS_ISOLATED = "subprocess_isolated"
    DOCKER_NONE = "docker_none"
    WSL2_BWRAP = "wsl2_bwrap"
    WINDOWS_SANDBOX = "windows_sandbox"


class SandboxValidationResult(BaseModel):
    """Immutable outcome produced by SandboxRunner.validate()."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ok: bool
    profile: SandboxProfile
    exit_code: int | None = None
    timed_out: bool = False
    digest_verified: bool = False
    code_sha256: str = ""
    stdout: str = ""
    stderr: str = ""
    duration_ms: float = Field(default=0.0, ge=0.0)
    reason: str = ""


def _validate_entrypoint(entrypoint: str) -> str:
    if not _ENTRY_RE.match(entrypoint):
        raise ValueError(f"unsafe sandbox entrypoint filename: {entrypoint!r}")
    return entrypoint


def _reject_unapproved_egress(egress_allowed: bool) -> None:
    if egress_allowed:
        raise ValueError("egress must remain disabled unless explicitly policy-allowlisted")


def _to_wsl_path(raw_path: Path | str) -> str:
    text = str(raw_path)
    match = _WINDOWS_DRIVE_RE.match(text)
    if match:
        drive = match.group(1).lower()
        rest = match.group(2).replace("\\", "/")
        return f"/mnt/{drive}/{rest}"
    return text.replace("\\", "/")


def build_docker_command(
    skill_dir: Path | str,
    *,
    image: str = "python:3.11-slim",
    entrypoint: str = "test_skill.py",
    memory_mb: int = 256,
    cpus: float = 1.0,
    pids_limit: int = 64,
    egress_allowed: bool = False,
    read_only_rootfs: bool = True,
) -> list[str]:
    """Build a hardened Docker invocation with --network=none, ro mount, and resource caps."""
    _reject_unapproved_egress(egress_allowed)
    safe_entry = _validate_entrypoint(entrypoint)
    if memory_mb < 64 or cpus <= 0 or pids_limit < 8:
        raise ValueError("docker resource limits below safe minimum")
    resolved_dir = str(Path(skill_dir).resolve())
    cmd = [
        "docker",
        "run",
        "--rm",
        "--network=none",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
    ]
    if read_only_rootfs:
        # Container-private ephemeral tmpfs mount (not host /tmp).
        cmd.extend(["--read-only", "--tmpfs", "/tmp:rw,noexec,nosuid,size=64m"])  # noqa: S108
    cmd.extend(
        [
            f"--memory={memory_mb}m",
            f"--cpus={cpus}",
            f"--pids-limit={pids_limit}",
            "-v",
            f"{resolved_dir}:/workspace:ro",
            "-w",
            "/workspace",
            image,
            "python",
            "-I",
            f"/workspace/{safe_entry}",
        ]
    )
    return cmd


def build_wsl_bwrap_command(
    skill_dir: Path | str,
    *,
    entrypoint: str = "test_skill.py",
    python_bin: str = "python3",
    memory_limit_kb: int = 262_144,
    egress_allowed: bool = False,
) -> list[str]:
    """Build a WSL2 bubblewrap command with --unshare-net, read-only bind, and prlimit caps."""
    _reject_unapproved_egress(egress_allowed)
    safe_entry = _validate_entrypoint(entrypoint)
    if memory_limit_kb < 65_536:
        raise ValueError("memory_limit_kb must be >= 65536")
    wsl_dir = _to_wsl_path(skill_dir)
    return [
        "wsl.exe", "--", "bwrap",
        "--unshare-all", "--unshare-net", "--die-with-parent", "--new-session",
        "--ro-bind", "/usr", "/usr",
        "--ro-bind", "/lib", "/lib",
        "--ro-bind", "/lib64", "/lib64",
        "--ro-bind", wsl_dir, "/workspace",
        "--tmpfs", "/tmp",  # noqa: S108 - namespace-private bwrap tmpfs
        "--proc", "/proc", "--dev", "/dev",
        "--chdir", "/workspace", "--",
        "prlimit", f"--as={memory_limit_kb * 1024}", "--nproc=32", "--",
        python_bin, "-I", f"/workspace/{safe_entry}",
    ]


def build_wsb_xml(
    skill_dir: Path | str,
    *,
    entrypoint: str = "test_skill.py",
    memory_mb: int = 1024,
    egress_allowed: bool = False,
) -> str:
    """Build a Windows Sandbox .wsb configuration disabling networking, vGPU, and writes."""
    _reject_unapproved_egress(egress_allowed)
    safe_entry = _validate_entrypoint(entrypoint)
    if memory_mb < 256:
        raise ValueError("memory_mb must be >= 256 for Windows Sandbox")
    host_folder = xml_escape(str(Path(skill_dir)))
    return "\n".join(
        [
            "<Configuration>",
            "  <VGpu>Disable</VGpu>",
            "  <Networking>Disable</Networking>",
            "  <AudioInput>Disable</AudioInput>",
            "  <VideoInput>Disable</VideoInput>",
            "  <ProtectedClient>Enable</ProtectedClient>",
            f"  <MemoryInMB>{memory_mb}</MemoryInMB>",
            "  <MappedFolders>",
            "    <MappedFolder>",
            f"      <HostFolder>{host_folder}</HostFolder>",
            r"      <SandboxFolder>C:\workspace</SandboxFolder>",
            "      <ReadOnly>true</ReadOnly>",
            "    </MappedFolder>",
            "  </MappedFolders>",
            "  <LogonCommand>",
            rf"    <Command>python -I C:\workspace\{safe_entry}</Command>",
            "  </LogonCommand>",
            "</Configuration>",
        ]
    )


def build_minimal_env(temp_dir: Path) -> dict[str, str]:
    """Return a scrubbed minimal environment passing zero user secrets or API keys."""
    env: dict[str, str] = {
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONNOUSERSITE": "1",
        "PYTHONUTF8": "1",
        "TEMP": str(temp_dir),
        "TMP": str(temp_dir),
    }
    system_root = os.environ.get("SYSTEMROOT")
    if system_root:
        env["SYSTEMROOT"] = system_root
    return env


def _read_capped_utf8(path: Path, max_bytes: int) -> str:
    if not path.is_file():
        return ""
    with path.open("rb") as handle:
        data = handle.read(max_bytes)
    return data.decode("utf-8", errors="replace")


def _elapsed_ms(started_ns: int) -> float:
    return round((time.perf_counter_ns() - started_ns) / 1_000_000.0, 3)


def _fail_result(
    profile: SandboxProfile,
    started_ns: int,
    reason: str,
    *,
    code_sha256: str = "",
    exit_code: int | None = None,
    timed_out: bool = False,
    stdout: str = "",
    stderr: str = "",
) -> SandboxValidationResult:
    return SandboxValidationResult(
        ok=False,
        profile=profile,
        exit_code=exit_code,
        timed_out=timed_out,
        digest_verified=False,
        code_sha256=code_sha256,
        stdout=stdout,
        stderr=stderr,
        duration_ms=_elapsed_ms(started_ns),
        reason=reason,
    )


class SandboxRunner:
    """Validate synthesized skill packages inside an isolated, scrubbed subprocess."""

    def __init__(
        self,
        registry: SkillRegistry | None = None,
        *,
        profile: SandboxProfile = SandboxProfile.SUBPROCESS_ISOLATED,
        python_executable: str | None = None,
        max_output_bytes: int = 16_384,
    ) -> None:
        if max_output_bytes < 64:
            raise ValueError("max_output_bytes must be >= 64")
        self._registry = registry
        self._profile = profile
        self._python = python_executable or sys.executable
        self._max_output_bytes = max_output_bytes

    def _run_subprocess(
        self,
        run_cwd: Path,
        test_file: Path,
        tmp_dir: Path,
        timeout_s: float,
    ) -> tuple[int | None, bool, str, str]:
        stdout_path = tmp_dir / "stdout.log"
        stderr_path = tmp_dir / "stderr.log"
        env = build_minimal_env(tmp_dir)
        cmd = [self._python, "-I", str(test_file)]
        with stdout_path.open("wb") as out_f, stderr_path.open("wb") as err_f:
            proc = subprocess.Popen(  # noqa: S603
                cmd,
                cwd=str(run_cwd),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=out_f,
                stderr=err_f,
                shell=False,
            )
            try:
                exit_code = proc.wait(timeout=timeout_s)
                timed_out = False
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5.0)
                exit_code = None
                timed_out = True
        return (
            exit_code,
            timed_out,
            _read_capped_utf8(stdout_path, self._max_output_bytes),
            _read_capped_utf8(stderr_path, self._max_output_bytes),
        )

    def _verify_digests(
        self,
        expected_sha: str,
        pre_sha: str,
        staged_skill: Path,
        run_skill: Path,
    ) -> tuple[bool, str]:
        if not staged_skill.is_file() or not run_skill.is_file():
            return False, ""
        staged_post = sha256_hex(staged_skill.read_bytes())
        run_post = sha256_hex(run_skill.read_bytes())
        ok = (
            hmac.compare_digest(pre_sha, expected_sha)
            and hmac.compare_digest(staged_post, expected_sha)
            and hmac.compare_digest(run_post, expected_sha)
        )
        return ok, staged_post

    def _finalize_result(
        self,
        pkg: SynthesizedSkillPackage,
        started_ns: int,
        *,
        exit_code: int | None,
        timed_out: bool,
        digest_ok: bool,
        post_sha: str,
        stdout: str,
        stderr: str,
    ) -> SandboxValidationResult:
        if timed_out:
            return _fail_result(
                self._profile, started_ns, "timeout",
                code_sha256=post_sha, timed_out=True, stdout=stdout, stderr=stderr,
            )
        if not digest_ok:
            return _fail_result(
                self._profile, started_ns, "digest_tampered",
                code_sha256=post_sha, exit_code=exit_code, stdout=stdout, stderr=stderr,
            )
        if exit_code != 0:
            return _fail_result(
                self._profile, started_ns, f"exit_code_{exit_code}",
                code_sha256=post_sha, exit_code=exit_code, stdout=stdout, stderr=stderr,
            )
        if self._registry is not None:
            self._registry.mark_sandbox_passed(
                pkg.manifest.skill_id, pkg.manifest.version,
                verified_sha256=post_sha, profile=self._profile.value,
            )
        return SandboxValidationResult(
            ok=True, profile=self._profile, exit_code=0, digest_verified=True,
            code_sha256=post_sha, stdout=stdout, stderr=stderr,
            duration_ms=_elapsed_ms(started_ns), reason="passed",
        )

    def _execute_in_workspace(
        self,
        pkg: SynthesizedSkillPackage,
        staged_skill: Path,
        staged_test: Path,
        pre_sha: str,
        workspace: Path,
        timeout_s: float,
        started_ns: int,
    ) -> SandboxValidationResult:
        run_cwd = workspace / "run"
        tmp_dir = workspace / "tmp"
        run_cwd.mkdir(parents=True, exist_ok=True)
        tmp_dir.mkdir(parents=True, exist_ok=True)
        run_skill = run_cwd / "skill.py"
        run_test = run_cwd / "test_skill.py"
        shutil.copy2(staged_skill, run_skill)
        shutil.copy2(staged_test, run_test)
        if not hmac.compare_digest(sha256_hex(run_skill.read_bytes()), pre_sha):
            return _fail_result(
                self._profile, started_ns, "copied_digest_mismatch", code_sha256=pre_sha
            )
        exit_code, timed_out, stdout, stderr = self._run_subprocess(
            run_cwd, run_test, tmp_dir, timeout_s
        )
        digest_ok, post_sha = self._verify_digests(
            pkg.manifest.code_sha256, pre_sha, staged_skill, run_skill
        )
        return self._finalize_result(
            pkg, started_ns, exit_code=exit_code, timed_out=timed_out,
            digest_ok=digest_ok, post_sha=post_sha, stdout=stdout, stderr=stderr,
        )

    def validate(
        self,
        pkg: SynthesizedSkillPackage,
        *,
        work_dir: Path | str | None = None,
        timeout_s: float = 15.0,
    ) -> SandboxValidationResult:
        """Execute test_skill.py isolated with scrubbed env and verify SHA-256 unchanged."""
        started_ns = time.perf_counter_ns()
        if timeout_s <= 0:
            raise ValueError("timeout_s must be > 0")
        if self._profile != SandboxProfile.SUBPROCESS_ISOLATED:
            return _fail_result(
                self._profile,
                started_ns,
                f"profile_{self._profile.value}_requires_external_runtime",
            )
        if pkg.manifest.egress_allowed:
            return _fail_result(self._profile, started_ns, "egress_not_allowed")
        staged_skill = pkg.output_dir / "skill.py"
        staged_test = pkg.output_dir / "test_skill.py"
        if not staged_skill.is_file() or not staged_test.is_file():
            return _fail_result(self._profile, started_ns, "missing_skill_or_test_file")
        pre_sha = sha256_hex(staged_skill.read_bytes())
        if not hmac.compare_digest(pre_sha, pkg.manifest.code_sha256):
            return _fail_result(
                self._profile, started_ns, "pre_run_digest_mismatch", code_sha256=pre_sha
            )
        if work_dir is not None:
            workspace = Path(work_dir).resolve()
            workspace.mkdir(parents=True, exist_ok=True)
            return self._execute_in_workspace(
                pkg, staged_skill, staged_test, pre_sha, workspace, timeout_s, started_ns
            )
        with tempfile.TemporaryDirectory(prefix="winai_sandbox_") as tmp_root:
            return self._execute_in_workspace(
                pkg, staged_skill, staged_test, pre_sha, Path(tmp_root), timeout_s, started_ns
            )
