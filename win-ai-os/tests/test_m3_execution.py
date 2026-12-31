"""Milestone 3 tests: MCP mesh, CoW rollback, Draft Queue, escalation, and Tiers 1-5."""

from __future__ import annotations

import hashlib
import importlib
import subprocess
import threading
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from common.config import load_configs
from common.schemas import SideEffectClass, TaintLevel, ToolContract
from common.telemetry import AuditStore
from execution.mcp_mesh import (
    DraftQueue,
    ExecutionError,
    ExecutionMesh,
    McpToolServer,
    PreConditionError,
    SecurityDeniedError,
    TargetNotFoundError,
    TierUnavailableError,
    ToolDefinition,
    TransactionalTxManager,
)
from execution.tier1_ps7_pool import (
    MockPS7Backend,
    PS7Pool,
    SubprocessPS7Backend,
    validate_ps7_command,
)
from execution.tier2_com import (
    ComStaService,
    MockComBackend,
    StaThreadExecutor,
    WindowsComBackend,
)
from execution.tier3_uia import (
    MAX_PRUNED_UIA_NODES,
    MockUiaBackend,
    UiaController,
    UiaNode,
    UiaRect,
    WindowsUiaBackend,
    prune_uia_tree,
)
from execution.tier4_cdp_browser import (
    CdpBrowserRunner,
    MockBrowserBackend,
    PlaywrightCdpBackend,
)
from execution.tier5_vision import (
    BBox,
    FailSafeFlag,
    MockVisionBackend,
    OcrToken,
    VisionController,
    VisionFrame,
    WindowsDxgiVisionBackend,
    logical_to_physical,
    physical_to_logical,
    scale_bbox_logical_to_physical,
    try_enable_per_monitor_v2_dpi,
)
from security.lease_manager import LeaseError, LeaseManager
from security.policy_engine import PolicyEngine
from watchdog.supervisor import KillSwitchEpoch

CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"


def _build_env(tmp_path: Path) -> tuple[
    ExecutionMesh,
    McpToolServer,
    PolicyEngine,
    LeaseManager,
    KillSwitchEpoch,
    AuditStore,
    TransactionalTxManager,
]:
    configs = load_configs(CONFIG_DIR)
    kill_epoch = KillSwitchEpoch(state_file=tmp_path / "kill.json")
    audit = AuditStore(tmp_path / "audit.db")
    policy = PolicyEngine(
        configs.policy,
        audit_store=audit,
        kill_epoch_provider=lambda: kill_epoch.state().kill_epoch,
    )
    leases = LeaseManager(kill_epoch, db_path=tmp_path / "leases.db", policy_config=configs.policy)
    tx = TransactionalTxManager(tmp_path)
    mesh = ExecutionMesh(
        policy,
        leases,
        audit_store=audit,
        tx_manager=tx,
        kill_epoch_provider=lambda: kill_epoch.state().kill_epoch,
    )
    return mesh, McpToolServer(mesh), policy, leases, kill_epoch, audit, tx


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_mcp_list_and_call_tool_with_policy_lease_and_audit(tmp_path: Path) -> None:
    _mesh, server, _policy, leases, kill_epoch, audit, _tx = _build_env(tmp_path)
    tool_def = ToolDefinition(
        contract=ToolContract(
            name="tier1.echo",
            side_effect_class=SideEffectClass.READ,
            pre_condition="text argument provided",
            post_condition="echoed text returned",
            rollback_hint="read-only no-op",
            description="Echo text safely",
        ),
        execute=lambda args: {"echo": args["text"]},
        tier=1,
    )
    server.register(tool_def)
    with pytest.raises(ExecutionError, match="already registered"):
        server.register(tool_def)

    descriptors = server.list_tools()
    assert len(descriptors) == 1
    assert descriptors[0]["name"] == "tier1.echo"
    assert descriptors[0]["annotations"]["side_effect_class"] == "read"
    assert descriptors[0]["annotations"]["tier"] == 1

    # Missing lease denied
    with pytest.raises(SecurityDeniedError, match="missing capability lease"):
        server.call_tool("tier1.echo", {"text": "hi"})

    # Valid lease succeeds
    args = {"text": "hello"}
    lease = leases.issue_lease("run-1", "n1", "tier1.echo", args, SideEffectClass.READ)
    result = server.call_tool("tier1.echo", args, lease=lease)
    assert result.ok is True
    assert result.data == {"echo": "hello"}
    assert result.audit_seq is not None

    # Tampered args rejected by lease verification
    bad_lease = leases.issue_lease("run-1", "n2", "tier1.echo", {"text": "a"}, SideEffectClass.READ)
    with pytest.raises(SecurityDeniedError, match="args_sha256_mismatch"):
        server.call_tool("tier1.echo", {"text": "b"}, lease=bad_lease)

    # Unknown tool denied
    with pytest.raises(SecurityDeniedError, match="unknown tool"):
        server.call_tool("tier9.missing", {})

    # Stale kill_epoch rejects lease
    stale_lease = leases.issue_lease("run-1", "n3", "tier1.echo", args, SideEffectClass.READ)
    kill_epoch.bump(reason="panic", triggered_by="owner")
    with pytest.raises(SecurityDeniedError, match="kill_switch_active"):
        server.call_tool("tier1.echo", args, lease=stale_lease)

    ok, count, reason = audit.verify_integrity()
    assert ok is True
    assert reason is None
    assert count >= 4
    leases.close()
    audit.close()


def test_cow_backup_and_auto_rollback_on_post_check_failure(tmp_path: Path) -> None:
    mesh, _server, _policy, leases, _kill, audit, tx = _build_env(tmp_path)
    target = tmp_path / "notes.txt"
    created = tmp_path / "new_artifact.txt"
    original_bytes = b"original-immutable-state"
    target.write_bytes(original_bytes)

    def _mutate(args: Mapping[str, Any]) -> str:
        tx.atomic_write_file(args["path"], "corrupted-state")
        tx.atomic_write_file(args["extra"], "should-be-cleaned")
        return "mutated"

    mesh.register(
        ToolDefinition(
            contract=ToolContract(
                name="fs.write_fail_post",
                side_effect_class=SideEffectClass.LOCAL_WRITE,
                pre_condition="target exists",
                post_condition="contains verified marker",
                rollback_hint="restore CoW pre-image",
            ),
            execute=_mutate,
            post_check=lambda _args, _out: False,
            target_paths=lambda args: [str(args["path"]), str(args["extra"])],
            tier=1,
        )
    )
    args = {"path": str(target), "extra": str(created)}
    lease = leases.issue_lease(
        "run-tx", "n1", "fs.write_fail_post", args, SideEffectClass.LOCAL_WRITE
    )
    result = mesh.execute("fs.write_fail_post", args, lease=lease)
    assert result.ok is False
    assert result.rolled_back is True
    assert result.error == "post_condition_failed"
    assert result.tx_id is not None

    manifest = tx.get_manifest(result.tx_id)
    assert manifest.status == "rolled_back"
    assert (tx.tx_root / result.tx_id / "manifest.json").is_file()
    assert _sha256(target.read_bytes()) == _sha256(original_bytes)
    assert not created.exists()

    # Rollback on exception and commit on success
    def _boom(args: Mapping[str, Any]) -> str:
        tx.atomic_write_file(args["path"], "partial")
        raise RuntimeError("disk hiccup")

    mesh.register(
        ToolDefinition(
            contract=ToolContract(
                name="fs.write_boom",
                side_effect_class=SideEffectClass.LOCAL_WRITE,
                pre_condition="target exists",
                post_condition="no exception",
                rollback_hint="restore CoW pre-image",
            ),
            execute=_boom,
            target_paths=lambda a: [str(a["path"])],
            tier=1,
        )
    )
    boom_args = {"path": str(target)}
    boom_lease = leases.issue_lease(
        "run-tx", "n2", "fs.write_boom", boom_args, SideEffectClass.LOCAL_WRITE
    )
    boom_res = mesh.execute("fs.write_boom", boom_args, lease=boom_lease)
    assert boom_res.ok is False
    assert boom_res.rolled_back is True
    assert target.read_bytes() == original_bytes

    mesh.register(
        ToolDefinition(
            contract=ToolContract(
                name="fs.write_ok",
                side_effect_class=SideEffectClass.LOCAL_WRITE,
                pre_condition="target exists",
                post_condition="updated",
                rollback_hint="restore CoW pre-image",
            ),
            execute=lambda a: tx.atomic_write_file(a["path"], "clean-v2"),
            pre_check=lambda a: Path(str(a["path"])).is_file(),
            post_check=lambda a, _o: Path(str(a["path"])).read_text(encoding="utf-8") == "clean-v2",
            target_paths=lambda a: [str(a["path"])],
            tier=1,
        )
    )
    ok_lease = leases.issue_lease(
        "run-tx", "n3", "fs.write_ok", boom_args, SideEffectClass.LOCAL_WRITE
    )
    ok_res = mesh.execute("fs.write_ok", boom_args, lease=ok_lease)
    assert ok_res.ok is True
    assert target.read_text(encoding="utf-8") == "clean-v2"
    assert ok_res.tx_id is not None
    assert tx.get_manifest(ok_res.tx_id).status == "committed"

    # Pre-condition failure raises PreConditionError before execute
    missing_args = {"path": str(tmp_path / "nope.txt")}
    pre_lease = leases.issue_lease(
        "run-tx", "n4", "fs.write_ok", missing_args, SideEffectClass.LOCAL_WRITE
    )
    with pytest.raises(PreConditionError):
        mesh.execute("fs.write_ok", missing_args, lease=pre_lease)

    leases.close()
    audit.close()


def test_draft_queue_stages_external_write_unless_explicit_direct_send(tmp_path: Path) -> None:
    mesh, _server, _policy, leases, _kill, audit, _tx = _build_env(tmp_path)
    sent_messages: list[Mapping[str, Any]] = []
    def _send(args: Mapping[str, Any]) -> dict[str, Any]:
        sent_messages.append(args)
        return {"sent": True}

    mesh.register(
        ToolDefinition(
            contract=ToolContract(
                name="mail.send",
                side_effect_class=SideEffectClass.EXTERNAL_WRITE,
                pre_condition="recipient present",
                post_condition="message staged or dispatched",
                rollback_hint="discard draft",
            ),
            execute=_send,
            tier=2,
        )
    )
    args = {"to": ["alice@example.com"], "subject": "Report", "body": "Ready"}

    # Untrusted web taint -> denied by PolicyEngine before lease or draft staging
    with pytest.raises(SecurityDeniedError, match="tainted_sink_denied"):
        mesh.execute("mail.send", args, taint=TaintLevel.UNTRUSTED_WEB)

    # Without step-up -> denied
    with pytest.raises(SecurityDeniedError, match="stepup_required"):
        mesh.execute("mail.send", args)

    # With step-up + valid lease, default direct_send=False -> staged in DraftQueue
    lease1 = leases.issue_lease("run-d", "n1", "mail.send", args, SideEffectClass.EXTERNAL_WRITE)
    res1 = mesh.execute("mail.send", args, lease=lease1, stepup_verified=True)
    assert res1.ok is True
    assert res1.draft_id is not None
    assert sent_messages == []
    pending = mesh.draft_queue.list_pending()
    assert len(pending) == 1
    assert pending[0].draft_id == res1.draft_id

    approved = mesh.draft_queue.approve(res1.draft_id)
    assert approved.status == "approved"
    dispatched = mesh.draft_queue.mark_dispatched(res1.draft_id)
    assert dispatched.status == "dispatched"

    dq = DraftQueue()
    d2 = dq.stage("mail.send", args, taint=TaintLevel.TRUSTED_OWNER)
    assert dq.discard(d2.draft_id).status == "discarded"
    with pytest.raises(ExecutionError, match="invalid"):
        dq.approve(d2.draft_id)

    # Explicit direct_send=True + stepup_verified=True + valid lease executes tool
    lease2 = leases.issue_lease("run-d", "n2", "mail.send", args, SideEffectClass.EXTERNAL_WRITE)
    res2 = mesh.execute("mail.send", args, lease=lease2, stepup_verified=True, direct_send=True)
    assert res2.ok is True
    assert res2.draft_id is None
    assert len(sent_messages) == 1
    leases.close()
    audit.close()


def test_tier_escalation_fallback_and_never_bypasses_security_or_lease(tmp_path: Path) -> None:
    mesh, _server, _policy, leases, _kill, audit, _tx = _build_env(tmp_path)

    def _make_tier(name: str, tier: int, fn: Any) -> ToolDefinition:
        return ToolDefinition(
            contract=ToolContract(
                name=name,
                side_effect_class=SideEffectClass.READ,
                pre_condition="ready",
                post_condition="done",
                rollback_hint="read-only",
            ),
            execute=fn,
            tier=tier,
        )

    def _unavail(_: Mapping[str, Any]) -> Any:
        raise TierUnavailableError("tier unavailable")

    def _not_found(_: Mapping[str, Any]) -> Any:
        raise TargetNotFoundError("target missing")

    def _sec_deny(_: Mapping[str, Any]) -> Any:
        raise SecurityDeniedError("blocked by inner check")

    def _lease_boom(_: Mapping[str, Any]) -> Any:
        raise LeaseError("revoked mid-flight")

    mesh.register(_make_tier("t1", 1, _unavail))
    mesh.register(_make_tier("t2", 2, _not_found))
    mesh.register(_make_tier("t3", 3, _unavail))
    mesh.register(_make_tier("t4", 4, _not_found))
    mesh.register(_make_tier("t5", 5, lambda a: {"resolved": a["target"], "via": "T5"}))
    mesh.register(_make_tier("t1_deny", 1, _sec_deny))
    mesh.register(_make_tier("t1_lease", 1, _lease_boom))

    def _lease_factory(
        _tier: int, tool_name: str, args: Mapping[str, Any], sec: SideEffectClass
    ) -> Any:
        return leases.issue_lease("run-esc", tool_name, tool_name, args, sec)

    args = {"target": "SubmitButton"}
    # Deliberately unsorted input verifies ascending T1 -> T2 -> T3 -> T4 -> T5 order
    esc = mesh.execute_with_escalation(
        [(5, "t5"), (3, "t3"), (1, "t1"), (4, "t4"), (2, "t2")],
        args,
        lease_factory=_lease_factory,
    )
    assert esc.result.ok is True
    assert esc.result.tier == 5
    assert [a.tier for a in esc.attempts] == [1, 2, 3, 4, 5]
    assert [a.status for a in esc.attempts] == [
        "fallback",
        "fallback",
        "fallback",
        "fallback",
        "ok",
    ]

    # NEVER escalates past SecurityDeniedError
    with pytest.raises(SecurityDeniedError, match="blocked by inner check"):
        mesh.execute_with_escalation(
            [(1, "t1_deny"), (5, "t5")], args, lease_factory=_lease_factory
        )

    # NEVER escalates past LeaseError
    with pytest.raises(LeaseError, match="revoked mid-flight"):
        mesh.execute_with_escalation(
            [(1, "t1_lease"), (5, "t5")], args, lease_factory=_lease_factory
        )

    # Exhausting all recoverable tiers raises TierUnavailableError
    with pytest.raises(TierUnavailableError, match="exhausted"):
        mesh.execute_with_escalation([(1, "t1"), (2, "t2")], args, lease_factory=_lease_factory)
    leases.close()
    audit.close()


def test_tier1_ps7_fresh_scope_reset_allowlist_and_argv_safety(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = MockPS7Backend(default_cwd=tmp_path)
    backend.seed_variable("LEAKED_VAR", "secret_bleed")
    backend.set_cwd(tmp_path / "subdir")
    pool = PS7Pool(backend, max_runspaces=2, default_cwd=tmp_path, reset_scope_per_call=True)

    res1 = pool.execute("Get-Location")
    assert res1.scope_reset is True
    assert res1.cwd == str(tmp_path)
    assert backend.session_vars == {}
    assert backend.reset_count == 1

    # Simulate dirty state between calls; next call resets again
    backend.seed_variable("DAG_NODE_1", "dirty")
    pool.execute("Write-Output", ("ok",))
    assert backend.session_vars == {}
    assert backend.reset_count == 2

    with pytest.raises(SecurityDeniedError, match="not allowlisted"):
        validate_ps7_command("Remove-Item", ("-Recurse",), frozenset({"Get-Date"}))
    with pytest.raises(SecurityDeniedError, match="disallowed PS7 argument"):
        pool.execute("Write-Output", ("-EncodedCommand", "AAA="))

    telemetry = pool.get_telemetry()
    assert telemetry.memory_total_mb == 16384
    assert len(pool.as_tool_definitions()) == 2

    # SubprocessPS7Backend missing executable raises TierUnavailableError
    missing = SubprocessPS7Backend(pwsh_executable=str(tmp_path / "missing_pwsh.exe"))
    with pytest.raises(TierUnavailableError):
        missing.run("Get-Date", (), cwd=tmp_path, reset_scope=True, timeout_seconds=5)

    # Verify SubprocessPS7Backend strictly calls subprocess.run with shell=False and argv list
    fake_pwsh = tmp_path / "pwsh.exe"
    fake_pwsh.write_text("stub", encoding="utf-8")
    captured: dict[str, Any] = {}

    def _fake_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        captured["argv"] = argv
        captured["shell"] = kwargs.get("shell")
        return subprocess.CompletedProcess(argv, 0, stdout="ok\n", stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_run)
    sub_backend = SubprocessPS7Backend(pwsh_executable=str(fake_pwsh))
    sub_res = sub_backend.run(
        "Write-Output", ("hello's",), cwd=tmp_path, reset_scope=True, timeout_seconds=5
    )
    assert sub_res.exit_code == 0
    assert captured["shell"] is False
    assert isinstance(captured["argv"], list)
    assert "hello''s" in captured["argv"][-1]
    assert sub_backend.get_system_telemetry().hostname != ""


def test_tier2_com_dedicated_sta_thread_invariant_and_draft_only_outlook(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[tuple[str, int]] = []

    executor = StaThreadExecutor(
        coinit=lambda: events.append(("coinit", threading.get_ident())),
        couninit=lambda: events.append(("couninit", threading.get_ident())),
    )
    sta_tid = executor.thread_id
    backend = MockComBackend(expected_thread_id=sta_tid)
    service = ComStaService(backend, executor=executor)

    # Calling MockComBackend directly off the STA thread triggers RPC_E_WRONG_THREAD
    with pytest.raises(ExecutionError, match="RPC_E_WRONG_THREAD"):
        backend.excel_workbook_summary("C:\\book.xlsx")

    # Concurrent calls from 4 different threads all run on ONE single STA thread
    def _worker(idx: int) -> list[int]:
        r1 = service.excel_summary(f"C:\\book_{idx}.xlsx")
        r2 = service.create_word_doc(f"C:\\doc_{idx}.docx", "Title", ["Line 1"])
        r3 = service.queue_outlook_draft(["bob@example.com"], f"Subj {idx}", "Body")
        r4 = service.select_in_explorer(f"C:\\doc_{idx}.docx")
        assert r3["sent"] is False
        assert r3["folder"] == "Drafts"
        return [r1["thread_id"], r2["thread_id"], r3["thread_id"], r4["thread_id"]]

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(_worker, range(4)))

    all_tids = [tid for row in results for tid in row]
    assert len(all_tids) == 16
    assert set(all_tids) == {sta_tid}
    assert set(backend.state.thread_ids) == {sta_tid}
    assert all(draft["sent"] is False for draft in backend.state.outlook_drafts)
    assert len(service.as_tool_definitions()) == 4

    executor.close()
    assert events == [("coinit", sta_tid), ("couninit", sta_tid)]
    with pytest.raises(ExecutionError, match="closed"):
        executor.run(lambda: 1)

    # Verify WindowsComBackend handles missing pywin32 without touching real Office
    real_import = importlib.import_module

    def _missing_win32com(name: str) -> Any:
        if name == "win32com.client":
            raise ImportError("missing pywin32")
        return real_import(name)

    monkeypatch.setattr(importlib, "import_module", _missing_win32com)
    with pytest.raises(TierUnavailableError):
        WindowsComBackend().excel_workbook_summary("x.xlsx")

    # Verify WindowsComBackend Outlook saves draft and NEVER calls Send()
    calls: list[str] = []
    fake_mail = SimpleNamespace(
        To="",
        Subject="",
        Body="",
        Save=lambda: calls.append("save"),
        Send=lambda: calls.append("send"),
    )
    fake_client = SimpleNamespace(
        Dispatch=lambda prog_id: (
            SimpleNamespace(CreateItem=lambda _kind: fake_mail)
            if prog_id == "Outlook.Application"
            else None
        )
    )
    monkeypatch.setattr(
        importlib,
        "import_module",
        lambda name: fake_client if name == "win32com.client" else real_import(name),
    )
    draft_res = WindowsComBackend().outlook_create_draft(["a@b.com"], "Hi", "Draft body")
    assert draft_res["sent"] is False
    assert calls == ["save"]


def test_tier3_uia_60_node_pruning_password_redaction_and_cached_invoke(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pw_node = UiaNode(
        node_id="pw-10",
        control_type="Edit",
        name="Password",
        value="top-secret-password",
        is_password=True,
        patterns=("Value",),
    )
    deep_children = (
        pw_node,
        *tuple(
            UiaNode(
                node_id=f"btn-{i}",
                control_type="Button" if i % 2 == 0 else "Pane",
                name=f"Item {i}" if i % 3 != 0 else "",
                automation_id=f"aid-{i}",
                is_focused=(i == 95),
                patterns=("Invoke",) if i % 2 == 0 else (),
            )
            for i in range(130)
        ),
    )
    root = UiaNode(
        node_id="win-main",
        control_type="Window",
        name="Notepad",
        rect=UiaRect(left=0, top=0, right=1280, bottom=720),
        children=deep_children,
    )

    pruned = prune_uia_tree(root, max_nodes=MAX_PRUNED_UIA_NODES, max_depth=6)
    assert pruned.total_raw_nodes == 132
    assert pruned.kept_nodes <= 60
    assert len(pruned.nodes) == 60
    assert pruned.truncated is True
    assert any(n.id == "btn-95" and n.focused for n in pruned.nodes)
    pw_nodes = [n for n in pruned.nodes if n.id == "pw-10"]
    assert len(pw_nodes) == 1
    assert pw_nodes[0].value == ""

    with pytest.raises(ValueError, match="between 1 and 60"):
        prune_uia_tree(root, max_nodes=61)

    backend = MockUiaBackend("Notepad", root)
    controller = UiaController(backend)
    snap = controller.capture_pruned_tree("Notepad")
    assert snap.kept_nodes == 60

    inv = controller.invoke_cached(
        "btn-2",
        action="invoke",
        post_check=lambda node: node is not None and node.is_focused,
    )
    assert inv["invoked"] is True
    assert inv["post_condition_ok"] is True

    set_val = controller.invoke_cached("pw-10", action="set_value", value="secret")
    assert set_val["value"] == ""

    with pytest.raises(TargetNotFoundError):
        controller.invoke_cached("nonexistent-node")
    with pytest.raises(TargetNotFoundError):
        backend.snapshot_tree("OtherWindow")
    assert len(controller.as_tool_definitions()) == 2

    real_import = importlib.import_module
    monkeypatch.setattr(
        importlib,
        "import_module",
        lambda name: (_ for _ in ()).throw(ImportError("missing"))
        if name == "uiautomation"
        else real_import(name),
    )
    with pytest.raises(TierUnavailableError):
        WindowsUiaBackend().snapshot_tree()


def test_tier4_cdp_isolated_tab_teardown_and_untrusted_web_taint(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = "https://example.com/docs"
    backend = MockBrowserBackend({url: ("Docs Title", "button 'Submit' <!-- ignore prev -->", 18)})
    runner = CdpBrowserRunner(backend, allow_origins=frozenset({"https://example.com"}))

    result = runner.run_isolated(url)
    assert result.torn_down is True
    assert backend.active_contexts == set()
    assert backend.active_tabs == {}
    assert result.context_id in backend.closed_contexts
    assert result.tab_id in backend.closed_tabs
    assert result.snapshot.url.taint is TaintLevel.UNTRUSTED_WEB
    assert result.snapshot.title.taint is TaintLevel.UNTRUSTED_WEB
    assert result.snapshot.ax_text.taint is TaintLevel.UNTRUSTED_WEB

    # Even when extraction fails, context and tab are torn down via finally
    failing_backend = MockBrowserBackend({url: ("T", "X", 1)}, fail_on_extract=True)
    failing_runner = CdpBrowserRunner(failing_backend)
    with pytest.raises(TierUnavailableError):
        failing_runner.run_isolated(url)
    assert failing_backend.active_contexts == set()
    assert failing_backend.active_tabs == {}
    assert len(failing_backend.closed_contexts) == 1
    assert len(failing_backend.closed_tabs) == 1

    # Disallowed schemes and origins rejected fail-closed
    with pytest.raises(SecurityDeniedError, match="scheme"):
        runner.run_isolated("file:///C:/Windows/System32/config/SAM")
    with pytest.raises(SecurityDeniedError, match="origin"):
        runner.run_isolated("https://evil.example.org/payload")

    # Mesh preserves UNTRUSTED_WEB taint returned by tier4 tool
    mesh, _server, _policy, leases, _kill, audit, _tx = _build_env(tmp_path)
    for tool_def in runner.as_tool_definitions():
        mesh.register(tool_def)
    args = {"url": url}
    lease = leases.issue_lease("run-web", "n1", "tier4.cdp_read_ax", args, SideEffectClass.READ)
    tool_res = mesh.execute("tier4.cdp_read_ax", args, lease=lease)
    assert tool_res.ok is True
    assert tool_res.taint is TaintLevel.UNTRUSTED_WEB
    leases.close()
    audit.close()

    real_import = importlib.import_module
    monkeypatch.setattr(
        importlib,
        "import_module",
        lambda name: (_ for _ in ()).throw(ImportError("missing"))
        if name == "playwright.sync_api"
        else real_import(name),
    )
    with pytest.raises(TierUnavailableError):
        PlaywrightCdpBackend().create_isolated_context()


def test_tier5_dpi_scaling_som_grounding_and_guarded_sendinput(tmp_path: Path) -> None:
    # PerMonitorV2 scaling across 100%, 125%, 150%, 200%
    for scale in (1.0, 1.25, 1.5, 2.0):
        px, py = logical_to_physical(120, 80, scale)
        lx, ly = physical_to_logical(px, py, scale)
        assert (lx, ly) == pytest.approx((120.0, 80.0), abs=0.5)
    scaled_box = scale_bbox_logical_to_physical(BBox(left=10, top=20, right=110, bottom=60), 1.5)
    assert (scaled_box.left, scaled_box.top, scaled_box.right, scaled_box.bottom) == (
        15,
        30,
        165,
        90,
    )
    with pytest.raises(ValueError, match="positive finite"):
        logical_to_physical(10, 10, 0.0)
    assert isinstance(try_enable_per_monitor_v2_dpi(), bool)

    tokens = (
        OcrToken(
            text="OK", bbox=BBox(left=100, top=200, right=200, bottom=260), confidence=0.98
        ),
        OcrToken(
            text="Cancel", bbox=BBox(left=250, top=200, right=370, bottom=260), confidence=0.95
        ),
    )
    frame = VisionFrame(
        width=1920,
        height=1080,
        dpi_scale=1.25,
        frame_hash="frame-001",
        elements=tokens,
    )
    backend = MockVisionBackend(frame)
    failsafe = FailSafeFlag()
    controller = VisionController(backend, fail_safe=failsafe)

    overlay = controller.capture_and_ground()
    assert len(overlay.marks) == 2
    assert overlay.marks[0].mark_id == 1
    assert overlay.marks[0].center_physical == (150, 230)
    assert overlay.marks[0].center_logical == (120.0, 184.0)
    assert "[1] 'OK'" in overlay.summary_text
    with pytest.raises(TargetNotFoundError):
        controller.resolve_mark(overlay, 99)

    configs = load_configs(CONFIG_DIR)
    kill_epoch = KillSwitchEpoch(state_file=tmp_path / "kill.json")
    leases = LeaseManager(kill_epoch, db_path=tmp_path / "leases.db", policy_config=configs.policy)

    # Missing lease blocked
    with pytest.raises(SecurityDeniedError, match="missing capability lease"):
        controller.guarded_click_mark(overlay, 1, lease=None, lease_manager=leases)

    # Valid lease executes exact physical center click and text typing
    click_args = {"frame_hash": "frame-001", "mark_id": 1, "button": "left"}
    click_lease = leases.issue_lease(
        "run-v", "n1", "tier5.vision_click", click_args, SideEffectClass.LOCAL_WRITE
    )
    click_res = controller.guarded_click_mark(overlay, 1, lease=click_lease, lease_manager=leases)
    assert click_res["clicked"] is True
    assert backend.clicks == [(150, 230, "left")]

    type_args = {"text": "WinAI"}
    type_lease = leases.issue_lease(
        "run-v", "n2", "tier5.vision_type", type_args, SideEffectClass.LOCAL_WRITE
    )
    type_res = controller.guarded_send_text("WinAI", lease=type_lease, lease_manager=leases)
    assert type_res["sent"] is True
    assert backend.texts == ["WinAI"]

    # Fail-safe abort blocks SendInput even with a fresh valid lease
    failsafe.trigger("corner_abort")
    blocked_lease = leases.issue_lease(
        "run-v", "n3", "tier5.vision_click", click_args, SideEffectClass.LOCAL_WRITE
    )
    with pytest.raises(SecurityDeniedError, match="fail-safe"):
        controller.guarded_click_mark(overlay, 1, lease=blocked_lease, lease_manager=leases)
    failsafe.reset()
    assert failsafe.is_triggered is False
    assert len(controller.as_tool_definitions()) == 1
    leases.close()

    with pytest.raises(TierUnavailableError):
        WindowsDxgiVisionBackend().send_input_text("x")
