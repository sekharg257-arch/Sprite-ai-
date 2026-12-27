from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import cv2
import numpy as np


@dataclass(frozen=True)
class GestureConfig:
    """Opt-in CPU OpenCV motion/gesture detector (disabled by default)."""

    enabled: bool = False
    motion_threshold: float = 25.0
    min_changed_ratio: float = 0.08


class GestureDetector:
    """Lightweight opencv-python-headless motion detector without full opencv clone."""

    def __init__(self, config: GestureConfig | None = None) -> None:
        self.config = config or GestureConfig()
        self._prev_gray: np.ndarray | None = None

    def status(self) -> dict[str, Any]:
        return {
            "enabled": self.config.enabled,
            "opencv_version": cv2.__version__,
            "headless": True,
        }

    def process_frame(self, bgr_frame: np.ndarray) -> dict[str, Any]:
        if not self.config.enabled:
            return {"active": False, "motion_ratio": 0.0, "gesture": "disabled"}
        gray = cv2.cvtColor(bgr_frame, cv2.COLOR_BGR2GRAY) if bgr_frame.ndim == 3 else bgr_frame
        if self._prev_gray is None or self._prev_gray.shape != gray.shape:
            self._prev_gray = gray.copy()
            return {"active": False, "motion_ratio": 0.0, "gesture": "priming"}
        delta = cv2.absdiff(self._prev_gray, gray)
        self._prev_gray = gray.copy()
        changed_ratio = float(np.mean(delta > self.config.motion_threshold))
        gesture = "wave_motion" if changed_ratio >= self.config.min_changed_ratio else "none"
        return {
            "active": gesture != "none",
            "motion_ratio": round(changed_ratio, 4),
            "gesture": gesture,
        }
