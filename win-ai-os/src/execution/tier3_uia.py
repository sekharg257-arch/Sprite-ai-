"""Tier 3 UIA2 automation with 60-node pruned AX tree serializer and cached invocation."""

from __future__ import annotations

import importlib
from abc import ABC, abstractmethod
from collections import deque
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from common.schemas import SideEffectClass, ToolContract
from execution.mcp_mesh import TargetNotFoundError, TierUnavailableError, ToolDefinition

MAX_PRUNED_UIA_NODES = 60
DEFAULT_MAX_DEPTH = 6

INTERACTIVE_CONTROL_TYPES: frozenset[str] = frozenset(
    {
        "Button",
        "Edit",
        "ComboBox",
        "CheckBox",
        "RadioButton",
        "Hyperlink",
        "ListItem",
        "MenuItem",
        "TabItem",
        "TreeItem",
        "SplitButton",
        "Slider",
        "Document",
    }
)
INTERACTIVE_PATTERNS: frozenset[str] = frozenset(
    {"Invoke", "Value", "Toggle", "SelectionItem", "ExpandCollapse", "RangeValue"}
)


class _FrozenModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class UiaRect(_FrozenModel):
    """Immutable screen bounding box for a UI Automation element."""

    left: int
    top: int
    right: int
    bottom: int


class UiaNode(_FrozenModel):
    """Immutable UI Automation node snapshot."""

    node_id: str = Field(min_length=1, max_length=128)
    control_type: str = Field(min_length=1, max_length=64)
    name: str = ""
    automation_id: str = ""
    value: str = ""
    rect: UiaRect | None = None
    is_enabled: bool = True
    is_focused: bool = False
    is_password: bool = False
    patterns: tuple[str, ...] = ()
    children: tuple[UiaNode, ...] = ()


class PrunedUiaNode(_FrozenModel):
    """Compact serialized UIA node keeping LLM token footprint strictly bounded."""

    id: str
    role: str
    name: str
    automation_id: str
    depth: int
    focused: bool
    enabled: bool
    rect: UiaRect | None = None
    patterns: tuple[str, ...] = ()
    value: str = ""


class PrunedUiaTree(_FrozenModel):
    """Pruned accessibility tree strictly bounded to <= 60 nodes."""

    window_title: str
    total_raw_nodes: int
    kept_nodes: int
    truncated: bool
    nodes: tuple[PrunedUiaNode, ...]


def _is_interactive(node: UiaNode) -> bool:
    if node.control_type in INTERACTIVE_CONTROL_TYPES:
        return True
    return any(pattern in INTERACTIVE_PATTERNS for pattern in node.patterns)


def _node_priority(node: UiaNode) -> int:
    if node.is_focused:
        return 0
    if node.is_enabled and _is_interactive(node):
        return 1
    if node.name.strip():
        return 2
    return 3


def _collect_candidates(
    root: UiaNode,
    max_depth: int,
) -> tuple[int, list[tuple[int, int, int, UiaNode]]]:
    total = 0
    candidates: list[tuple[int, int, int, UiaNode]] = []
    queue: deque[tuple[UiaNode, int]] = deque([(root, 0)])
    order = 0
    while queue:
        node, depth = queue.popleft()
        total += 1
        priority = _node_priority(node)
        if depth <= max_depth and (priority < 3 or depth == 0):
            candidates.append((priority, depth, order, node))
        order += 1
        if depth < max_depth:
            for child in node.children:
                queue.append((child, depth + 1))
        else:
            for child in node.children:
                total += _count_subtree(child)
    return total, candidates


def _count_subtree(node: UiaNode) -> int:
    count = 1
    for child in node.children:
        count += _count_subtree(child)
    return count


def prune_uia_tree(
    root: UiaNode,
    max_nodes: int = MAX_PRUNED_UIA_NODES,
    max_depth: int = DEFAULT_MAX_DEPTH,
    *,
    window_title: str = "",
) -> PrunedUiaTree:
    """Serialize a compact pruned AX tree keeping <= max_nodes (hard ceiling 60)."""
    if max_nodes < 1 or max_nodes > MAX_PRUNED_UIA_NODES:
        raise ValueError(f"max_nodes must be between 1 and {MAX_PRUNED_UIA_NODES}")
    if max_depth < 0:
        raise ValueError("max_depth must be >= 0")

    total_raw, candidates = _collect_candidates(root, max_depth)
    candidates.sort(key=lambda entry: (entry[0], entry[1], entry[2]))
    selected = candidates[:max_nodes]
    selected.sort(key=lambda entry: entry[2])

    pruned_nodes = tuple(
        PrunedUiaNode(
            id=node.node_id,
            role=node.control_type,
            name=node.name[:160],
            automation_id=node.automation_id[:96],
            depth=depth,
            focused=node.is_focused,
            enabled=node.is_enabled,
            rect=node.rect,
            patterns=node.patterns,
            value="" if node.is_password else node.value[:160],
        )
        for _, depth, _, node in selected
    )
    return PrunedUiaTree(
        window_title=window_title or root.name,
        total_raw_nodes=total_raw,
        kept_nodes=len(pruned_nodes),
        truncated=len(pruned_nodes) < total_raw,
        nodes=pruned_nodes,
    )


class UiaBackend(ABC):
    """Abstract Tier 3 UI Automation backend."""

    @abstractmethod
    def snapshot_tree(self, window_title: str | None = None) -> tuple[str, UiaNode]:
        """Return (window_title, root_node) for the target window."""

    @abstractmethod
    def invoke_node(self, node_id: str, action: str = "invoke", value: str | None = None) -> bool:
        """Invoke an action (invoke, set_value, toggle) on a cached UIA node."""

    @abstractmethod
    def get_node(self, node_id: str) -> UiaNode | None:
        """Fetch current node state by node_id for post-condition verification."""


def _flatten_nodes(root: UiaNode, out: dict[str, UiaNode]) -> None:
    out[root.node_id] = root
    for child in root.children:
        _flatten_nodes(child, out)


class MockUiaBackend(UiaBackend):
    """Deterministic in-memory UIA backend supporting state updates and invocation logs."""

    def __init__(self, window_title: str, root: UiaNode) -> None:
        self._window_title = window_title
        self._root = root
        self._nodes: dict[str, UiaNode] = {}
        _flatten_nodes(root, self._nodes)
        self.invocations: list[tuple[str, str, str | None]] = []

    def snapshot_tree(self, window_title: str | None = None) -> tuple[str, UiaNode]:
        if window_title is not None and window_title != self._window_title:
            raise TargetNotFoundError(f"window not found: {window_title}")
        return self._window_title, self._root

    def invoke_node(self, node_id: str, action: str = "invoke", value: str | None = None) -> bool:
        node = self._nodes.get(node_id)
        if node is None:
            raise TargetNotFoundError(f"UIA node not found: {node_id}")
        if not node.is_enabled:
            return False
        self.invocations.append((node_id, action, value))
        if action == "set_value" and value is not None:
            self._nodes[node_id] = node.model_copy(update={"value": value, "is_focused": True})
        elif action == "invoke":
            self._nodes[node_id] = node.model_copy(update={"is_focused": True})
        return True

    def get_node(self, node_id: str) -> UiaNode | None:
        return self._nodes.get(node_id)


class WindowsUiaBackend(UiaBackend):
    """Windows UIA adapter lazily importing uiautomation/comtypes."""

    def _require_uia(self) -> Any:
        try:
            return importlib.import_module("uiautomation")
        except ImportError as exc:
            raise TierUnavailableError("uiautomation package not installed") from exc

    def snapshot_tree(self, window_title: str | None = None) -> tuple[str, UiaNode]:
        auto = self._require_uia()
        ctrl = (
            auto.WindowControl(Name=window_title)
            if window_title is not None
            else auto.GetForegroundControl()
        )
        if ctrl is None or not ctrl.Exists(0, 0):
            raise TargetNotFoundError(f"UIA window not found: {window_title or 'foreground'}")
        node = self._convert_control(ctrl, "root", 0)
        return str(ctrl.Name or ""), node

    def _convert_control(self, ctrl: Any, node_id: str, depth: int) -> UiaNode:
        rect = ctrl.BoundingRectangle
        children = (
            tuple(
                self._convert_control(child, f"{node_id}.{idx}", depth + 1)
                for idx, child in enumerate(ctrl.GetChildren()[:MAX_PRUNED_UIA_NODES])
            )
            if depth < DEFAULT_MAX_DEPTH
            else ()
        )
        return UiaNode(
            node_id=node_id,
            control_type=str(ctrl.ControlTypeName or "Custom").replace("Control", ""),
            name=str(ctrl.Name or ""),
            automation_id=str(ctrl.AutomationId or ""),
            rect=UiaRect(left=rect.left, top=rect.top, right=rect.right, bottom=rect.bottom),
            is_enabled=bool(ctrl.IsEnabled),
            is_focused=bool(ctrl.HasKeyboardFocus),
            is_password=bool(getattr(ctrl, "IsPassword", False)),
            children=children,
        )

    def invoke_node(self, node_id: str, action: str = "invoke", value: str | None = None) -> bool:
        self._require_uia()
        raise TierUnavailableError(
            f"direct Windows UIA handle invocation requires active cache for {node_id} ({action})"
            + ("" if value is None else " with value")
        )

    def get_node(self, node_id: str) -> UiaNode | None:
        self._require_uia()
        del node_id
        return None


class UiaController:
    """Element-cached Tier 3 UIA controller with pruned serialization and post-checks."""

    def __init__(self, backend: UiaBackend) -> None:
        self._backend = backend
        self._cache: dict[str, UiaNode] = {}

    def capture_pruned_tree(
        self,
        window_title: str | None = None,
        *,
        max_nodes: int = MAX_PRUNED_UIA_NODES,
        max_depth: int = DEFAULT_MAX_DEPTH,
    ) -> PrunedUiaTree:
        """Snapshot the active window, refresh element cache, and return <=60-node AX tree."""
        title, root = self._backend.snapshot_tree(window_title)
        fresh_cache: dict[str, UiaNode] = {}
        _flatten_nodes(root, fresh_cache)
        self._cache = fresh_cache
        return prune_uia_tree(root, max_nodes=max_nodes, max_depth=max_depth, window_title=title)

    def invoke_cached(
        self,
        node_id: str,
        *,
        action: str = "invoke",
        value: str | None = None,
        post_check: Callable[[UiaNode | None], bool] | None = None,
    ) -> dict[str, Any]:
        """Invoke an element from cache and verify an optional post-condition predicate."""
        if node_id not in self._cache:
            raise TargetNotFoundError(f"node_id not in UIA cache: {node_id}")
        ok = self._backend.invoke_node(node_id, action=action, value=value)
        refreshed = self._backend.get_node(node_id)
        if refreshed is not None:
            self._cache[node_id] = refreshed
        post_ok = True if post_check is None else post_check(refreshed)
        return {
            "node_id": node_id,
            "action": action,
            "invoked": ok,
            "post_condition_ok": post_ok,
            "value": "" if (refreshed is None or refreshed.is_password) else refreshed.value,
        }

    def as_tool_definitions(self) -> tuple[ToolDefinition, ...]:
        """Expose Tier 3 UIA tools ready to register on ExecutionMesh."""
        snap = ToolDefinition(
            contract=ToolContract(
                name="tier3.uia_snapshot",
                side_effect_class=SideEffectClass.READ,
                pre_condition="target desktop window exists",
                post_condition="pruned AX tree has <= 60 nodes and password fields stripped",
                rollback_hint="read-only accessibility snapshot",
            ),
            execute=lambda args: self.capture_pruned_tree(
                None if args.get("window_title") is None else str(args["window_title"]),
                max_nodes=int(args.get("max_nodes", MAX_PRUNED_UIA_NODES)),
                max_depth=int(args.get("max_depth", DEFAULT_MAX_DEPTH)),
            ).model_dump(mode="json"),
            tier=3,
        )
        invoke = ToolDefinition(
            contract=ToolContract(
                name="tier3.uia_invoke",
                side_effect_class=SideEffectClass.LOCAL_WRITE,
                pre_condition="node_id present in refreshed UIA element cache",
                post_condition="node action succeeded and post_condition_ok is True",
                rollback_hint="manual UI undo or window revert",
            ),
            execute=lambda args: self.invoke_cached(
                str(args["node_id"]),
                action=str(args.get("action", "invoke")),
                value=None if args.get("value") is None else str(args["value"]),
            ),
            post_check=lambda _args, res: bool(
                isinstance(res, dict) and res.get("invoked") and res.get("post_condition_ok")
            ),
            tier=3,
        )
        return (snap, invoke)
