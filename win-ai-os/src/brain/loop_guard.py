"""Loop guard, stuck/oscillation detector, budgets, and 429 circuit breakers."""

from __future__ import annotations

import threading
import time
from collections import Counter, deque
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from common.config import ModelsConfig
from common.schemas import canonical_json_bytes, sha256_hex


class LoopGuardError(RuntimeError):
    """Raised when a stuck loop or oscillation cycle is detected."""


class CircuitBreakerOpenError(LoopGuardError):
    """Raised when a token, cost, neuron, retry, wall-clock, or rate-limit breaker trips."""


def _default_day() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d")


def _hash_state(state_payload: Any) -> str:
    if isinstance(state_payload, bytes):
        return sha256_hex(state_payload)
    return sha256_hex(canonical_json_bytes(state_payload))


def _budget_available(used: float, limit: float, estimate: float) -> bool:
    if estimate < 0:
        raise ValueError("budget estimate must be >= 0")
    if used + estimate > limit:
        return False
    return not (limit > 0 and used >= limit)


class BudgetConfig(BaseModel):
    """Immutable resource, loop-detection, and circuit-breaker thresholds."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    max_same_state: int = Field(default=3, ge=2)
    max_oscillation_cycles: int = Field(default=2, ge=2)
    max_total_tokens: int = Field(default=100_000, ge=1)
    max_daily_cost_usd: float = Field(default=0.25, ge=0.0)
    max_daily_neurons: int = Field(default=9000, ge=0)
    max_retries: int = Field(default=3, ge=0)
    max_wall_clock_seconds: float = Field(default=60.0, gt=0.0)
    default_cooldown_seconds: float = Field(default=60.0, gt=0.0)
    max_state_history: int = Field(default=64, ge=4)

    @classmethod
    def from_models_config(cls, models_config: ModelsConfig) -> BudgetConfig:
        """Build a BudgetConfig aligned with validated config/models.yaml caps."""
        cf_entry = models_config.models.get("system2_cloudflare_workers_ai")
        neuron_cap = 9000
        if cf_entry is not None and cf_entry.daily_neuron_cap is not None:
            neuron_cap = cf_entry.daily_neuron_cap
        return cls(
            max_daily_cost_usd=models_config.routing.max_daily_cloud_cost_usd,
            max_daily_neurons=neuron_cap,
            default_cooldown_seconds=float(
                models_config.routing.circuit_breaker.cooldown_http_429_seconds
            ),
        )


class LoopGuard:
    """Thread-safe detector for repeated states, oscillations, budgets, and 429 cooldowns."""

    def __init__(
        self,
        config: BudgetConfig | None = None,
        *,
        clock: Callable[[], float] | None = None,
        day_provider: Callable[[], str] | None = None,
    ) -> None:
        self._config = config if config is not None else BudgetConfig()
        self._clock = time.monotonic if clock is None else clock
        self._day_provider = _default_day if day_provider is None else day_provider
        self._lock = threading.RLock()
        self._history: deque[str] = deque(maxlen=self._config.max_state_history)
        self._run_started_at = self._clock()
        self._total_tokens = 0
        self._retries: dict[str, int] = {}
        self._budget_day = self._day_provider()
        self._daily_cost_usd = 0.0
        self._daily_neurons = 0
        self._cooldowns: dict[str, float] = {}

    @property
    def config(self) -> BudgetConfig:
        """Immutable BudgetConfig governing this guard."""
        return self._config

    @property
    def daily_cost_usd(self) -> float:
        """Accumulated cloud spend in USD for the current UTC day."""
        with self._lock:
            self._roll_day_if_needed()
            return self._daily_cost_usd

    @property
    def daily_neurons(self) -> int:
        """Accumulated Cloudflare neuron usage for the current UTC day."""
        with self._lock:
            self._roll_day_if_needed()
            return self._daily_neurons

    @property
    def total_tokens(self) -> int:
        """Accumulated token count for the active run."""
        with self._lock:
            return self._total_tokens

    def _roll_day_if_needed(self) -> None:
        today = self._day_provider()
        if today != self._budget_day:
            self._budget_day = today
            self._daily_cost_usd = 0.0
            self._daily_neurons = 0

    def start_run(self) -> None:
        """Reset run-scoped state history, tokens, retries, and wall-clock timer."""
        with self._lock:
            self._history.clear()
            self._total_tokens = 0
            self._retries.clear()
            self._run_started_at = self._clock()

    def _detect_oscillation(self) -> int | None:
        cycles = self._config.max_oscillation_cycles
        seq = list(self._history)
        for period in (2, 3):
            window = period * cycles
            if len(seq) < window:
                continue
            tail = seq[-window:]
            unit = tail[:period]
            if len(set(unit)) < period:
                continue
            if tail == unit * cycles:
                return period
        return None

    def check_state(self, state_payload: Any) -> str:
        """Hash state_payload and raise LoopGuardError on stuck loops or oscillation cycles."""
        state_hash = _hash_state(state_payload)
        with self._lock:
            self._history.append(state_hash)
            osc_period = self._detect_oscillation()
            if osc_period is not None:
                raise LoopGuardError(
                    f"oscillation cycle detected (period={osc_period}, "
                    f"cycles={self._config.max_oscillation_cycles})"
                )
            counts = Counter(self._history)
            if counts[state_hash] >= self._config.max_same_state:
                raise LoopGuardError(
                    f"stuck loop detected: state {state_hash[:12]} repeated "
                    f"{counts[state_hash]} times (limit={self._config.max_same_state})"
                )
        return state_hash

    def record_tokens(self, tokens: int) -> None:
        """Add run tokens and open breaker if max_total_tokens is exceeded."""
        if tokens < 0:
            raise ValueError("tokens must be >= 0")
        with self._lock:
            self._total_tokens += tokens
            if self._total_tokens > self._config.max_total_tokens:
                raise CircuitBreakerOpenError(
                    f"token budget exceeded: {self._total_tokens} > {self._config.max_total_tokens}"
                )

    def record_cost(self, cost_usd: float) -> None:
        """Add daily cloud USD cost and open breaker if max_daily_cost_usd is exceeded."""
        if cost_usd < 0:
            raise ValueError("cost_usd must be >= 0")
        with self._lock:
            self._roll_day_if_needed()
            self._daily_cost_usd += cost_usd
            if self._daily_cost_usd > self._config.max_daily_cost_usd:
                raise CircuitBreakerOpenError(
                    f"daily cost budget exceeded: ${self._daily_cost_usd:.4f} "
                    f"> ${self._config.max_daily_cost_usd:.4f}"
                )

    def record_neurons(self, neurons: int) -> None:
        """Add daily Cloudflare neurons and open breaker if max_daily_neurons is exceeded."""
        if neurons < 0:
            raise ValueError("neurons must be >= 0")
        with self._lock:
            self._roll_day_if_needed()
            self._daily_neurons += neurons
            if self._daily_neurons > self._config.max_daily_neurons:
                raise CircuitBreakerOpenError(
                    f"daily neuron cap exceeded: {self._daily_neurons} "
                    f"> {self._config.max_daily_neurons}"
                )

    def record_retry(self, key: str = "default") -> int:
        """Record a retry attempt for key and open breaker if max_retries is exceeded."""
        with self._lock:
            count = self._retries.get(key, 0) + 1
            self._retries[key] = count
            if count > self._config.max_retries:
                raise CircuitBreakerOpenError(
                    f"retry limit exceeded for {key!r}: {count} > {self._config.max_retries}"
                )
            return count

    def check_wall_clock(self) -> float:
        """Return elapsed run seconds and open breaker if max_wall_clock_seconds is exceeded."""
        with self._lock:
            elapsed = self._clock() - self._run_started_at
            if elapsed > self._config.max_wall_clock_seconds:
                raise CircuitBreakerOpenError(
                    f"wall-clock budget exceeded: {elapsed:.2f}s "
                    f"> {self._config.max_wall_clock_seconds:.2f}s"
                )
            return elapsed

    def check_budgets(
        self,
        *,
        estimated_cost_usd: float = 0.0,
        estimated_neurons: int = 0,
    ) -> None:
        """Non-mutating pre-flight verification of wall-clock, token, cost, and neuron limits."""
        if estimated_cost_usd < 0 or estimated_neurons < 0:
            raise ValueError("budget estimates must be >= 0")
        with self._lock:
            self.check_wall_clock()
            self._roll_day_if_needed()
            if self._total_tokens > self._config.max_total_tokens:
                raise CircuitBreakerOpenError("token budget exhausted")
            if not _budget_available(
                self._daily_cost_usd, self._config.max_daily_cost_usd, estimated_cost_usd
            ):
                raise CircuitBreakerOpenError("daily cost budget exhausted")
            if not _budget_available(
                float(self._daily_neurons),
                float(self._config.max_daily_neurons),
                float(estimated_neurons),
            ):
                raise CircuitBreakerOpenError("daily neuron budget exhausted")

    def can_afford_cost(self, estimated_cost_usd: float = 0.0) -> bool:
        """Return True when daily USD cost budget can accommodate estimated_cost_usd."""
        with self._lock:
            self._roll_day_if_needed()
            return _budget_available(
                self._daily_cost_usd, self._config.max_daily_cost_usd, estimated_cost_usd
            )

    def can_afford_neurons(self, estimated_neurons: int = 0) -> bool:
        """Return True when daily Cloudflare neuron cap can accommodate estimated_neurons."""
        with self._lock:
            self._roll_day_if_needed()
            return _budget_available(
                float(self._daily_neurons),
                float(self._config.max_daily_neurons),
                float(estimated_neurons),
            )

    def record_rate_limit(self, provider: str, retry_after_s: float = 60.0) -> float:
        """Place provider into cooldown after HTTP 429 or transient upstream failure."""
        if retry_after_s < 0:
            raise ValueError("retry_after_s must be >= 0")
        with self._lock:
            until = self._clock() + retry_after_s
            existing = self._cooldowns.get(provider, 0.0)
            target = max(existing, until)
            self._cooldowns[provider] = target
            return target

    def is_cooling(self, provider: str) -> bool:
        """Return True while provider remains inside its rate-limit cooldown window."""
        with self._lock:
            until = self._cooldowns.get(provider)
            if until is None:
                return False
            if self._clock() >= until:
                del self._cooldowns[provider]
                return False
            return True

    def remaining_cooldown(self, provider: str) -> float:
        """Return remaining cooldown seconds for provider (0.0 if ready)."""
        with self._lock:
            until = self._cooldowns.get(provider)
            if until is None:
                return 0.0
            remaining = until - self._clock()
            if remaining <= 0.0:
                del self._cooldowns[provider]
                return 0.0
            return remaining

    def snapshot(self) -> dict[str, Any]:
        """Return a redacted summary snapshot of counters and active cooldowns."""
        with self._lock:
            self._roll_day_if_needed()
            now = self._clock()
            active_cooldowns = {
                prov: round(until - now, 3)
                for prov, until in self._cooldowns.items()
                if until > now
            }
            return {
                "budget_day": self._budget_day,
                "history_len": len(self._history),
                "total_tokens": self._total_tokens,
                "daily_cost_usd": round(self._daily_cost_usd, 6),
                "daily_neurons": self._daily_neurons,
                "retries": dict(self._retries),
                "active_cooldowns": active_cooldowns,
            }
