from __future__ import annotations

import secrets
import sqlite3
from pathlib import Path

import numpy as np
import pytest

from sprite_skills.indexer import index_skills
from sprite_skills.loader import ProgressiveSkillLoader
from sprite_vision.capture import crop_roi, frame_diff_score, should_capture
from sprite_vision.gesture import GestureConfig, GestureDetector
from sprite_vision.ocr import UNTRUSTED_SCREEN_TAG, tag_screen_text
from sprite_voice.dsp_filter import apply_dsp_filter
from sprite_voice.pipeline import VoiceConfig, VoicePipeline
from sprite_voice.speaker_id import SpeakerVerifier, cosine_similarity


def test_speaker_verifier_cosine_gate() -> None:
    assert cosine_similarity([1.0, 0.0], [1.0, 0.0]) == pytest.approx(1.0)
    assert cosine_similarity([0.0, 0.0], [1.0, 0.0]) == 0.0
    assert cosine_similarity([1.0], [1.0, 2.0]) == 0.0

    verifier = SpeakerVerifier(threshold=0.85)
    with pytest.raises(ValueError, match="non-zero"):
        verifier.enroll("owner", [0.0, 0.0])
    with pytest.raises(ValueError, match="threshold"):
        SpeakerVerifier(threshold=0.0)

    verifier.enroll("owner", [1.0, 0.2, 0.0])
    assert verifier.is_enrolled("owner") is True
    ok, score = verifier.verify("owner", [0.99, 0.21, 0.0])
    assert ok is True
    assert score >= 0.85
    bad, _ = verifier.verify("owner", [0.0, 0.0, 1.0])
    assert bad is False
    unknown, u_score = verifier.verify("stranger", [1.0, 0.2, 0.0])
    assert unknown is False
    assert u_score == 0.0


def test_voice_dsp_and_pipeline() -> None:
    samples = [0.0, 0.5, -0.5, 2.0]
    dry = apply_dsp_filter(samples, enabled=False)
    assert np.allclose(dry, samples)
    wet = apply_dsp_filter(samples, enabled=True)
    assert float(np.max(np.abs(wet))) <= 1.0

    pipe = VoicePipeline(VoiceConfig(dsp_enabled=True))
    pipe.verifier.enroll("owner", [1.0, 0.0, 0.0])
    st = pipe.status()
    assert st["device"] == "cpu"
    assert st["dsp_enabled"] is True
    assert pipe.detect_wake_word("Hey Spidey open notes") == "spidey"
    assert pipe.detect_wake_word("just talking") is None
    assert len(pipe.postprocess_audio([0.1, -0.2])) == 2
    assert pipe.verify_tier3_speaker("owner", [1.0, 0.0, 0.0])[0] is True


def test_vision_capture_gesture_and_ocr() -> None:
    black = np.zeros((20, 20, 3), dtype=np.uint8)
    white = np.full((20, 20, 3), 255, dtype=np.uint8)
    assert frame_diff_score(black, black) == 0.0
    assert frame_diff_score(black, white) == pytest.approx(1.0)
    assert frame_diff_score(black, np.zeros((5, 5, 3), dtype=np.uint8)) == 1.0

    cap0, s0 = should_capture(None, black)
    assert cap0 is True and s0 == 1.0
    cap1, _ = should_capture(black, black, threshold=0.05)
    assert cap1 is False
    cap2, _ = should_capture(black, white, threshold=0.05)
    assert cap2 is True

    roi = crop_roi(white, 5, 5, 10, 8)
    assert roi.shape == (8, 10, 3)

    off_det = GestureDetector(GestureConfig(enabled=False))
    assert off_det.status()["headless"] is True
    assert off_det.process_frame(black)["gesture"] == "disabled"

    on_det = GestureDetector(GestureConfig(enabled=True, min_changed_ratio=0.5))
    assert on_det.process_frame(black)["gesture"] == "priming"
    assert on_det.process_frame(black)["gesture"] == "none"
    motion = on_det.process_frame(white)
    assert motion["active"] is True
    assert motion["gesture"] == "wave_motion"

    tok = "sk-" + secrets.token_hex(16)
    ocr = tag_screen_text(f"Screen says {tok}", window_title="Editor")
    assert ocr.source_trust == UNTRUSTED_SCREEN_TAG
    assert tok not in ocr.text
    assert "[REDACTED]" in ocr.text


def test_seed_skill_pointers_index_cleanly() -> None:
    root = Path(__file__).resolve().parents[2]
    schema_sql = (root / "05_memory_and_context" / "sprite_memory" / "schema.sql").read_text(encoding="utf-8")
    conn = sqlite3.connect(":memory:")
    conn.executescript(schema_sql)
    res = index_skills(root / "11_skills_registry", conn)
    assert res["indexed"] >= 13
    assert res["rejected_unsigned"] == []
    loader = ProgressiveSkillLoader(conn)
    assert len(loader.tier0_index()) >= 13
    matches = loader.load_matching("cybersecurity threat")
    assert len(matches) >= 1
    conn.close()
