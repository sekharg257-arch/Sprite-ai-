"""Hierarchical SQLite WAL DAG planner with idempotent replay and parallel waves."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
from collections import deque
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from brain.loop_guard import LoopGuard, LoopGuardError
from common.schemas import SideEffectClass, TaintLevel, canonical_json_bytes, sha256_hex
from common.telemetry import AuditStore
from watchdog.supervisor import KillSwitchEpoch

NodeExecutor = Callable[["DagNode", Mapping[str, Any]], Awaitable[Any]]
RunStatus = Literal["done", "waiting_approval", "failed", "cancelled"]
NodeOutcome = Literal["executed", "cancelled", "failed"]

_DAG_DDL = """
CREATE TABLE IF NOT EXISTS dag_runs (
    run_id TEXT PRIMARY KEY,
    goal TEXT NOT NULL,
    plan_json TEXT NOT NULL,
    status TEXT NOT NULL,
    kill_epoch INTEGER NOT NULL,
    created_at_utc TEXT NOT NULL,
    updated_at_utc TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS dag_nodes (
    run_id TEXT NOT NULL,
    node_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    input_hash TEXT NOT NULL,
    pre_state_hash TEXT NOT NULL,
    post_state_hash TEXT NOT NULL,
    status TEXT NOT NULL,
    output_json TEXT NOT NULL,
    error TEXT NOT NULL,
    attempts INTEGER NOT NULL,
    approved INTEGER NOT NULL DEFAULT 0,
    updated_at_utc TEXT NOT NULL,
    PRIMARY KEY (run_id, node_id),
    FOREIGN KEY (run_id) REFERENCES dag_runs(run_id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS idempotency_ledger (
    idempotency_key TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    node_id TEXT NOT NULL,
    input_hash TEXT NOT NULL,
    pre_state_hash TEXT NOT NULL,
    post_state_hash TEXT NOT NULL,
    output_json TEXT NOT NULL,
    completed_at_utc TEXT NOT NULL
);
"""


class DagError(RuntimeError):
    """Base error raised by the System 2 DAG planner."""


class DagCycleError(DagError):
    """Raised fail-closed when a DAG plan contains a cycle or invalid dependency."""


class DagNodeStatus(StrEnum):
    """Lifecycle states checkpointed for each DAG node."""

    PENDING = "pending"
    RUNNING = "running"
    WAITING_APPROVAL = "waiting_approval"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"
    SKIPPED = "skipped"


_COMPLETE_STATUSES = frozenset({DagNodeStatus.DONE, DagNodeStatus.SKIPPED})
_FAILED_STATUSES = frozenset({DagNodeStatus.FAILED, DagNodeStatus.CANCELLED})


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _json_text(value: Any) -> str:
    return canonical_json_bytes(value).decode("utf-8")


def compute_node_input_hash(node: DagNode) -> str:
    """Compute canonical SHA-256 hash of a node's immutable inputs."""
    payload = {
        "role": node.role,
        "action": node.action,
        "payload": node.payload,
        "side_effect_class": node.side_effect_class.value,
        "taint": int(node.taint),
    }
    return sha256_hex(canonical_json_bytes(payload))


def resolve_idempotency_key(run_id: str, node: DagNode, input_hash: str) -> str:
    """Return explicit node idempotency_key or a deterministic run-scoped key."""
    cleaned = node.idempotency_key.strip()
    if cleaned:
        return cleaned
    return sha256_hex(
        canonical_json_bytes({"run_id": run_id, "node_id": node.node_id, "input_hash": input_hash})
    )


class _FrozenDagModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class DagNode(_FrozenDagModel):
    """Immutable node inside a hierarchical System 2 execution DAG."""

    node_id: str = Field(min_length=1, max_length=128)
    role: str = Field(default="os", min_length=1, max_length=64)
    action: str = Field(min_length=1, max_length=128)
    payload: dict[str, Any] = Field(default_factory=dict)
    depends_on: tuple[str, ...] = ()
    side_effect_class: SideEffectClass = SideEffectClass.READ
    taint: TaintLevel = TaintLevel.TRUSTED_OWNER
    requires_approval: bool = False
    idempotency_key: str = ""


def _kahn_topological_sort(nodes: tuple[DagNode, ...]) -> tuple[str, ...]:
    node_ids = [n.node_id for n in nodes]
    if len(set(node_ids)) != len(node_ids):
        raise DagCycleError("duplicate node_id detected in DAG plan")
    known = set(node_ids)
    in_degree: dict[str, int] = dict.fromkeys(node_ids, 0)
    adj: dict[str, list[str]] = {nid: [] for nid in node_ids}
    for node in nodes:
        for dep in dict.fromkeys(node.depends_on):
            if dep == node.node_id:
                raise DagCycleError(f"self-dependency cycle on node {node.node_id!r}")
            if dep not in known:
                raise DagCycleError(f"node {node.node_id!r} depends on unknown node {dep!r}")
            adj[dep].append(node.node_id)
            in_degree[node.node_id] += 1

    queue: deque[str] = deque(sorted(nid for nid, deg in in_degree.items() if deg == 0))
    order: list[str] = []
    while queue:
        current = queue.popleft()
        order.append(current)
        for nxt in sorted(adj[current]):
            in_degree[nxt] -= 1
            if in_degree[nxt] == 0:
                queue.append(nxt)

    if len(order) != len(node_ids):
        raise DagCycleError("cycle detected in DAG plan via Kahn topological sort")
    return tuple(order)


class DagPlan(_FrozenDagModel):
    """Validated acyclic execution plan checked via Kahn topological sort."""

    run_id: str = Field(min_length=1, max_length=128)
    goal: str = Field(min_length=1)
    nodes: tuple[DagNode, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_acyclic(self) -> DagPlan:
        _kahn_topological_sort(self.nodes)
        return self

    def topological_order(self) -> tuple[str, ...]:
        """Return deterministic Kahn topological order of node IDs."""
        return _kahn_topological_sort(self.nodes)

    def node_map(self) -> dict[str, DagNode]:
        """Return mapping from node_id to DagNode."""
        return {node.node_id: node for node in self.nodes}


class NodeExecutionRecord(_FrozenDagModel):
    """Checkpointed execution receipt carrying deterministic replay hashes."""

    run_id: str
    node_id: str
    idempotency_key: str
    input_hash: str
    pre_state_hash: str
    post_state_hash: str
    status: DagNodeStatus
    output: Any = None
    error: str = ""
    attempts: int = 0
    approved: bool = False
    updated_at_utc: str


class DagRunResult(_FrozenDagModel):
    """Final or paused outcome of a DAG orchestration run."""

    run_id: str
    status: RunStatus
    kill_epoch: int
    records: dict[str, NodeExecutionRecord]
    executed_node_ids: tuple[str, ...]
    skipped_node_ids: tuple[str, ...]
    waiting_node_ids: tuple[str, ...]
    failed_node_ids: tuple[str, ...]
    cancelled_node_ids: tuple[str, ...]


def _row_to_record(row: sqlite3.Row) -> NodeExecutionRecord:
    return NodeExecutionRecord(
        run_id=str(row["run_id"]),
        node_id=str(row["node_id"]),
        idempotency_key=str(row["idempotency_key"]),
        input_hash=str(row["input_hash"]),
        pre_state_hash=str(row["pre_state_hash"]),
        post_state_hash=str(row["post_state_hash"]),
        status=DagNodeStatus(str(row["status"])),
        output=json.loads(str(row["output_json"])),
        error=str(row["error"]),
        attempts=int(row["attempts"]),
        approved=bool(row["approved"]),
        updated_at_utc=str(row["updated_at_utc"]),
    )


class System2Planner:
    """SQLite WAL(FULL) hierarchical DAG orchestrator with replay safety and wave bounds."""

    def __init__(
        self,
        db_path: Path | str,
        *,
        kill_switch: KillSwitchEpoch | None = None,
        loop_guard: LoopGuard | None = None,
        max_parallelism: int = 2,
        state_hash_provider: Callable[[], str] | None = None,
        audit_store: AuditStore | None = None,
    ) -> None:
        if max_parallelism < 1:
            raise ValueError("max_parallelism must be >= 1")
        self._db_path = Path(db_path)
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._kill_switch = kill_switch
        self._loop_guard = loop_guard
        self._max_parallelism = max_parallelism
        self._state_hash_provider = state_hash_provider
        self._audit = audit_store
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self._db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_db()

    def _init_db(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=FULL;")
            self._conn.execute("PRAGMA foreign_keys=ON;")
            self._conn.execute("PRAGMA busy_timeout=5000;")
            self._conn.executescript(_DAG_DDL)
            self._conn.commit()

    def _current_epoch(self) -> int:
        return 0 if self._kill_switch is None else self._kill_switch.current_epoch

    def _is_killed(self) -> bool:
        return self._kill_switch is not None and self._kill_switch.state().killed

    def _aborted(self, start_epoch: int) -> bool:
        return self._is_killed() or self._current_epoch() != start_epoch

    def _snapshot_state_hash(self, records: Mapping[str, NodeExecutionRecord]) -> str:
        if self._state_hash_provider is not None:
            return sha256_hex(self._state_hash_provider().encode("utf-8"))
        compact = {nid: rec.post_state_hash for nid, rec in sorted(records.items())}
        return sha256_hex(canonical_json_bytes(compact))

    def _compute_post_hash(self, pre_state_hash: str, output: Any) -> str:
        if self._state_hash_provider is not None:
            return sha256_hex(self._state_hash_provider().encode("utf-8"))
        return sha256_hex(canonical_json_bytes({"pre": pre_state_hash, "output": output}))

    def _audit_event(
        self,
        *,
        node: DagNode,
        decision: str,
        details: dict[str, Any],
    ) -> None:
        if self._audit is None:
            return
        self._audit.append(
            actor=f"brain.subagent.{node.role}",
            action=f"dag.{node.action}",
            decision=decision,
            kill_epoch=self._current_epoch(),
            taint_level=node.taint,
            side_effect_class=node.side_effect_class,
            details=details,
        )

    def _sync_node_row(self, run_id: str, node: DagNode, now: str) -> bool:
        input_hash = compute_node_input_hash(node)
        idem_key = resolve_idempotency_key(run_id, node, input_hash)
        row = self._conn.execute(
            "SELECT status, idempotency_key, input_hash FROM dag_nodes "
            "WHERE run_id = ? AND node_id = ?",
            (run_id, node.node_id),
        ).fetchone()
        if row is None:
            self._conn.execute(
                """
                INSERT INTO dag_nodes (
                    run_id, node_id, idempotency_key, input_hash,
                    pre_state_hash, post_state_hash, status, output_json,
                    error, attempts, approved, updated_at_utc
                ) VALUES (?, ?, ?, ?, '', '', ?, 'null', '', 0, 0, ?)
                """,
                (run_id, node.node_id, idem_key, input_hash, DagNodeStatus.PENDING.value, now),
            )
            return False
        status = DagNodeStatus(str(row["status"]))
        if status in _COMPLETE_STATUSES:
            same_key = str(row["idempotency_key"]) == idem_key
            same_input = str(row["input_hash"]) == input_hash
            if not (same_key and same_input):
                raise DagError(f"replay mismatch on completed node {node.node_id!r}")
            return True
        if status in (DagNodeStatus.RUNNING, DagNodeStatus.FAILED, DagNodeStatus.CANCELLED):
            self._conn.execute(
                "UPDATE dag_nodes SET status = ?, error = '', updated_at_utc = ? "
                "WHERE run_id = ? AND node_id = ?",
                (DagNodeStatus.PENDING.value, now, run_id, node.node_id),
            )
        return False

    def _ensure_run_rows(self, plan: DagPlan, start_epoch: int) -> list[str]:
        now = _utc_now_iso()
        plan_json = _json_text(plan.model_dump(mode="json"))
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO dag_runs (
                    run_id, goal, plan_json, status, kill_epoch, created_at_utc, updated_at_utc
                ) VALUES (?, ?, ?, 'running', ?, ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    status = 'running',
                    kill_epoch = excluded.kill_epoch,
                    updated_at_utc = excluded.updated_at_utc
                """,
                (plan.run_id, plan.goal, plan_json, start_epoch, now, now),
            )
            already_done = [
                node.node_id
                for node in plan.nodes
                if self._sync_node_row(plan.run_id, node, now)
            ]
            self._conn.commit()
        return already_done

    def _write_ledger_entry(
        self,
        run_id: str,
        node_id: str,
        ledger_entry: tuple[str, str, str, str, str],
        now: str,
    ) -> None:
        idem_key, input_hash, pre_h, post_h, led_out = ledger_entry
        self._conn.execute(
            """
            INSERT OR IGNORE INTO idempotency_ledger (
                idempotency_key, run_id, node_id, input_hash,
                pre_state_hash, post_state_hash, output_json, completed_at_utc
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (idem_key, run_id, node_id, input_hash, pre_h, post_h, led_out, now),
        )

    def _update_node(
        self,
        *,
        run_id: str,
        node_id: str,
        status: DagNodeStatus,
        pre_state_hash: str | None = None,
        post_state_hash: str | None = None,
        output: Any = None,
        update_output: bool = False,
        error: str | None = None,
        inc_attempts: bool = False,
        ledger_entry: tuple[str, str, str, str, str] | None = None,
    ) -> None:
        now = _utc_now_iso()
        with self._lock:
            row = self._conn.execute(
                "SELECT pre_state_hash, post_state_hash, output_json, error, attempts "
                "FROM dag_nodes WHERE run_id = ? AND node_id = ?",
                (run_id, node_id),
            ).fetchone()
            if row is None:
                raise DagError(f"missing dag_nodes row for ({run_id}, {node_id})")
            self._conn.execute(
                """
                UPDATE dag_nodes SET status=?, pre_state_hash=?, post_state_hash=?,
                    output_json=?, error=?, attempts=?, updated_at_utc=?
                WHERE run_id=? AND node_id=?
                """,
                (
                    status.value,
                    str(row["pre_state_hash"]) if pre_state_hash is None else pre_state_hash,
                    str(row["post_state_hash"]) if post_state_hash is None else post_state_hash,
                    _json_text(output) if update_output else str(row["output_json"]),
                    str(row["error"]) if error is None else error,
                    int(row["attempts"]) + (1 if inc_attempts else 0),
                    now, run_id, node_id,
                ),
            )
            if ledger_entry is not None:
                self._write_ledger_entry(run_id, node_id, ledger_entry, now)
            self._conn.commit()

    def _lookup_ledger(self, idem_key: str, input_hash: str) -> sqlite3.Row | None:
        with self._lock:
            row: sqlite3.Row | None = self._conn.execute(
                "SELECT * FROM idempotency_ledger WHERE idempotency_key = ?",
                (idem_key,),
            ).fetchone()
        if row is not None and str(row["input_hash"]) != input_hash:
            raise DagError(f"idempotency_key {idem_key!r} reused with mismatched input_hash")
        return row

    def _cancel_remaining(self, run_id: str, records: Mapping[str, NodeExecutionRecord]) -> None:
        for nid, rec in records.items():
            if rec.status in (DagNodeStatus.PENDING, DagNodeStatus.WAITING_APPROVAL):
                self._update_node(
                    run_id=run_id,
                    node_id=nid,
                    status=DagNodeStatus.CANCELLED,
                    error="aborted_by_kill_epoch",
                )

    def _set_run_status(self, run_id: str, status: RunStatus) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE dag_runs SET status = ?, kill_epoch = ?, updated_at_utc = ? "
                "WHERE run_id = ?",
                (status, self._current_epoch(), _utc_now_iso(), run_id),
            )
            self._conn.commit()

    def _classify_pending_node(
        self,
        plan: DagPlan,
        node: DagNode,
        rec: NodeExecutionRecord,
        records: Mapping[str, NodeExecutionRecord],
        skipped: list[str],
    ) -> Literal["ready", "waiting", "progressed"]:
        dep_statuses = [records[dep].status for dep in node.depends_on]
        if any(st in _FAILED_STATUSES for st in dep_statuses):
            self._update_node(
                run_id=plan.run_id,
                node_id=node.node_id,
                status=DagNodeStatus.CANCELLED,
                error="upstream_failed_or_cancelled",
            )
            return "progressed"
        if not all(st in _COMPLETE_STATUSES for st in dep_statuses):
            return "waiting"
        ledger_row = self._lookup_ledger(rec.idempotency_key, rec.input_hash)
        if ledger_row is not None:
            self._update_node(
                run_id=plan.run_id,
                node_id=node.node_id,
                status=DagNodeStatus.SKIPPED,
                pre_state_hash=str(ledger_row["pre_state_hash"]),
                post_state_hash=str(ledger_row["post_state_hash"]),
                output=json.loads(str(ledger_row["output_json"])),
                update_output=True,
                error="skipped_idempotent_replay",
            )
            skipped.append(node.node_id)
            return "progressed"
        if node.requires_approval and not rec.approved:
            self._update_node(
                run_id=plan.run_id,
                node_id=node.node_id,
                status=DagNodeStatus.WAITING_APPROVAL,
                error="awaiting_owner_approval",
            )
            self._audit_event(
                node=node, decision="waiting_approval", details={"run_id": plan.run_id}
            )
            return "progressed"
        return "ready"

    def _partition_ready_wave(
        self,
        plan: DagPlan,
        records: Mapping[str, NodeExecutionRecord],
        skipped: list[str],
    ) -> tuple[list[DagNode], bool]:
        ready: list[DagNode] = []
        progressed = False
        nodes = plan.node_map()
        for node_id in plan.topological_order():
            rec = records[node_id]
            if rec.status is not DagNodeStatus.PENDING:
                continue
            action = self._classify_pending_node(plan, nodes[node_id], rec, records, skipped)
            if action == "ready":
                ready.append(nodes[node_id])
            elif action == "progressed":
                progressed = True
        return ready, progressed

    def _record_node_done(
        self,
        plan: DagPlan,
        node: DagNode,
        rec: NodeExecutionRecord,
        pre_hash: str,
        output: Any,
        out_json: str,
    ) -> None:
        post_hash = self._compute_post_hash(pre_hash, output)
        self._update_node(
            run_id=plan.run_id,
            node_id=node.node_id,
            status=DagNodeStatus.DONE,
            pre_state_hash=pre_hash,
            post_state_hash=post_hash,
            output=output,
            update_output=True,
            error="",
            ledger_entry=(rec.idempotency_key, rec.input_hash, pre_hash, post_hash, out_json),
        )
        self._audit_event(
            node=node,
            decision="done",
            details={"run_id": plan.run_id, "post_state_hash": post_hash},
        )

    async def _execute_node(
        self,
        *,
        plan: DagPlan,
        node: DagNode,
        rec: NodeExecutionRecord,
        upstream_outputs: Mapping[str, Any],
        pre_state_hash: str,
        start_epoch: int,
        semaphore: asyncio.Semaphore,
        executor: NodeExecutor,
    ) -> tuple[str, NodeOutcome]:
        async with semaphore:
            if self._aborted(start_epoch):
                self._update_node(
                    run_id=plan.run_id,
                    node_id=node.node_id,
                    status=DagNodeStatus.CANCELLED,
                    error="aborted_by_kill_epoch",
                )
                return node.node_id, "cancelled"
            self._update_node(
                run_id=plan.run_id,
                node_id=node.node_id,
                status=DagNodeStatus.RUNNING,
                pre_state_hash=pre_state_hash,
                inc_attempts=True,
            )
            try:
                output = await executor(node, upstream_outputs)
                out_json = _json_text(output)
            except Exception as exc:
                self._update_node(
                    run_id=plan.run_id,
                    node_id=node.node_id,
                    status=DagNodeStatus.FAILED,
                    error=f"{type(exc).__name__}: {exc}",
                )
                self._audit_event(
                    node=node,
                    decision="failed",
                    details={"run_id": plan.run_id, "error_type": type(exc).__name__},
                )
                return node.node_id, "failed"
            self._record_node_done(plan, node, rec, pre_state_hash, output, out_json)
            return node.node_id, "executed"

    def _build_result(
        self,
        run_id: str,
        executed: list[str],
        skipped: list[str],
        *,
        aborted: bool,
    ) -> DagRunResult:
        records = self.get_run_records(run_id)
        waiting = sorted(
            nid for nid, r in records.items() if r.status is DagNodeStatus.WAITING_APPROVAL
        )
        failed = sorted(nid for nid, r in records.items() if r.status is DagNodeStatus.FAILED)
        cancelled = sorted(nid for nid, r in records.items() if r.status is DagNodeStatus.CANCELLED)
        status: RunStatus
        if aborted:
            status = "cancelled"
        elif failed:
            status = "failed"
        elif waiting:
            status = "waiting_approval"
        elif cancelled:
            status = "cancelled"
        else:
            status = "done"
        self._set_run_status(run_id, status)
        return DagRunResult(
            run_id=run_id,
            status=status,
            kill_epoch=self._current_epoch(),
            records=records,
            executed_node_ids=tuple(executed),
            skipped_node_ids=tuple(dict.fromkeys(skipped)),
            waiting_node_ids=tuple(waiting),
            failed_node_ids=tuple(failed),
            cancelled_node_ids=tuple(cancelled),
        )

    def _check_loop_guard(self, records: Mapping[str, NodeExecutionRecord]) -> None:
        if self._loop_guard is None:
            return
        self._loop_guard.check_wall_clock()
        self._loop_guard.check_state(
            {nid: rec.status.value for nid, rec in sorted(records.items())}
        )

    async def _run_wave(
        self,
        plan: DagPlan,
        ready: list[DagNode],
        records: Mapping[str, NodeExecutionRecord],
        start_epoch: int,
        semaphore: asyncio.Semaphore,
        executor: NodeExecutor,
    ) -> list[tuple[str, NodeOutcome]]:
        pre_hash = self._snapshot_state_hash(records)
        outputs = {
            nid: rec.output for nid, rec in records.items() if rec.status in _COMPLETE_STATUSES
        }
        return list(
            await asyncio.gather(
                *(
                    self._execute_node(
                        plan=plan,
                        node=node,
                        rec=records[node.node_id],
                        upstream_outputs={dep: outputs.get(dep) for dep in node.depends_on},
                        pre_state_hash=pre_hash,
                        start_epoch=start_epoch,
                        semaphore=semaphore,
                        executor=executor,
                    )
                    for node in ready
                )
            )
        )

    async def run(self, plan: DagPlan, executor: NodeExecutor) -> DagRunResult:
        """Execute plan in bounded parallel waves with SQLite checkpoints and replay safety."""
        start_epoch = self._current_epoch()
        executed: list[str] = []
        skipped = self._ensure_run_rows(plan, start_epoch)
        semaphore = asyncio.Semaphore(self._max_parallelism)

        while True:
            records = self.get_run_records(plan.run_id)
            if self._aborted(start_epoch):
                self._cancel_remaining(plan.run_id, records)
                return self._build_result(plan.run_id, executed, skipped, aborted=True)
            ready, progressed = self._partition_ready_wave(plan, records, skipped)
            if not ready:
                if progressed:
                    continue
                break
            try:
                self._check_loop_guard(records)
            except LoopGuardError:
                for node in ready:
                    self._update_node(
                        run_id=plan.run_id,
                        node_id=node.node_id,
                        status=DagNodeStatus.FAILED,
                        error="loop_guard_tripped",
                    )
                return self._build_result(plan.run_id, executed, skipped, aborted=False)
            for node_id, outcome in await self._run_wave(
                plan, ready, records, start_epoch, semaphore, executor
            ):
                if outcome == "executed":
                    executed.append(node_id)
        return self._build_result(
            plan.run_id, executed, skipped, aborted=self._aborted(start_epoch)
        )

    async def approve_and_resume(
        self,
        run_id: str,
        node_id: str,
        executor: NodeExecutor,
    ) -> DagRunResult:
        """Approve a WAITING_APPROVAL node and resume the persisted DAG run."""
        with self._lock:
            run_row = self._conn.execute(
                "SELECT plan_json FROM dag_runs WHERE run_id = ?", (run_id,)
            ).fetchone()
            if run_row is None:
                raise DagError(f"unknown run_id: {run_id!r}")
            node_row = self._conn.execute(
                "SELECT status FROM dag_nodes WHERE run_id = ? AND node_id = ?",
                (run_id, node_id),
            ).fetchone()
            if node_row is None:
                raise DagError(f"unknown node_id {node_id!r} in run {run_id!r}")
            if DagNodeStatus(str(node_row["status"])) is not DagNodeStatus.WAITING_APPROVAL:
                raise DagError(f"node {node_id!r} is not in WAITING_APPROVAL state")
            self._conn.execute(
                "UPDATE dag_nodes SET approved = 1, status = ?, error = '', updated_at_utc = ? "
                "WHERE run_id = ? AND node_id = ?",
                (DagNodeStatus.PENDING.value, _utc_now_iso(), run_id, node_id),
            )
            self._conn.commit()
        plan = DagPlan.model_validate(json.loads(str(run_row["plan_json"])))
        return await self.run(plan, executor)

    def get_run_records(self, run_id: str) -> dict[str, NodeExecutionRecord]:
        """Return all persisted NodeExecutionRecords keyed by node_id."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM dag_nodes WHERE run_id = ? ORDER BY node_id ASC",
                (run_id,),
            ).fetchall()
        return {str(row["node_id"]): _row_to_record(row) for row in rows}

    def get_node_record(self, run_id: str, node_id: str) -> NodeExecutionRecord | None:
        """Return persisted NodeExecutionRecord for (run_id, node_id), or None."""
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM dag_nodes WHERE run_id = ? AND node_id = ?",
                (run_id, node_id),
            ).fetchone()
        return None if row is None else _row_to_record(row)

    def close(self) -> None:
        """Close the underlying SQLite connection."""
        with self._lock:
            self._conn.close()

    def __enter__(self) -> System2Planner:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()
