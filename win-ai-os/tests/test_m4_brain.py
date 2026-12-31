"""Tests for Milestone 4 Dual-Loop Brain, LoopGuard, DAG planner, and sub-agent roles."""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from brain.loop_guard import (
    BudgetConfig,
    CircuitBreakerOpenError,
    LoopGuard,
    LoopGuardError,
)
from brain.subagents.roles import SubAgentRegistry, SubAgentRole
from brain.system1_router import System1Router
from brain.system2_planner import (
    DagCycleError,
    DagError,
    DagNode,
    DagNodeStatus,
    DagPlan,
    System2Planner,
)
from common.config import ModelsConfig, load_configs
from common.schemas import SideEffectClass, TaintLevel
from watchdog.supervisor import KillSwitchEpoch

_CONFIG_DIR = Path(__file__).resolve().parents[1] / "config"


class _FakeClock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class _StubSkillMatcher:
    def __init__(self, mapping: dict[str, str]) -> None:
        self._mapping = mapping

    def match(self, goal: str, *, context: Mapping[str, Any] | None = None) -> str | None:
        del context
        return self._mapping.get(goal.lower())


def _load_models() -> ModelsConfig:
    return load_configs(_CONFIG_DIR).models


def _enable_cloudflare_for_test(base: ModelsConfig) -> ModelsConfig:
    cf = base.models["system2_cloudflare_workers_ai"].model_copy(update={"enabled": True})
    updated_models = dict(base.models)
    updated_models["system2_cloudflare_workers_ai"] = cf
    return ModelsConfig.model_construct(
        schema_version=base.schema_version,
        hardware_budget=base.hardware_budget,
        routing=base.routing,
        models=updated_models,
    )


def test_loop_guard_detects_stuck_repeats() -> None:
    guard = LoopGuard(BudgetConfig(max_same_state=3, max_oscillation_cycles=2))
    guard.check_state({"step": "click_ok"})
    guard.check_state({"step": "click_ok"})
    with pytest.raises(LoopGuardError, match="stuck loop"):
        guard.check_state({"step": "click_ok"})


def test_loop_guard_detects_abab_oscillation() -> None:
    guard = LoopGuard(BudgetConfig(max_same_state=5, max_oscillation_cycles=2))
    guard.check_state({"state": "A"})
    guard.check_state({"state": "B"})
    guard.check_state({"state": "A"})
    with pytest.raises(LoopGuardError, match="oscillation cycle"):
        guard.check_state({"state": "B"})


def test_loop_guard_budget_and_retry_circuit_breakers() -> None:
    clock = _FakeClock()
    day = ["2026-12-31"]
    cfg = BudgetConfig(
        max_total_tokens=100,
        max_daily_cost_usd=0.25,
        max_daily_neurons=9000,
        max_retries=2,
        max_wall_clock_seconds=10.0,
    )
    guard = LoopGuard(cfg, clock=clock, day_provider=lambda: day[0])

    guard.record_tokens(80)
    with pytest.raises(CircuitBreakerOpenError, match="token budget"):
        guard.record_tokens(25)

    guard.record_cost(0.20)
    assert not guard.can_afford_cost(0.10)
    with pytest.raises(CircuitBreakerOpenError, match="daily cost"):
        guard.record_cost(0.06)

    guard.record_neurons(9000)
    assert not guard.can_afford_neurons(100)
    assert not guard.can_afford_neurons(0)
    with pytest.raises(CircuitBreakerOpenError, match="neuron cap"):
        guard.record_neurons(1)

    day[0] = "2027-01-01"
    assert guard.daily_cost_usd == 0.0
    assert guard.daily_neurons == 0
    assert guard.can_afford_neurons(500)

    assert guard.record_retry("node-a") == 1
    assert guard.record_retry("node-a") == 2
    with pytest.raises(CircuitBreakerOpenError, match="retry limit"):
        guard.record_retry("node-a")

    clock.advance(11.0)
    with pytest.raises(CircuitBreakerOpenError, match="wall-clock"):
        guard.check_wall_clock()


def test_loop_guard_rate_limit_cooldown() -> None:
    clock = _FakeClock()
    guard = LoopGuard(clock=clock)
    assert not guard.is_cooling("cloudflare_workers_ai")

    guard.record_rate_limit("cloudflare_workers_ai", retry_after_s=60.0)
    assert guard.is_cooling("cloudflare_workers_ai")
    assert guard.remaining_cooldown("cloudflare_workers_ai") == pytest.approx(60.0)

    clock.advance(59.0)
    assert guard.is_cooling("cloudflare_workers_ai")
    clock.advance(2.0)
    assert not guard.is_cooling("cloudflare_workers_ai")
    assert guard.remaining_cooldown("cloudflare_workers_ai") == 0.0


def test_router_tier0_skill_and_fast_local_triage() -> None:
    matcher = _StubSkillMatcher({"open daily report": "skill.daily_report"})
    router = System1Router(_load_models(), skill_matcher=matcher)

    cached = router.route("Open daily report")
    assert cached.tier == 0
    assert cached.route == "skill_cache"
    assert cached.model_id == "skill.daily_report"
    assert cached.off_laptop is False
    assert cached.latency_ms < 200.0

    excel = router.route("Summarize Excel workbook")
    assert excel.tier == 2
    assert excel.route == "system1_local"
    assert excel.off_laptop is False
    assert excel.latency_ms < 200.0

    browser = router.route("Read active browser tab")
    assert browser.tier == 4
    assert browser.route == "system1_local"

    empty = router.route("   ")
    assert empty.route == "refuse"


def test_router_never_routes_off_laptop_by_default() -> None:
    complex_goal = "Architect a multi-step migration plan and then compare benchmarks"
    default_router = System1Router(_load_models())

    no_consent = default_router.route(complex_goal)
    assert no_consent.route == "system1_local"
    assert no_consent.off_laptop is False

    even_with_consent = default_router.route(
        complex_goal, off_laptop_consent=True, privacy_cleared=True
    )
    assert even_with_consent.route == "system1_local"
    assert even_with_consent.off_laptop is False
    assert "system2_disabled" in even_with_consent.reason


def test_router_respects_consent_privacy_429_and_neuron_budget() -> None:
    clock = _FakeClock()
    guard = LoopGuard(BudgetConfig(max_daily_neurons=9000), clock=clock)
    router = System1Router(_enable_cloudflare_for_test(_load_models()), loop_guard=guard)
    complex_goal = "Orchestrate a comprehensive refactor and then validate all modules"

    no_consent = router.route(complex_goal)
    assert no_consent.route == "system1_local"
    assert no_consent.off_laptop is False
    assert "consent_required" in no_consent.reason

    no_privacy = router.route(complex_goal, off_laptop_consent=True, privacy_cleared=False)
    assert no_privacy.route == "system1_local"
    assert "privacy_gate_blocked" in no_privacy.reason

    allowed = router.route(complex_goal, off_laptop_consent=True, privacy_cleared=True)
    assert allowed.route == "system2_frontier"
    assert allowed.off_laptop is True
    assert allowed.provider == "cloudflare_workers_ai"

    router.record_provider_error("cloudflare_workers_ai", 429, retry_after_s=60.0)
    cooling = router.route(complex_goal, off_laptop_consent=True, privacy_cleared=True)
    assert cooling.route == "system1_local"
    assert "system2_cooling" in cooling.reason

    clock.advance(61.0)
    guard.record_neurons(8950)
    budget_low = router.route(
        complex_goal, off_laptop_consent=True, privacy_cleared=True, estimated_neurons=200
    )
    assert budget_low.route == "system1_local"
    assert "budget_exhausted" in budget_low.reason


def test_dag_plan_rejects_cycles_and_self_loops() -> None:
    with pytest.raises(DagCycleError, match="self-dependency"):
        DagPlan(
            run_id="r-self",
            goal="self loop",
            nodes=(DagNode(node_id="a", action="noop", depends_on=("a",)),),
        )

    with pytest.raises(DagCycleError, match="cycle detected"):
        DagPlan(
            run_id="r-cycle",
            goal="two-node cycle",
            nodes=(
                DagNode(node_id="a", action="step", depends_on=("b",)),
                DagNode(node_id="b", action="step", depends_on=("a",)),
            ),
        )

    with pytest.raises(DagCycleError, match="unknown node"):
        DagPlan(
            run_id="r-dangling",
            goal="missing dep",
            nodes=(DagNode(node_id="a", action="step", depends_on=("missing",)),),
        )


def test_dag_parallel_waves_respect_max_parallelism(tmp_path: Path) -> None:
    db_path = tmp_path / "dag.sqlite3"
    active = 0
    max_seen = 0
    order: list[str] = []

    async def executor(node: DagNode, upstream: Mapping[str, Any]) -> dict[str, Any]:
        nonlocal active, max_seen
        active += 1
        max_seen = max(max_seen, active)
        try:
            await asyncio.sleep(0.03)
            order.append(node.node_id)
            return {"node": node.node_id, "deps": sorted(upstream)}
        finally:
            active -= 1

    plan = DagPlan(
        run_id="r-wave",
        goal="parallel fanout",
        nodes=(
            DagNode(node_id="a", action="read"),
            DagNode(node_id="b", action="read"),
            DagNode(node_id="c", action="read"),
            DagNode(node_id="join", action="combine", depends_on=("a", "b", "c")),
        ),
    )

    with System2Planner(db_path, max_parallelism=2) as planner:
        result = asyncio.run(planner.run(plan, executor))

    assert result.status == "done"
    assert max_seen == 2
    assert order[-1] == "join"

    with sqlite3.connect(str(db_path)) as conn:
        mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
    assert str(mode).lower() == "wal"


def _external_write_plan(run_id: str, node_id: str, *, with_downstream: bool) -> DagPlan:
    send = DagNode(
        node_id=node_id,
        role="comms",
        action="send",
        side_effect_class=SideEffectClass.EXTERNAL_WRITE,
        idempotency_key="idem-email-001",
    )
    nodes: tuple[DagNode, ...] = (
        (send, DagNode(node_id="log_result", action="log", depends_on=(node_id,)))
        if with_downstream
        else (send,)
    )
    return DagPlan(run_id=run_id, goal="send email idempotently", nodes=nodes)


def test_dag_deterministic_replay_prevents_double_external_write(tmp_path: Path) -> None:
    db_path = tmp_path / "replay.sqlite3"
    calls: list[str] = []
    plan = _external_write_plan("r-replay", "send_email", with_downstream=True)

    async def first_exec(node: DagNode, upstream: Mapping[str, Any]) -> dict[str, Any]:
        del upstream
        calls.append(node.node_id)
        if node.node_id == "send_email":
            return {"sent": True, "msg_id": "m-001"}
        raise RuntimeError("transient downstream failure")

    async def second_exec(node: DagNode, upstream: Mapping[str, Any]) -> dict[str, Any]:
        calls.append(node.node_id)
        return {"logged": upstream["send_email"]}

    with System2Planner(db_path) as planner:
        first = asyncio.run(planner.run(plan, first_exec))
        assert first.status == "failed"
        assert first.records["send_email"].status is DagNodeStatus.DONE
        assert len(first.records["send_email"].pre_state_hash) == 64
        assert len(first.records["send_email"].post_state_hash) == 64

        replayed = asyncio.run(planner.run(plan, second_exec))
        assert replayed.status == "done"
        assert "send_email" in replayed.skipped_node_ids
        assert calls == ["send_email", "log_result", "log_result"]
        assert replayed.records["log_result"].output == {
            "logged": {"sent": True, "msg_id": "m-001"}
        }


def test_dag_cross_run_idempotency_key_deduplicates_external_write(tmp_path: Path) -> None:
    db_path = tmp_path / "cross_run.sqlite3"
    calls: list[str] = []

    async def exec_send(node: DagNode, upstream: Mapping[str, Any]) -> dict[str, Any]:
        del upstream
        calls.append(node.node_id)
        return {"sent": True, "msg_id": "m-001"}

    with System2Planner(db_path) as planner:
        first = asyncio.run(
            planner.run(_external_write_plan("r-1", "send_a", with_downstream=False), exec_send)
        )
        second = asyncio.run(
            planner.run(_external_write_plan("r-2", "send_b", with_downstream=False), exec_send)
        )

    assert first.status == "done"
    assert second.status == "done"
    assert second.records["send_b"].status is DagNodeStatus.SKIPPED
    assert "send_b" in second.skipped_node_ids
    assert calls == ["send_a"]


def test_dag_pause_waiting_approval_and_resume(tmp_path: Path) -> None:
    db_path = tmp_path / "approval.sqlite3"
    executed: list[str] = []

    async def executor(node: DagNode, upstream: Mapping[str, Any]) -> dict[str, Any]:
        executed.append(node.node_id)
        return {"ok": True, "upstream": dict(upstream)}

    plan = DagPlan(
        run_id="r-approve",
        goal="draft then send with approval",
        nodes=(
            DagNode(node_id="prepare", action="draft"),
            DagNode(
                node_id="dispatch",
                role="comms",
                action="send",
                depends_on=("prepare",),
                side_effect_class=SideEffectClass.EXTERNAL_WRITE,
                requires_approval=True,
            ),
            DagNode(node_id="confirm", action="verify", depends_on=("dispatch",)),
        ),
    )

    with System2Planner(db_path) as planner:
        paused = asyncio.run(planner.run(plan, executor))
        assert paused.status == "waiting_approval"
        assert paused.waiting_node_ids == ("dispatch",)
        assert executed == ["prepare"]
        assert paused.records["confirm"].status is DagNodeStatus.PENDING

        with pytest.raises(DagError, match="not in WAITING_APPROVAL"):
            asyncio.run(planner.approve_and_resume("r-approve", "prepare", executor))

        resumed = asyncio.run(planner.approve_and_resume("r-approve", "dispatch", executor))
        assert resumed.status == "done"
        assert executed == ["prepare", "dispatch", "confirm"]
        assert "prepare" in resumed.skipped_node_ids


def test_dag_aborts_immediately_on_kill_epoch_bump(tmp_path: Path) -> None:
    kill_switch = KillSwitchEpoch(state_file=tmp_path / "kill.json")
    db_path = tmp_path / "kill.sqlite3"
    executed: list[str] = []

    async def executor(node: DagNode, upstream: Mapping[str, Any]) -> dict[str, Any]:
        del upstream
        executed.append(node.node_id)
        if node.node_id == "step1":
            kill_switch.bump("emergency stop", triggered_by="owner")
        return {"step": node.node_id}

    plan = DagPlan(
        run_id="r-kill",
        goal="abort mid-flight",
        nodes=(
            DagNode(node_id="step1", action="run"),
            DagNode(node_id="step2", action="run", depends_on=("step1",)),
        ),
    )

    with System2Planner(db_path, kill_switch=kill_switch) as planner:
        result = asyncio.run(planner.run(plan, executor))

    assert result.status == "cancelled"
    assert executed == ["step1"]
    assert result.records["step2"].status is DagNodeStatus.CANCELLED
    assert result.kill_epoch == 1


def test_subagent_registry_six_roles_and_least_privilege() -> None:
    registry = SubAgentRegistry()
    specs = registry.list_specs()
    assert len(specs) == 6
    assert {spec.role for spec in specs} == set(SubAgentRole)

    assert registry.can_use_tool("os", "tier1.ps7_run")
    assert not registry.can_use_tool("os", "tier2.outlook_draft")
    assert not registry.can_use_tool("os", "tier4.cdp_read_ax")

    assert registry.can_use_tool("browser", "tier4.cdp_read_ax")
    assert not registry.can_use_tool("browser", "tier1.ps7_run")
    assert not registry.can_use_tool("browser", "tier5.vision_ground")
    assert registry.get("browser").default_taint_floor is TaintLevel.UNTRUSTED_WEB

    assert registry.can_use_tool("office_com", "tier2.excel_summary")
    assert not registry.can_use_tool("office_com", "tier2.outlook_draft")
    assert not registry.can_use_tool("office_com", "tier1.ps7_run")

    assert registry.can_use_tool("comms", "tier2.outlook_draft")
    assert not registry.can_use_tool("comms", "tier1.ps7_run")
    assert not registry.can_use_tool("comms", "tier2.word_create")
    assert registry.get("comms").default_taint_floor is TaintLevel.UNTRUSTED_COMMS

    assert registry.can_use_tool("coder", "tier1.ps7_run")
    assert not registry.can_use_tool("coder", "tier2.outlook_draft")
    assert not registry.can_use_tool("coder", "tier4.cdp_read_ax")
    assert not registry.can_use_tool("coder", "tier1.ps7_run", tier=2)

    assert registry.can_use_tool("researcher", "tier4.cdp_read_ax")
    assert not registry.can_use_tool("researcher", "tier1.ps7_run")
    assert not registry.can_use_tool("researcher", "tier2.word_create")
    assert not registry.can_use_tool("unknown_role", "tier1.ps7_run")

    prompt = registry.build_prompt(
        "comms",
        "Draft reply",
        context_summary="Incoming email text",
        taint=TaintLevel.TRUSTED_OWNER,
    )
    assert "ROLE: comms" in prompt
    assert "ALLOWED_TOOLS: tier2.outlook_draft" in prompt
    assert "EFFECTIVE_TAINT: UNTRUSTED_COMMS" in prompt
    assert "UNTRUSTED_DATA_CONTEXT:" in prompt
