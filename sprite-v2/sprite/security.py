from __future__ import annotations

import re

CARD_RE = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")
OTP_RE = re.compile(
    r"(?i)\b(?:otp|one[ -]?time|verification|passcode|pin|code)\b"
    r"[^0-9]{0,16}(\d{4,8})\b"
)
SECRET_RE = re.compile(
    r"(?i)\b(api[_-]?key|secret|token|password|passwd|authorization)\b"
    r"\s*[:=]\s*([^\s,;]+)"
)
BEARER_RE = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{12,}")
KEY_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{16,}|nvapi-[A-Za-z0-9_-]{16,}"
    r"|gh[pousr]_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16})\b"
)


def luhn_valid(number: str) -> bool:
    digits = [int(c) for c in re.sub(r"\D", "", number)]
    if not 13 <= len(digits) <= 19:
        return False
    total = 0
    for i, d in enumerate(reversed(digits)):
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def redact(text: str, enabled: bool = True) -> tuple[str, list[str]]:
    if not enabled or not text:
        return text, []
    findings: list[str] = []

    def _card(match: re.Match[str]) -> str:
        if luhn_valid(match.group(0)):
            findings.append("CARD")
            return "[REDACTED:CARD]"
        return match.group(0)

    text = CARD_RE.sub(_card, text)

    def _otp(match: re.Match[str]) -> str:
        findings.append("OTP")
        return "[REDACTED:OTP]"

    text = OTP_RE.sub(_otp, text)

    def _bearer(match: re.Match[str]) -> str:
        findings.append("BEARER")
        return "Bearer [REDACTED:TOKEN]"

    text = BEARER_RE.sub(_bearer, text)

    def _secret(match: re.Match[str]) -> str:
        findings.append("SECRET")
        return f"{match.group(1)}=[REDACTED:SECRET]"

    text = SECRET_RE.sub(_secret, text)

    def _key(match: re.Match[str]) -> str:
        findings.append("API_KEY")
        return "[REDACTED:API_KEY]"

    text = KEY_RE.sub(_key, text)
    return text, findings
