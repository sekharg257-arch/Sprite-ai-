from __future__ import annotations

import numpy as np


def cosine_similarity(a: list[float] | np.ndarray, b: list[float] | np.ndarray) -> float:
    va = np.asarray(a, dtype=np.float32)
    vb = np.asarray(b, dtype=np.float32)
    if va.ndim != 1 or vb.ndim != 1 or va.size == 0 or va.shape != vb.shape:
        return 0.0
    denom = float(np.linalg.norm(va) * np.linalg.norm(vb))
    if denom == 0.0:
        return 0.0
    return float(np.dot(va, vb) / denom)


class SpeakerVerifier:
    """Offline cosine voiceprint gate protecting Tier-3 destructive voice approvals."""

    def __init__(self, threshold: float = 0.82) -> None:
        if not (0.0 < threshold <= 1.0):
            raise ValueError("threshold must be in (0.0, 1.0]")
        self.threshold = threshold
        self._enrolled: dict[str, np.ndarray] = {}

    def enroll(self, speaker_id: str, embedding: list[float] | np.ndarray) -> None:
        vec = np.asarray(embedding, dtype=np.float32)
        if vec.ndim != 1 or vec.size == 0 or float(np.linalg.norm(vec)) == 0.0:
            raise ValueError("Voiceprint embedding must be a non-zero 1D vector")
        self._enrolled[speaker_id.strip()] = vec.copy()

    def is_enrolled(self, speaker_id: str) -> bool:
        return speaker_id.strip() in self._enrolled

    def verify(self, speaker_id: str, embedding: list[float] | np.ndarray) -> tuple[bool, float]:
        ref = self._enrolled.get(speaker_id.strip())
        if ref is None:
            return False, 0.0
        score = cosine_similarity(ref, embedding)
        return score >= self.threshold, round(score, 4)
