from __future__ import annotations

from dataclasses import dataclass

from sprite_core.policy import redact_secrets

UNTRUSTED_SCREEN_TAG = "untrusted_screen"


@dataclass(frozen=True)
class OcrFrame:
    """OCR screen text output always tagged untrusted_screen and secret-redacted."""

    text: str
    window_title: str = ""
    source_trust: str = UNTRUSTED_SCREEN_TAG


def tag_screen_text(raw_text: str, *, window_title: str = "", max_chars: int = 4000) -> OcrFrame:
    cleaned = redact_secrets(raw_text[:max_chars])
    return OcrFrame(
        text=cleaned,
        window_title=redact_secrets(window_title),
        source_trust=UNTRUSTED_SCREEN_TAG,
    )
