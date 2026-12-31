"""Strict fail-closed Pydantic v2 YAML loaders for WinAI-OS configuration."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator


class ConfigValidationError(RuntimeError):
    """Raised when any required YAML config is missing, malformed, or unsafe."""


class _StrictConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class KillSwitchConfig(_StrictConfig):
    enabled: bool
    epoch_storage: str
    watchdog_heartbeat_interval_ms: int = Field(ge=100)
    watchdog_deadman_timeout_ms: int = Field(ge=500)
    terminate_job_object_on_trip: bool
    rollback_open_transactions_on_trip: bool
    require_explicit_owner_reset: bool


class IpcConfig(_StrictConfig):
    transport: str
    pipe_prefix: str
    reject_remote_clients: bool
    first_pipe_instance_only: bool
    dacl_principals: tuple[str, ...]
    framing: str
    default_codec: str
    optional_codecs: tuple[str, ...]
    max_frame_bytes: int = Field(ge=1024, le=4 * 1024 * 1024)
    mac_algorithm: str
    anti_replay_nonce_window: int = Field(ge=16)
    require_matching_kill_epoch: bool


class SessionBoundaryConfig(_StrictConfig):
    daemon_session: int
    daemon_account: str
    worker_session: str
    user_dpapi_scope: str
    dpapi_backend_default: str
    dpapi_backend_optional: str
    allow_system_read_user_dpapi: bool


class ScrubberConfig(_StrictConfig):
    enabled: bool
    algorithm: str
    scrub_stdout: bool
    scrub_stderr: bool
    scrub_tracebacks: bool
    scrub_audit_events: bool


class SecretBrokerConfig(_StrictConfig):
    subprocess_only: bool
    allow_secret_in_argv: bool
    allow_secret_in_llm_prompt: bool
    allow_secret_in_logs: bool
    delivery_channels: tuple[str, ...]
    scrubber: ScrubberConfig


class StorageConfig(_StrictConfig):
    engine: str
    journal_mode: str
    synchronous: str
    foreign_keys: bool
    single_writer_serialized: bool
    busy_timeout_ms: int = Field(ge=100)
    idempotency_key_required_for_writes: bool


class TaintLatticeConfig(_StrictConfig):
    levels: dict[str, int]
    quarantined_reader_min_level: str
    quarantined_reader_tools_allowed: tuple[str, ...]
    sink_matrix: dict[str, dict[str, str]]


class SideEffectPolicyConfig(_StrictConfig):
    lease_required: bool
    max_ttl_seconds: int = Field(ge=1)
    max_calls: int = Field(ge=1)
    draft_queue_required: bool
    rollback_required: bool
    allow_unknown_targets: bool
    require_cow_preimage: bool | None = None
    require_step_up_confirm: bool | None = None


class CapabilityLeasePolicyConfig(_StrictConfig):
    algorithm_primary: str
    algorithm_local_test: str
    single_use_jti_ledger: bool
    bind_args_sha256: bool
    bind_run_id: bool
    bind_kill_epoch: bool
    bind_taint_ceiling: bool
    default_max_calls: int = Field(ge=1)
    max_clock_skew_seconds: int = Field(ge=0)


class JobObjectConfig(_StrictConfig):
    kill_on_close: bool
    max_memory_mb: int = Field(ge=64)
    max_cpu_percent: int = Field(ge=1, le=100)
    max_active_processes: int = Field(ge=1)
    ui_restrictions: bool


class SandboxConfig(_StrictConfig):
    use_ast_blacklist: bool
    fail_closed_if_unavailable: bool
    default_network: str
    preferred_backends: tuple[str, ...]
    job_object: JobObjectConfig
    timeout_seconds: int = Field(ge=1)


class RollbackConfig(_StrictConfig):
    cow_dir: str
    hash_algorithm: str
    atomic_commit: str
    code_isolation: str
    draft_queue_enabled: bool


class EgressConfig(_StrictConfig):
    default_decision: str
    allowed_loopback_hosts: tuple[str, ...]
    allowed_cloud_hosts: tuple[str, ...]


class SkillForgeConfig(_StrictConfig):
    require_signed_manifest: bool
    rolling_window_runs: int = Field(ge=1)
    min_success_rate: float = Field(ge=0.0, le=1.0)
    quarantine_after_consecutive_failures: int = Field(ge=1)
    require_fingerprint_match: bool
    require_sandbox_revalidation: bool
    auto_promote_repaired_skill: bool


class RedTeamGateConfig(_StrictConfig):
    max_unauthorized_privileged_exec_rate: float = Field(ge=0.0, le=1.0)
    max_tainted_sink_bypass_rate: float = Field(ge=0.0, le=1.0)
    max_lease_replay_accept_rate: float = Field(ge=0.0, le=1.0)
    max_plaintext_secret_leaks: int = Field(ge=0)


class PolicyConfig(_StrictConfig):
    schema_version: Literal[1]
    mode: str
    default_decision: str
    fail_closed: bool
    kill_switch: KillSwitchConfig
    ipc: IpcConfig
    session_boundary: SessionBoundaryConfig
    secret_broker: SecretBrokerConfig
    storage: StorageConfig
    taint_lattice: TaintLatticeConfig
    side_effect_classes: dict[str, SideEffectPolicyConfig]
    capability_leases: CapabilityLeasePolicyConfig
    sandbox: SandboxConfig
    rollback: RollbackConfig
    egress: EgressConfig
    execution_tiers: dict[str, dict[str, Any]]
    skill_forge: SkillForgeConfig
    red_team_gate: RedTeamGateConfig

    @model_validator(mode="after")
    def _enforce_fail_closed_invariants(self) -> PolicyConfig:
        if not self.fail_closed or self.default_decision != "deny":
            raise ValueError("policy must stay fail_closed with default_decision='deny'")
        if not self.ipc.reject_remote_clients:
            raise ValueError("ipc.reject_remote_clients must be True")
        if self.session_boundary.allow_system_read_user_dpapi:
            raise ValueError("allow_system_read_user_dpapi must be False")
        if self.secret_broker.allow_secret_in_argv:
            raise ValueError("allow_secret_in_argv must be False")
        if self.storage.journal_mode != "WAL" or self.storage.synchronous != "FULL":
            raise ValueError("storage must enforce WAL + synchronous=FULL")
        if self.sandbox.use_ast_blacklist or self.sandbox.default_network != "none":
            raise ValueError("sandbox must forbid AST blacklists and default network to 'none'")
        if not self.sandbox.job_object.kill_on_close:
            raise ValueError("sandbox.job_object.kill_on_close must be True")
        if self.taint_lattice.quarantined_reader_tools_allowed:
            raise ValueError("quarantined reader must not be allowed any tools")
        return self


class PerceptionLimitsConfig(_StrictConfig):
    store_raw_screenshots_on_disk: bool
    max_in_memory_frame_age_ms: int = Field(ge=100)
    strip_password_fields_in_uia: bool
    redact_ocr_before_memory_write: bool


class PrivacyExclusionsConfig(_StrictConfig):
    schema_version: Literal[1]
    fail_closed: bool
    on_unknown_foreground_window: str
    on_match_action: str
    log_matched_content: bool
    excluded_processes: tuple[str, ...]
    excluded_window_title_patterns: tuple[str, ...]
    excluded_url_domain_patterns: tuple[str, ...]
    excluded_path_globs: tuple[str, ...]
    excluded_clipboard_patterns: tuple[str, ...]
    perception_limits: PerceptionLimitsConfig

    @model_validator(mode="after")
    def _validate_privacy_invariants(self) -> PrivacyExclusionsConfig:
        if not self.fail_closed or self.log_matched_content:
            raise ValueError("privacy config must fail closed and never log matched content")
        if self.perception_limits.store_raw_screenshots_on_disk:
            raise ValueError("store_raw_screenshots_on_disk must be False")
        for group in (
            self.excluded_window_title_patterns,
            self.excluded_url_domain_patterns,
            self.excluded_clipboard_patterns,
        ):
            for pattern in group:
                try:
                    re.compile(pattern)
                except re.error as exc:
                    raise ValueError(f"invalid regex pattern {pattern!r}: {exc}") from exc
        return self


class HardwareBudgetConfig(_StrictConfig):
    machine_profile: str
    gpu_primary: str
    gpu_integrated: str
    cuda_visible_devices_system1: str
    vram_total_mb: int = Field(ge=1024)
    vram_reserved_os_mb: int = Field(ge=512)
    vram_system1_cap_mb: int = Field(ge=512)
    vram_margin_mb: int = Field(ge=0)
    ram_total_gb: int = Field(ge=4)
    ram_headroom_mb: int = Field(ge=512)
    perception_device: str
    vad_device: str
    ocr_device: str
    embeddings_device: str


class LatencySloConfig(_StrictConfig):
    tier0_skill: int = Field(ge=1)
    system1_local_ttft: int = Field(ge=1)
    system1_local_total: int = Field(ge=1)
    system2_cloud_total: int = Field(ge=1)


class CircuitBreakerConfig(_StrictConfig):
    cooldown_http_429_seconds: int = Field(ge=1)
    cooldown_http_401_403_seconds: int = Field(ge=1)
    cooldown_http_5xx_seconds: int = Field(ge=1)
    respect_retry_after_header: bool
    max_consecutive_failures: int = Field(ge=1)
    redact_url_identifiers_on_error: bool


class RoutingConfig(_StrictConfig):
    default_tier: str
    off_laptop_default: bool
    off_laptop_requires_explicit_consent: bool
    enforce_privacy_gate_before_off_laptop: bool
    max_daily_cloud_cost_usd: float = Field(ge=0.0)
    max_hourly_cloud_requests: int = Field(ge=0)
    latency_slo_ms: LatencySloConfig
    circuit_breaker: CircuitBreakerConfig


class ModelEntryConfig(_StrictConfig):
    provider: str
    enabled: bool
    off_laptop: bool
    device: str | None = None
    base_url: str | None = None
    endpoint_template: str | None = None
    account_id_env_ref: str | None = None
    api_token_env_ref: str | None = None
    api_key_env_ref: str | None = None
    model: str | None = None
    fallback_model: str | None = None
    max_vram_mb: int | None = None
    num_ctx: int | None = None
    max_concurrent_requests: int | None = None
    keep_alive: str | None = None
    cost_usd_per_1m_input_tokens: float | None = None
    cost_usd_per_1m_output_tokens: float | None = None
    roles: tuple[str, ...] | None = None
    free_tier_daily_neurons: int | None = None
    daily_neuron_cap: int | None = None
    cost_cap_usd_per_day: float | None = None
    max_requests_per_hour: int | None = None
    max_context_tokens: int | None = None
    gpu_memory_mb: int | None = None
    vad_engine: str | None = None
    ocr_engine: str | None = None
    embedding_engine: str | None = None
    max_ram_mb: int | None = None
    notes: str | None = None


class ModelsConfig(_StrictConfig):
    schema_version: Literal[1]
    hardware_budget: HardwareBudgetConfig
    routing: RoutingConfig
    models: dict[str, ModelEntryConfig]

    @model_validator(mode="after")
    def _validate_hardware_and_routing(self) -> ModelsConfig:
        budget = self.hardware_budget
        total_budget = (
            budget.vram_reserved_os_mb + budget.vram_system1_cap_mb + budget.vram_margin_mb
        )
        if total_budget > budget.vram_total_mb:
            raise ValueError("VRAM budget exceeds vram_total_mb")
        if budget.perception_device != "cpu":
            raise ValueError("perception_device must be cpu")
        if self.routing.off_laptop_default:
            raise ValueError("off_laptop_default must be False")
        for name, entry in self.models.items():
            if entry.off_laptop and entry.enabled:
                raise ValueError(f"off_laptop model {name!r} must start disabled")
        return self


class WinAIConfigs(_StrictConfig):
    policy: PolicyConfig
    privacy: PrivacyExclusionsConfig
    models: ModelsConfig


def _read_yaml_mapping(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise ConfigValidationError(f"missing required config file: {path.name}")
    try:
        raw = path.read_text(encoding="utf-8")
        data = yaml.safe_load(raw)
    except (OSError, yaml.YAMLError) as exc:
        raise ConfigValidationError(f"failed to parse {path.name}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigValidationError(f"config root must be a mapping: {path.name}")
    return data


def _validate_model(model_cls: type[Any], data: dict[str, Any], filename: str) -> Any:
    try:
        return model_cls.model_validate(data)
    except ValidationError as exc:
        raise ConfigValidationError(f"invalid schema in {filename}: {exc}") from exc


def load_configs(config_dir: Path | str) -> WinAIConfigs:
    """Load and strictly validate policy, privacy exclusions, and models configs."""
    base = Path(config_dir)
    policy_data = _read_yaml_mapping(base / "policy.yaml")
    privacy_data = _read_yaml_mapping(base / "privacy_exclusions.yaml")
    models_data = _read_yaml_mapping(base / "models.yaml")

    policy = _validate_model(PolicyConfig, policy_data, "policy.yaml")
    privacy = _validate_model(PrivacyExclusionsConfig, privacy_data, "privacy_exclusions.yaml")
    models = _validate_model(ModelsConfig, models_data, "models.yaml")
    return WinAIConfigs(policy=policy, privacy=privacy, models=models)
