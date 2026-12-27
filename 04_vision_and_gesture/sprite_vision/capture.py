from __future__ import annotations

import numpy as np


def frame_diff_score(prev_frame: np.ndarray, curr_frame: np.ndarray) -> float:
    """Normalized mean absolute difference in [0, 1] gating unnecessary VLM/OCR calls."""
    if prev_frame.shape != curr_frame.shape or prev_frame.size == 0:
        return 1.0
    diff = np.abs(prev_frame.astype(np.float32) - curr_frame.astype(np.float32))
    return float(np.mean(diff) / 255.0)


def should_capture(
    prev_frame: np.ndarray | None,
    curr_frame: np.ndarray,
    *,
    threshold: float = 0.04,
) -> tuple[bool, float]:
    if prev_frame is None:
        return True, 1.0
    score = frame_diff_score(prev_frame, curr_frame)
    return score >= threshold, round(score, 4)


def crop_roi(frame: np.ndarray, x: int, y: int, width: int, height: int) -> np.ndarray:
    """Bounds-checked ROI cropper returning a copy so callers cannot mutate the source frame."""
    h, w = frame.shape[:2]
    x0 = max(0, min(x, w))
    y0 = max(0, min(y, h))
    x1 = max(x0, min(x + max(0, width), w))
    y1 = max(y0, min(y + max(0, height), h))
    return frame[y0:y1, x0:x1].copy()
