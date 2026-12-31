"""Tier 5 DXGI/OCR vision fallback with PerMonitorV2 DPI scaling and Set-of-Mark grounding."""

from __future__ import annotations

import ctypes
import importlib
import math
import sys
import threading
from abc import ABC, abstractmethod
from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from common.schemas import SideEffectClass, ToolContract
from execution.mcp_mesh import (
    SecurityDeniedError,
    TargetNotFoundError,
    TierUnavailableError,
    ToolDefinition,
)
from security.lease_manager import LeaseManager, SignedLease

DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4


class _FrozenModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class BBox(_FrozenModel):
    """Axis-aligned pixel bounding box."""

    left: int
    top: int
    right: int
    bottom: int

    @model_validator(mode="after")
    def _validate_bounds(self) -> BBox:
        if self.right < self.left or self.bottom < self.top:
            raise ValueError("bbox right/bottom must be >= left/top")
        return self

    @property
    def center(self) -> tuple[int, int]:
        """Integer midpoint (x, y) inside this bounding box."""
        return ((self.left + self.right) // 2, (self.top + self.bottom) // 2)


class OcrToken(_FrozenModel):
    """Single OCR text token and bounding box extracted on CPU."""

    text: str = Field(min_length=1, max_length=256)
    bbox: BBox
    confidence: float = Field(ge=0.0, le=1.0)


class SomElement(_FrozenModel):
    """Numbered Set-of-Mark grounded target carrying physical and logical coordinates."""

    mark_id: int = Field(ge=1)
    label: str
    bbox_physical: BBox
    bbox_logical: tuple[float, float, float, float]
    center_physical: tuple[int, int]
    center_logical: tuple[float, float]
    confidence: float = Field(ge=0.0, le=1.0)


class VisionFrame(_FrozenModel):
    """Captured desktop frame metadata (no raw screenshot persisted to disk)."""

    width: int = Field(ge=1)
    height: int = Field(ge=1)
    dpi_scale: float = Field(gt=0.0)
    frame_hash: str = Field(min_length=8)
    elements: tuple[OcrToken, ...] = ()


class SomOverlay(_FrozenModel):
    """Set-of-Mark annotated grounding index produced from a VisionFrame."""

    frame_hash: str
    dpi_scale: float
    marks: tuple[SomElement, ...]
    summary_text: str


def _validate_dpi_scale(dpi_scale: float) -> float:
    if not math.isfinite(dpi_scale) or dpi_scale <= 0.0:
        raise ValueError("dpi_scale must be a positive finite float")
    return dpi_scale


def logical_to_physical(x: float, y: float, dpi_scale: float) -> tuple[int, int]:
    """Convert PerMonitorV2 logical DIP coordinates into physical pixel coordinates."""
    scale = _validate_dpi_scale(dpi_scale)
    return (round(x * scale), round(y * scale))


def physical_to_logical(x: int, y: int, dpi_scale: float) -> tuple[float, float]:
    """Convert physical pixel coordinates into PerMonitorV2 logical DIP coordinates."""
    scale = _validate_dpi_scale(dpi_scale)
    return (round(x / scale, 2), round(y / scale, 2))


def scale_bbox_logical_to_physical(bbox: BBox, dpi_scale: float) -> BBox:
    """Scale a logical bounding box into physical pixel coordinates."""
    left, top = logical_to_physical(bbox.left, bbox.top, dpi_scale)
    right, bottom = logical_to_physical(bbox.right, bbox.bottom, dpi_scale)
    return BBox(left=left, top=top, right=right, bottom=bottom)


def try_enable_per_monitor_v2_dpi() -> bool:
    """Best-effort Windows SetProcessDpiAwarenessContext(PerMonitorV2); False off-Windows."""
    if sys.platform != "win32":
        return False
    try:
        user32 = ctypes.windll.user32
        user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user32.SetProcessDpiAwarenessContext.restype = ctypes.c_bool
        return bool(
            user32.SetProcessDpiAwarenessContext(
                ctypes.c_void_p(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)
            )
        )
    except (AttributeError, OSError):
        return False


class FailSafeFlag:
    """Thread-safe emergency abort flag guarding Tier 5 SendInput calls."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._triggered = False
        self._reason = ""

    def trigger(self, reason: str = "failsafe_triggered") -> None:
        """Trip the fail-safe abort flag, immediately blocking SendInput."""
        with self._lock:
            self._triggered = True
            self._reason = reason

    def reset(self) -> None:
        """Explicitly clear the fail-safe abort flag."""
        with self._lock:
            self._triggered = False
            self._reason = ""

    @property
    def is_triggered(self) -> bool:
        """Return True if SendInput is currently aborted."""
        with self._lock:
            return self._triggered

    @property
    def reason(self) -> str:
        """Return the last fail-safe trigger reason."""
        with self._lock:
            return self._reason


class VisionBackend(ABC):
    """Abstract Tier 5 DXGI capture, CPU OCR, and guarded SendInput backend."""

    @abstractmethod
    def capture_frame(self) -> VisionFrame:
        """Capture current desktop frame metadata in memory."""

    @abstractmethod
    def run_ocr(self, frame: VisionFrame) -> tuple[OcrToken, ...]:
        """Run CPU-only OCR over frame."""

    @abstractmethod
    def send_input_click(
        self,
        x_physical: int,
        y_physical: int,
        *,
        button: Literal["left", "right"] = "left",
    ) -> bool:
        """Inject a mouse click at physical pixel coordinates."""

    @abstractmethod
    def send_input_text(self, text: str) -> bool:
        """Inject unicode keystrokes into the currently focused window."""


class MockVisionBackend(VisionBackend):
    """Deterministic vision backend recording SendInput clicks/text for offline tests."""

    def __init__(self, frame: VisionFrame, ocr_tokens: tuple[OcrToken, ...] | None = None) -> None:
        self._frame = frame
        self._ocr_tokens = ocr_tokens if ocr_tokens is not None else frame.elements
        self.clicks: list[tuple[int, int, str]] = []
        self.texts: list[str] = []

    def capture_frame(self) -> VisionFrame:
        return self._frame

    def run_ocr(self, frame: VisionFrame) -> tuple[OcrToken, ...]:
        del frame
        return self._ocr_tokens

    def send_input_click(
        self,
        x_physical: int,
        y_physical: int,
        *,
        button: Literal["left", "right"] = "left",
    ) -> bool:
        self.clicks.append((x_physical, y_physical, button))
        return True

    def send_input_text(self, text: str) -> bool:
        self.texts.append(text)
        return True


class WindowsDxgiVisionBackend(VisionBackend):
    """Windows DXGI/OCR/SendInput adapter stub (lazy optional native imports)."""

    def _require_dxcam(self) -> Any:
        try:
            return importlib.import_module("dxcam")
        except ImportError as exc:
            raise TierUnavailableError("dxcam not installed for Tier 5 DXGI capture") from exc

    def capture_frame(self) -> VisionFrame:
        self._require_dxcam()
        raise TierUnavailableError("DXGI live desktop capture disabled in headless mode")

    def run_ocr(self, frame: VisionFrame) -> tuple[OcrToken, ...]:
        del frame
        raise TierUnavailableError("CPU OCR backend not configured")

    def send_input_click(
        self,
        x_physical: int,
        y_physical: int,
        *,
        button: Literal["left", "right"] = "left",
    ) -> bool:
        del x_physical, y_physical, button
        raise TierUnavailableError("SendInput disabled without active desktop session")

    def send_input_text(self, text: str) -> bool:
        del text
        raise TierUnavailableError("SendInput disabled without active desktop session")


def build_som_overlay(
    frame: VisionFrame,
    tokens: tuple[OcrToken, ...],
    *,
    dpi_scale_override: float | None = None,
) -> SomOverlay:
    """Assign numbered Set-of-Mark IDs with physical and logical coordinates."""
    scale = _validate_dpi_scale(dpi_scale_override if dpi_scale_override else frame.dpi_scale)
    marks: list[SomElement] = []
    summary_lines: list[str] = []
    for idx, token in enumerate(tokens, start=1):
        cx_phys, cy_phys = token.bbox.center
        cx_log, cy_log = physical_to_logical(cx_phys, cy_phys, scale)
        l_left, l_top = physical_to_logical(token.bbox.left, token.bbox.top, scale)
        l_right, l_bottom = physical_to_logical(token.bbox.right, token.bbox.bottom, scale)
        marks.append(
            SomElement(
                mark_id=idx,
                label=token.text,
                bbox_physical=token.bbox,
                bbox_logical=(l_left, l_top, l_right, l_bottom),
                center_physical=(cx_phys, cy_phys),
                center_logical=(cx_log, cy_log),
                confidence=token.confidence,
            )
        )
        summary_lines.append(f"[{idx}] {token.text!r} @phys=({cx_phys},{cy_phys})")
    return SomOverlay(
        frame_hash=frame.frame_hash,
        dpi_scale=scale,
        marks=tuple(marks),
        summary_text="\n".join(summary_lines),
    )


class VisionController:
    """Tier 5 Set-of-Mark grounder enforcing lease checks and fail-safe abort on SendInput."""

    def __init__(
        self,
        backend: VisionBackend,
        *,
        fail_safe: FailSafeFlag | None = None,
    ) -> None:
        self._backend = backend
        self._fail_safe = fail_safe if fail_safe is not None else FailSafeFlag()

    @property
    def fail_safe(self) -> FailSafeFlag:
        """Fail-safe abort flag checked before every SendInput invocation."""
        return self._fail_safe

    def capture_and_ground(self, *, dpi_scale_override: float | None = None) -> SomOverlay:
        """Capture frame, execute CPU OCR, and return numbered Set-of-Mark overlay."""
        frame = self._backend.capture_frame()
        tokens = self._backend.run_ocr(frame)
        return build_som_overlay(frame, tokens, dpi_scale_override=dpi_scale_override)

    def resolve_mark(self, overlay: SomOverlay, mark_id: int) -> SomElement:
        """Look up a Set-of-Mark target by numbered ID."""
        for mark in overlay.marks:
            if mark.mark_id == mark_id:
                return mark
        raise TargetNotFoundError(f"Set-of-Mark id not found: {mark_id}")

    def _verify_input_guard(
        self,
        *,
        tool_name: str,
        args: Mapping[str, Any],
        lease: SignedLease | None,
        lease_manager: LeaseManager,
    ) -> None:
        if self._fail_safe.is_triggered:
            raise SecurityDeniedError(f"vision fail-safe active: {self._fail_safe.reason}")
        if lease is None:
            raise SecurityDeniedError(f"missing capability lease for {tool_name}")
        ok, reason = lease_manager.verify_and_consume(
            lease,
            tool_name=tool_name,
            args=args,
            side_effect_class=SideEffectClass.LOCAL_WRITE,
        )
        if not ok:
            raise SecurityDeniedError(f"vision lease rejected: {reason}")

    def guarded_click_mark(
        self,
        overlay: SomOverlay,
        mark_id: int,
        *,
        lease: SignedLease | None,
        lease_manager: LeaseManager,
        button: Literal["left", "right"] = "left",
    ) -> dict[str, Any]:
        """Verify fail-safe + lease and click the resolved Set-of-Mark physical center."""
        args: dict[str, Any] = {
            "frame_hash": overlay.frame_hash,
            "mark_id": mark_id,
            "button": button,
        }
        self._verify_input_guard(
            tool_name="tier5.vision_click",
            args=args,
            lease=lease,
            lease_manager=lease_manager,
        )
        element = self.resolve_mark(overlay, mark_id)
        x_phys, y_phys = element.center_physical
        clicked = self._backend.send_input_click(x_phys, y_phys, button=button)
        return {
            "mark_id": mark_id,
            "label": element.label,
            "center_physical": [x_phys, y_phys],
            "center_logical": list(element.center_logical),
            "clicked": clicked,
        }

    def guarded_send_text(
        self,
        text: str,
        *,
        lease: SignedLease | None,
        lease_manager: LeaseManager,
    ) -> dict[str, Any]:
        """Verify fail-safe + lease before injecting keystrokes via SendInput."""
        args = {"text": text}
        self._verify_input_guard(
            tool_name="tier5.vision_type",
            args=args,
            lease=lease,
            lease_manager=lease_manager,
        )
        sent = self._backend.send_input_text(text)
        return {"typed_chars": len(text), "sent": sent}

    def as_tool_definitions(self) -> tuple[ToolDefinition, ...]:
        """Expose Tier 5 grounding read tool for ExecutionMesh escalation chains."""
        ground = ToolDefinition(
            contract=ToolContract(
                name="tier5.vision_ground",
                side_effect_class=SideEffectClass.READ,
                pre_condition="desktop frame capture available",
                post_condition="numbered Set-of-Mark overlay generated on CPU",
                rollback_hint="read-only in-memory frame grounding",
            ),
            execute=lambda args: self.capture_and_ground(
                dpi_scale_override=(
                    None
                    if args.get("dpi_scale") is None
                    else float(args["dpi_scale"])
                )
            ).model_dump(mode="json"),
            tier=5,
        )
        return (ground,)
