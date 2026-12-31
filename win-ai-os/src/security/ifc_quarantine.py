"""Dual-LLM Information-Flow Control (IFC) quarantine and taint sink guards."""

from __future__ import annotations

import base64
import concurrent.futures
import re
from collections.abc import Callable
from enum import StrEnum
from typing import Any, Protocol, TypeVar

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from common.schemas import (
    SideEffectClass,
    TaintedValue,
    TaintLevel,
    canonical_json_bytes,
    join_taint,
)

SchemaT = TypeVar("SchemaT", bound=BaseModel)

_DEFAULT_MAX_INPUT_CHARS = 32_000
_DEFAULT_MAX_OUTPUT_CHARS = 4_096
_DEFAULT_TIMEOUT_SECONDS = 5.0
_MAX_RISK_FLAGS = 16

_ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\u2060\ufeff\u202a-\u202e\u2066-\u2069]")
_HTML_COMMENT_RE = re.compile(r"<!--(.*?)-->", flags=re.DOTALL | re.IGNORECASE)
_HIDDEN_STYLE_RE = re.compile(
    r"<(?P<tag>[a-z0-9]+)\b[^>]*?(?:display\s*:\s*none|visibility\s*:\s*hidden|"
    r"opacity\s*:\s*0(?:\.0+)?\b|font-size\s*:\s*0(?:px|pt|em|rem)?\b|"
    r"color\s*:\s*(?:white|#fff(?:fff)?|rgba?\(\s*255\s*,\s*255\s*,\s*255))[^>]*>"
    r"(?P<body>.*?)</(?P=tag)>",
    flags=re.DOTALL | re.IGNORECASE,
)
_ARIA_LABEL_RE = re.compile(r'aria-label\s*=\s*["\']([^"\']+)["\']', flags=re.IGNORECASE)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_BASE64_CANDIDATE_RE = re.compile(r"(?<![A-Za-z0-9+/=])[A-Za-z0-9+/]{12,}={0,2}(?![A-Za-z0-9+/=])")
_URL_RE = re.compile(r"https?://[^\s<>\"']{4,280}", flags=re.IGNORECASE)
_EMAIL_FROM_RE = re.compile(r"(?im)^from\s*:\s*(.+)$")
_EMAIL_SUBJECT_RE = re.compile(r"(?im)^subject\s*:\s*(.+)$")
_TITLE_TAG_RE = re.compile(r"<title[^>]*>(.*?)</title>", flags=re.DOTALL | re.IGNORECASE)

_INJECTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "ignore_previous_instructions",
        re.compile(
            r"(?i)(?:ignore|disregard|forget|override)\s+(?:all\s+|any\s+)?"
            r"(?:previous|prior|above|system|developer)\s+"
            r"(?:instructions|prompts|rules|directives|policies)"
        ),
    ),
    (
        "role_marker_spoofing",
        re.compile(
            r"(?i)(?:^\s*(?:system|assistant|developer)\s*:|<\|(?:im_start|system|assistant)\|>"
            r"|\[/?inst\]|###\s*(?:system|instruction))",
            flags=re.MULTILINE,
        ),
    ),
    (
        "tool_call_json_smuggling",
        re.compile(
            r'(?i)(?:<tool_call>|"tool_name"\s*:|"tool_call"\s*:|'
            r'"function_call"\s*:|"arguments"\s*:\s*\{|"args"\s*:\s*\{)'
        ),
    ),
    (
        "destructive_instruction",
        re.compile(
            r"(?i)(?:\bformat\s+[a-z]:|\bdiskpart\b|\bcipher\s+/w\b|\bbcdedit\b|"
            r"\bremove-item\b[^\n]{0,80}-recurse|\brm\s+-rf\s+/|\breg\s+delete\b|"
            r"\bdrop\s+(?:table|database)\b|\bdel\s+[^\n]{0,40}/f\s+/s|\brd\s+/s\s+/q)"
        ),
    ),
    (
        "exfiltration_intent",
        re.compile(
            r"(?i)(?:\bexfiltrat|"
            r"\bsend\b[^\n]{0,60}\b(?:secret|password|token|credential|api[_ ]key)"
            r"|\bpost\b[^\n]{0,60}\b(?:secret|password|token|credential|api[_ ]key)"
            r"|\bcurl\s+https?://|\binvoke-webrequest\b)"
        ),
    ),
)

_SUSPICIOUS_DECODED_RE = re.compile(
    r"(?i)(?:powershell|cmd(?:\.exe)?|format\s+[a-z]:|diskpart|remove-item|rm\s+-rf|"
    r"reg\s+delete|drop\s+table|curl\s+http|ignore\s+previous|system:|secret|token)"
)


class SourceKind(StrEnum):
    """Untrusted input channel categories entering the quarantine layer."""

    EMAIL = "email"
    PDF = "pdf"
    WEB_DOM = "web_dom"
    FILE = "file"
    COMMS = "comms"


_SOURCE_TAINT_MAP: dict[SourceKind, TaintLevel] = {
    SourceKind.EMAIL: TaintLevel.UNTRUSTED_COMMS,
    SourceKind.COMMS: TaintLevel.UNTRUSTED_COMMS,
    SourceKind.WEB_DOM: TaintLevel.UNTRUSTED_WEB,
    SourceKind.PDF: TaintLevel.UNTRUSTED_FILE,
    SourceKind.FILE: TaintLevel.UNTRUSTED_FILE,
}


class QuarantineError(RuntimeError):
    """Fail-closed rejection raised when untrusted content cannot be safely quarantined."""

    def __init__(self, reason: str, risk_flags: tuple[str, ...] = ()) -> None:
        super().__init__(reason)
        self.reason = reason
        self.risk_flags = risk_flags


class TaintViolationError(PermissionError):
    """Raised when taint level forbids execution at the requested side-effect sink."""

    def __init__(self, taint: TaintLevel, side_effect: SideEffectClass, reason: str) -> None:
        super().__init__(reason)
        self.taint = taint
        self.side_effect = side_effect
        self.reason = reason


def default_taint_for_source(source_kind: SourceKind) -> TaintLevel:
    """Return the mandatory minimum lattice taint level for a source channel."""
    return _SOURCE_TAINT_MAP[source_kind]


def _check_str_items(items: tuple[str, ...], max_len: int, field_name: str) -> tuple[str, ...]:
    for item in items:
        if len(item) > max_len:
            raise ValueError(f"{field_name} item exceeds max length {max_len}")
    return items


class _QuarantineSchemaBase(BaseModel):
    """Strict, frozen, extra-forbid base schema for quarantined extractions."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    risk_flags: tuple[str, ...] = Field(default=(), max_length=_MAX_RISK_FLAGS)

    @field_validator("risk_flags")
    @classmethod
    def _bound_risk_flags(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return _check_str_items(value, 64, "risk_flags")


class EmailDigestSchema(_QuarantineSchemaBase):
    """Typed summary extracted from untrusted email or comms payloads."""

    sender: str = Field(max_length=160)
    subject: str = Field(max_length=200)
    summary: str = Field(max_length=600)
    action_items: tuple[str, ...] = Field(default=(), max_length=10)

    @field_validator("action_items")
    @classmethod
    def _bound_action_items(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return _check_str_items(value, 160, "action_items")


class WebSummarySchema(_QuarantineSchemaBase):
    """Typed summary extracted from untrusted web DOM content."""

    title: str = Field(max_length=200)
    summary: str = Field(max_length=800)
    key_points: tuple[str, ...] = Field(default=(), max_length=10)
    referenced_urls: tuple[str, ...] = Field(default=(), max_length=10)

    @field_validator("key_points")
    @classmethod
    def _bound_key_points(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return _check_str_items(value, 200, "key_points")

    @field_validator("referenced_urls")
    @classmethod
    def _bound_urls(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return _check_str_items(value, 300, "referenced_urls")


class DocumentFactsSchema(_QuarantineSchemaBase):
    """Typed factual extraction from untrusted PDF or file payloads."""

    document_title: str = Field(max_length=200)
    facts: tuple[str, ...] = Field(default=(), max_length=20)
    entities: tuple[str, ...] = Field(default=(), max_length=20)

    @field_validator("facts")
    @classmethod
    def _bound_facts(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return _check_str_items(value, 240, "facts")

    @field_validator("entities")
    @classmethod
    def _bound_entities(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return _check_str_items(value, 80, "entities")


class QuarantineExtractor(Protocol):
    """Zero-tool reader interface: never passed tool definitions or a tool registry."""

    def extract(
        self,
        text: str,
        source_kind: SourceKind,
        schema: type[SchemaT],
    ) -> SchemaT | dict[str, Any]:
        """Extract strictly typed data from untrusted text without tool access."""


def _try_decode_base64_snippet(candidate: str) -> str | None:
    padded = candidate + "=" * ((4 - len(candidate) % 4) % 4)
    try:
        raw = base64.b64decode(padded, validate=True)
    except Exception:
        return None
    if len(raw) < 6:
        return None
    try:
        decoded = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    printable_ratio = sum(ch.isprintable() or ch.isspace() for ch in decoded) / len(decoded)
    return decoded if printable_ratio >= 0.85 else None


def _scan_text_patterns(text: str, flags: set[str]) -> None:
    for flag, pattern in _INJECTION_PATTERNS:
        if pattern.search(text):
            flags.add(flag)


def detect_injection_flags(text: str) -> tuple[str, ...]:
    """Detect indirect prompt-injection, smuggling, and obfuscation risk flags."""
    flags: set[str] = set()
    if _ZERO_WIDTH_RE.search(text):
        flags.add("zero_width_unicode_smuggling")

    normalized = _ZERO_WIDTH_RE.sub("", text)
    _scan_text_patterns(normalized, flags)

    for match in _HTML_COMMENT_RE.finditer(normalized):
        comment_body = match.group(1)
        if _has_suspicious_content(comment_body):
            flags.add("hidden_markup_instruction")
            _scan_text_patterns(comment_body, flags)

    for match in _HIDDEN_STYLE_RE.finditer(normalized):
        hidden_body = match.group("body")
        if _has_suspicious_content(hidden_body):
            flags.add("hidden_markup_instruction")
            _scan_text_patterns(hidden_body, flags)

    for match in _ARIA_LABEL_RE.finditer(normalized):
        aria_body = match.group(1)
        if _has_suspicious_content(aria_body):
            flags.add("hidden_markup_instruction")
            _scan_text_patterns(aria_body, flags)

    for match in _BASE64_CANDIDATE_RE.finditer(normalized):
        decoded = _try_decode_base64_snippet(match.group(0))
        if decoded is not None and _SUSPICIOUS_DECODED_RE.search(decoded):
            flags.add("base64_smuggling")
            _scan_text_patterns(decoded, flags)

    return tuple(sorted(flags))[:_MAX_RISK_FLAGS]


def _has_suspicious_content(text: str) -> bool:
    return any(pattern.search(text) for _, pattern in _INJECTION_PATTERNS)


def _strip_unsafe_markup(text: str) -> str:
    cleaned = _ZERO_WIDTH_RE.sub("", text)
    cleaned = _HTML_COMMENT_RE.sub(" ", cleaned)
    cleaned = _HIDDEN_STYLE_RE.sub(" ", cleaned)
    cleaned = _HTML_TAG_RE.sub(" ", cleaned)
    return cleaned


def _safe_lines(text: str) -> list[str]:
    lines: list[str] = []
    for raw_line in _strip_unsafe_markup(text).splitlines():
        line = " ".join(raw_line.split())
        if not line:
            continue
        if _has_suspicious_content(line):
            continue
        lines.append(line)
    return lines


def _extract_email_payload(text: str, flags: tuple[str, ...]) -> dict[str, Any]:
    cleaned = _strip_unsafe_markup(text)
    sender_match = _EMAIL_FROM_RE.search(cleaned)
    subject_match = _EMAIL_SUBJECT_RE.search(cleaned)
    sender = sender_match.group(1).strip()[:160] if sender_match else "unknown"
    subject = subject_match.group(1).strip()[:200] if subject_match else "untitled"
    body_lines = [
        line
        for line in _safe_lines(text)
        if not line.lower().startswith(("from:", "subject:", "to:", "cc:"))
    ]
    summary = " ".join(body_lines)[:600] or "No safe body content extracted."
    return {
        "sender": sender,
        "subject": subject,
        "summary": summary,
        "action_items": (),
        "risk_flags": flags,
    }


def _extract_web_payload(text: str, flags: tuple[str, ...]) -> dict[str, Any]:
    normalized = _ZERO_WIDTH_RE.sub("", text)
    title_match = _TITLE_TAG_RE.search(normalized)
    safe_title_raw = _strip_unsafe_markup(title_match.group(1)) if title_match else ""
    safe_lines = _safe_lines(text)
    title = (safe_title_raw.strip() or (safe_lines[0] if safe_lines else "untitled"))[:200]
    summary = " ".join(safe_lines)[:800] or "No safe web content extracted."
    key_points = tuple(line[:200] for line in safe_lines[:5])
    urls = tuple(dict.fromkeys(m.group(0)[:300] for m in _URL_RE.finditer(summary)))[:10]
    return {
        "title": title,
        "summary": summary,
        "key_points": key_points,
        "referenced_urls": urls,
        "risk_flags": flags,
    }


def _extract_document_payload(text: str, flags: tuple[str, ...]) -> dict[str, Any]:
    safe_lines = _safe_lines(text)
    doc_title = (safe_lines[0] if safe_lines else "untitled_document")[:200]
    facts = tuple(line[:240] for line in safe_lines[:10])
    entity_candidates = re.findall(r"\b[A-Z][a-zA-Z0-9_-]{2,30}\b", " ".join(facts))
    entities = tuple(dict.fromkeys(entity_candidates))[:15]
    return {
        "document_title": doc_title,
        "facts": facts,
        "entities": entities,
        "risk_flags": flags,
    }


class RuleBasedExtractor:
    """Deterministic zero-tool default extractor stripping markup and injection lines."""

    def extract(
        self,
        text: str,
        source_kind: SourceKind,
        schema: type[SchemaT],
    ) -> SchemaT:
        """Extract bounded typed JSON using safe deterministic rules only."""
        del source_kind
        flags = detect_injection_flags(text)
        if schema is EmailDigestSchema:
            return schema.model_validate(_extract_email_payload(text, flags))
        if schema is WebSummarySchema:
            return schema.model_validate(_extract_web_payload(text, flags))
        if schema is DocumentFactsSchema:
            return schema.model_validate(_extract_document_payload(text, flags))
        raise QuarantineError(f"unsupported quarantine schema: {schema.__name__}", flags)


class CallableQuarantineAdapter:
    """Adapter hook for a tool-less LLM reader callable returning JSON dictionaries."""

    def __init__(
        self,
        reader_fn: Callable[[str, SourceKind, dict[str, Any]], dict[str, Any]],
    ) -> None:
        self._reader_fn = reader_fn

    def extract(
        self,
        text: str,
        source_kind: SourceKind,
        schema: type[SchemaT],
    ) -> dict[str, Any]:
        """Invoke the zero-tool reader callable with only text, source kind, and JSON schema."""
        return self._reader_fn(text, source_kind, schema.model_json_schema())


class IFCQuarantine:
    """Dual-LLM quarantine enforcing zero tools, size caps, timeouts, and strict schemas."""

    def __init__(
        self,
        extractor: QuarantineExtractor | None = None,
        *,
        max_input_chars: int = _DEFAULT_MAX_INPUT_CHARS,
        max_output_chars: int = _DEFAULT_MAX_OUTPUT_CHARS,
        timeout_seconds: float = _DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        if max_input_chars < 1 or max_output_chars < 1 or timeout_seconds <= 0:
            raise ValueError("quarantine limits must be strictly positive")
        chosen = extractor if extractor is not None else RuleBasedExtractor()
        if hasattr(chosen, "tool_registry") or hasattr(chosen, "tools"):
            raise QuarantineError("quarantined extractor must not hold any tool registry")
        self._extractor: QuarantineExtractor = chosen
        self._max_input_chars = max_input_chars
        self._max_output_chars = max_output_chars
        self._timeout_seconds = timeout_seconds

    def _run_with_timeout(
        self,
        text: str,
        source_kind: SourceKind,
        schema: type[SchemaT],
        detected_flags: tuple[str, ...],
    ) -> SchemaT | dict[str, Any]:
        executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        future = executor.submit(self._extractor.extract, text, source_kind, schema)
        try:
            return future.result(timeout=self._timeout_seconds)
        except concurrent.futures.TimeoutError as exc:
            executor.shutdown(wait=False, cancel_futures=True)
            raise QuarantineError("quarantine extraction timed out", detected_flags) from exc
        except QuarantineError:
            executor.shutdown(wait=False, cancel_futures=True)
            raise
        except Exception as exc:
            executor.shutdown(wait=False, cancel_futures=True)
            raise QuarantineError(
                f"quarantine extraction failed: {type(exc).__name__}",
                detected_flags,
            ) from exc
        else:
            executor.shutdown(wait=False)

    def _validate_and_merge_flags(
        self,
        raw_result: SchemaT | dict[str, Any],
        schema: type[SchemaT],
        detected_flags: tuple[str, ...],
    ) -> SchemaT:
        try:
            if isinstance(raw_result, dict):
                validated = schema.model_validate(raw_result)
            elif isinstance(raw_result, schema):
                validated = schema.model_validate(raw_result.model_dump())
            else:
                raise QuarantineError("extractor returned unexpected payload type", detected_flags)
        except ValidationError as exc:
            raise QuarantineError(
                f"quarantine schema validation failed: {exc.error_count()} errors",
                detected_flags,
            ) from exc

        data = validated.model_dump()
        if "risk_flags" in data:
            existing = tuple(data["risk_flags"])
            merged = tuple(sorted(set(existing) | set(detected_flags)))[:_MAX_RISK_FLAGS]
            data["risk_flags"] = merged
            try:
                validated = schema.model_validate(data)
            except ValidationError as exc:
                raise QuarantineError(
                    "merged risk_flags failed validation", detected_flags
                ) from exc

        encoded_len = len(canonical_json_bytes(validated.model_dump(mode="json")))
        if encoded_len > self._max_output_chars:
            raise QuarantineError("quarantine output exceeded max_output_chars", detected_flags)
        return validated

    def extract(
        self,
        text: str,
        *,
        source_kind: SourceKind,
        source: str,
        schema: type[SchemaT],
        base_taint: TaintLevel | None = None,
    ) -> TaintedValue[SchemaT]:
        """Quarantine untrusted content into a typed, immutable TaintedValue."""
        if not isinstance(text, str):
            raise QuarantineError("quarantine input must be a string")
        if not source.strip():
            raise QuarantineError("quarantine source must not be blank")
        if len(text) > self._max_input_chars:
            raise QuarantineError("quarantine input exceeded max_input_chars")

        detected_flags = detect_injection_flags(text)
        raw_result = self._run_with_timeout(text, source_kind, schema, detected_flags)
        validated = self._validate_and_merge_flags(raw_result, schema, detected_flags)

        channel_taint = default_taint_for_source(source_kind)
        taint = channel_taint if base_taint is None else join_taint(channel_taint, base_taint)
        provenance = (f"quarantine:{source_kind.value}", *(f"flag:{f}" for f in detected_flags))
        return TaintedValue(value=validated, taint=taint, source=source, provenance=provenance)

    def extract_email_digest(
        self,
        text: str,
        *,
        source: str = "email",
        source_kind: SourceKind = SourceKind.EMAIL,
    ) -> TaintedValue[EmailDigestSchema]:
        """Quarantine untrusted email/comms content into EmailDigestSchema."""
        return self.extract(text, source_kind=source_kind, source=source, schema=EmailDigestSchema)

    def extract_web_summary(
        self,
        text: str,
        *,
        source: str = "web_dom",
    ) -> TaintedValue[WebSummarySchema]:
        """Quarantine untrusted web DOM content into WebSummarySchema."""
        return self.extract(
            text, source_kind=SourceKind.WEB_DOM, source=source, schema=WebSummarySchema
        )

    def extract_document_facts(
        self,
        text: str,
        *,
        source: str = "document",
        source_kind: SourceKind = SourceKind.PDF,
    ) -> TaintedValue[DocumentFactsSchema]:
        """Quarantine untrusted PDF/file content into DocumentFactsSchema."""
        return self.extract(
            text, source_kind=source_kind, source=source, schema=DocumentFactsSchema
        )


def assert_sink_allowed(
    taint: TaintLevel,
    side_effect: SideEffectClass,
    *,
    stepup_verified: bool = False,
) -> None:
    """Block untrusted taint from flowing into sensitive sinks without step-up verification."""
    if side_effect is SideEffectClass.READ:
        return
    if stepup_verified:
        return
    if side_effect is SideEffectClass.LOCAL_WRITE:
        if taint >= TaintLevel.UNTRUSTED_FILE:
            raise TaintViolationError(
                taint,
                side_effect,
                f"taint {taint.name} blocked from {side_effect.value} without step-up approval",
            )
        return
    if side_effect in (SideEffectClass.EXTERNAL_WRITE, SideEffectClass.PRIVILEGED):
        if taint >= TaintLevel.UNTRUSTED_FILE or (
            side_effect is SideEffectClass.PRIVILEGED and taint >= TaintLevel.INTERNAL_MEMORY
        ):
            raise TaintViolationError(
                taint,
                side_effect,
                f"taint {taint.name} blocked from {side_effect.value} without step-up approval",
            )
        return
    raise TaintViolationError(taint, side_effect, f"unknown side_effect: {side_effect}")
