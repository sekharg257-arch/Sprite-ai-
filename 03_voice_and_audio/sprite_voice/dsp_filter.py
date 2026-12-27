from __future__ import annotations

import numpy as np


def apply_dsp_filter(
    samples: list[float] | np.ndarray,
    *,
    enabled: bool = False,
    drive: float = 1.4,
) -> np.ndarray:
    """Optional subtle voice DSP filter adapted from Ultron; disabled by default."""
    arr = np.asarray(samples, dtype=np.float32)
    if not enabled or arr.size == 0:
        return arr.copy()
    shaped = np.tanh(arr * float(drive))
    result: np.ndarray = np.clip(shaped, -1.0, 1.0).astype(np.float32)
    return result
