"""Fast deterministic System 1 triage and cost/privacy-aware hybrid model router."""

from __future__ import annotations

import re
import time
from collections.abc import Mapping
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from brain.loop_guard import BudgetConfig, LoopGuard
from common.config import ModelEntryConfig, ModelsConfig

RouteKind = Literal["skill_cache", "system1_local", "system2_frontier", "refuse"]

_COMPLEX_GOAL_RE = re.compile(
    r"(?i)(?:\band\s+then\b|\bafter\s+that\b|\bmulti[- ]step\b|\bstep\s+1\b|"
    r"\barchitect\b|\brefactor\b|\bmigrate\b|\bsynthesize\b|\banalyze\s+all\b|"
    r"\bcomprehensive\b|\bstrategy\b|\broot\s+cause\b|\borchestrate\b|"
    r"\bend[- ]to[- ]end\b|\bcompare\b.*\band\b)"
)
_NUMBERED_STEPS_RE = re.compile(r"(?m)^\s*(?:1\.|[-*]\s).+\n\s*(?:2\.|[-*]\s)")

_TIER_RULES: tuple[tuple[int, str, re.Pattern[str]], ...] = (
    (
        5,
        "vision_rule_triage",
        re.compile(r"(?i)\b(?:screenshot|pixel|coordinate|ocr|vision|screen\s+capture)\b"),
    ),
    (
        4,
        "browser_rule_triage",
        re.compile(r"(?i)\b(?:browser|webpage|website|chrome|edge|cdp|dom|url|tab)\b|https?://"),
    ),
    (
        2,
        "com_office_rule_triage",
        re.compile(r"(?i)\b(?:excel|word|outlook|powerpoint|office|spreadsheet|workbook|com)\b"),
    ),
    (
        3,
        "uia_rule_triage",
        re.compile(r"(?i)\b(?:button|dialog|window|menu|uia|focus|checkbox|textbox)\b"),
    ),
    (
        1,
        "os_ps7_rule_triage",
        re.compile(
            r"(?i)\b(?:file|folder|directory|disk|cpu|ram|memory|process|service|"
            r"powershell|ps7|telemetry|clipboard|port|env)\b"
        ),
    ),
)


class RouteDecision(BaseModel):
    """Immutable routing decision produced by System1Router."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tier: int = Field(ge=0, le=5)
    route: RouteKind
    model_id: str
    off_laptop: bool
    reason: str
    latency_ms: float = Field(ge=0.0)
    provider: str = ""


class CachedSkillMatcher(Protocol):
    """Fast local matcher resolving goals to verified Tier-0 cached skills."""

    def match(self, goal: str, *, context: Mapping[str, Any] | None = None) -> str | None:
        """Return a cached Tier-0 skill ID if goal matches, else None."""


def _elapsed_ms(started_ns: int) -> float:
    return round((time.perf_counter_ns() - started_ns) / 1_000_000.0, 3)


def _classify_goal(goal: str) -> tuple[int, bool, str]:
    tier = 1
    rule_reason = "default_os_triage"
    for candidate_tier, candidate_reason, pattern in _TIER_RULES:
        if pattern.search(goal):
            tier = candidate_tier
            rule_reason = candidate_reason
            break

    is_complex = (
        bool(_COMPLEX_GOAL_RE.search(goal))
        or bool(_NUMBERED_STEPS_RE.search(goal))
        or ";" in goal
        or len(goal) > 280
        or len(goal.split()) > 45
    )
    if is_complex:
        return tier, True, f"complex_escalate:{rule_reason}"
    return tier, False, rule_reason


def _is_budget_ok(
    entry: ModelEntryConfig,
    guard: LoopGuard,
    *,
    estimated_cost_usd: float,
    estimated_neurons: int,
) -> bool:
    if entry.daily_neuron_cap is not None:
        if estimated_neurons > entry.daily_neuron_cap:
            return False
        if not guard.can_afford_neurons(estimated_neurons):
            return False
    if entry.cost_cap_usd_per_day is not None:
        if estimated_cost_usd > entry.cost_cap_usd_per_day:
            return False
        if entry.cost_cap_usd_per_day > 0.0 and not guard.can_afford_cost(estimated_cost_usd):
            return False
        if entry.cost_cap_usd_per_day == 0.0 and estimated_cost_usd > 0.0:
            return False
    elif estimated_cost_usd > 0.0 and not guard.can_afford_cost(estimated_cost_usd):
        return False
    return True


class System1Router:
    """Deterministic <200ms System 1 triage router honoring privacy, budgets, and cooldowns."""

    def __init__(
        self,
        models_config: ModelsConfig,
        *,
        loop_guard: LoopGuard | None = None,
        skill_matcher: CachedSkillMatcher | None = None,
    ) -> None:
        self._config = models_config
        self._guard = (
            loop_guard
            if loop_guard is not None
            else LoopGuard(BudgetConfig.from_models_config(models_config))
        )
        self._skill_matcher = skill_matcher

    @property
    def loop_guard(self) -> LoopGuard:
        """LoopGuard instance consulted for cooldowns and daily budgets."""
        return self._guard

    def record_provider_error(
        self,
        provider: str,
        status_code: int,
        retry_after_s: float | None = None,
    ) -> float | None:
        """Apply config/models.yaml cooldown windows for HTTP 429, 401/403, or 5xx errors."""
        cb = self._config.routing.circuit_breaker
        if status_code == 429:
            default_delay = float(cb.cooldown_http_429_seconds)
        elif status_code in (401, 403):
            default_delay = float(cb.cooldown_http_401_403_seconds)
        elif 500 <= status_code <= 599:
            default_delay = float(cb.cooldown_http_5xx_seconds)
        else:
            return None
        delay = (
            retry_after_s
            if (cb.respect_retry_after_header and retry_after_s is not None)
            else default_delay
        )
        return self._guard.record_rate_limit(provider, retry_after_s=delay)

    def _local_entry(self) -> ModelEntryConfig | None:
        entry = self._config.models.get("system1_local")
        if entry is None or not entry.enabled or entry.off_laptop or not entry.model:
            return None
        return entry

    def _local_decision(self, tier: int, reason: str, started_ns: int) -> RouteDecision:
        local = self._local_entry()
        if local is None:
            return RouteDecision(
                tier=tier,
                route="refuse",
                model_id="",
                off_laptop=False,
                reason=f"{reason}:local_unavailable",
                latency_ms=_elapsed_ms(started_ns),
            )
        if self._guard.is_cooling(local.provider):
            return RouteDecision(
                tier=tier,
                route="refuse",
                model_id="",
                off_laptop=False,
                reason=f"{reason}:local_cooling",
                latency_ms=_elapsed_ms(started_ns),
                provider=local.provider,
            )
        return RouteDecision(
            tier=tier,
            route="system1_local",
            model_id=local.model or "",
            off_laptop=False,
            reason=reason,
            latency_ms=_elapsed_ms(started_ns),
            provider=local.provider,
        )

    def _off_laptop_permission(
        self,
        *,
        off_laptop_consent: bool,
        privacy_cleared: bool,
    ) -> tuple[bool, str]:
        routing = self._config.routing
        if routing.off_laptop_requires_explicit_consent and not off_laptop_consent:
            return False, "off_laptop_consent_required"
        if routing.enforce_privacy_gate_before_off_laptop and not privacy_cleared:
            return False, "privacy_gate_blocked"
        return True, "ok"

    def _system2_candidates(self) -> list[tuple[str, ModelEntryConfig]]:
        items = [
            (name, entry)
            for name, entry in self._config.models.items()
            if name.startswith("system2_")
        ]
        items.sort(key=lambda pair: (0 if pair[1].daily_neuron_cap else 1, pair[0]))
        return items

    def _evaluate_candidate(
        self,
        entry: ModelEntryConfig,
        *,
        allowed_off_laptop: bool,
        perm_reason: str,
        estimated_cost_usd: float,
        estimated_neurons: int,
    ) -> str | None:
        if not entry.enabled or not entry.model:
            return "system2_disabled"
        if entry.off_laptop and not allowed_off_laptop:
            return perm_reason
        if self._guard.is_cooling(entry.provider):
            return "system2_cooling"
        if not _is_budget_ok(
            entry,
            self._guard,
            estimated_cost_usd=estimated_cost_usd,
            estimated_neurons=estimated_neurons,
        ):
            return "system2_budget_exhausted"
        return None

    def _select_system2(
        self,
        tier: int,
        base_reason: str,
        started_ns: int,
        *,
        off_laptop_consent: bool,
        privacy_cleared: bool,
        estimated_cost_usd: float,
        estimated_neurons: int,
    ) -> tuple[RouteDecision | None, str]:
        candidates = self._system2_candidates()
        if not candidates:
            return None, "system2_unconfigured"
        allowed_off_laptop, perm_reason = self._off_laptop_permission(
            off_laptop_consent=off_laptop_consent, privacy_cleared=privacy_cleared
        )
        skip_reason: str | None = None
        for _, entry in candidates:
            skip = self._evaluate_candidate(
                entry,
                allowed_off_laptop=allowed_off_laptop,
                perm_reason=perm_reason,
                estimated_cost_usd=estimated_cost_usd,
                estimated_neurons=estimated_neurons,
            )
            if skip is not None:
                if skip_reason is None or (
                    skip_reason == "system2_disabled" and skip != skip_reason
                ):
                    skip_reason = skip
                continue
            return (
                RouteDecision(
                    tier=tier,
                    route="system2_frontier",
                    model_id=entry.model or "",
                    off_laptop=entry.off_laptop,
                    reason=base_reason,
                    latency_ms=_elapsed_ms(started_ns),
                    provider=entry.provider,
                ),
                "ok",
            )
        return None, skip_reason or "system2_disabled"

    def _match_skill(
        self, goal: str, context: Mapping[str, Any] | None, started_ns: int
    ) -> RouteDecision | None:
        if self._skill_matcher is None:
            return None
        matched_skill = self._skill_matcher.match(goal, context=context)
        if matched_skill is None or not matched_skill.strip():
            return None
        return RouteDecision(
            tier=0,
            route="skill_cache",
            model_id=matched_skill.strip(),
            off_laptop=False,
            reason="cached_tier0_skill",
            latency_ms=_elapsed_ms(started_ns),
            provider="skill_cache",
        )

    def route(
        self,
        goal: str,
        *,
        context: Mapping[str, Any] | None = None,
        off_laptop_consent: bool = False,
        privacy_cleared: bool = False,
        estimated_cost_usd: float = 0.0,
        estimated_neurons: int = 200,
    ) -> RouteDecision:
        """Triage goal deterministically across Tier-0 cache, System 1 local, or System 2."""
        started_ns = time.perf_counter_ns()
        cleaned = goal.strip()
        if not cleaned:
            return RouteDecision(
                tier=0, route="refuse", model_id="", off_laptop=False,
                reason="empty_goal", latency_ms=_elapsed_ms(started_ns),
            )
        cached = self._match_skill(cleaned, context, started_ns)
        if cached is not None:
            return cached
        tier, needs_system2, triage_reason = _classify_goal(cleaned)
        if not needs_system2:
            return self._local_decision(tier, triage_reason, started_ns)
        selected, skip_reason = self._select_system2(
            tier, triage_reason, started_ns,
            off_laptop_consent=off_laptop_consent, privacy_cleared=privacy_cleared,
            estimated_cost_usd=estimated_cost_usd, estimated_neurons=estimated_neurons,
        )
        if selected is not None:
            return selected
        return self._local_decision(tier, f"{skip_reason}_fallback_local", started_ns)
