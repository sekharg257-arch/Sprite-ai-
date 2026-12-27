from __future__ import annotations

import ast
import operator
import re
from typing import Any

WAKE_PREFIX_RE = re.compile(r"^\s*(?:uh+|um+|ah+|er+|hmm+|well|so|like)[,:\s]+", re.IGNORECASE)
WAKE_NAME_RE = re.compile(r"^\s*(?:hey|hi|ok|okay)?\s*(?:sprite|spidey|jarvis|spide)[,:\s]+", re.IGNORECASE)
POLITE_PREFIX_RE = re.compile(r"^\s*(?:(?:can|cna|could|would)\s+you|please|hey|uh+|um+|ah+)[,:\s]+", re.IGNORECASE)
EMOJI_RE = re.compile(r"[\U00010000-\U0010ffff\u2600-\u27bf\ufe0f]+")
SAVE_MEM_RE = re.compile(r"\[SAVE_MEMORY:\s*([^=\]]+?)=(.+?)\]", re.IGNORECASE)
HEAVY_QUERY_RE = re.compile(
    r"\b(?:code|script|debug|architect|design|refactor|compare|analyze|plan|review|explain|write|build|program|self[- ]?dev|research|summarize|email|translate|essay|algorithm|security|audit|sql|api|docker|rust|python|react|typescript)\b",
    re.IGNORECASE,
)
_CALC_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
STRONG_PATCH_PROVIDER_ORDER = ("gemini", "groq", "nvidia_nim", "openai", "openrouter")


def safe_calculate(expr: str) -> float | None:
    """Safe AST arithmetic evaluator (zero eval())."""
    cleaned = expr.strip().replace("×", "*").replace("÷", "/").replace("^", "**")
    try:
        node = ast.parse(cleaned, mode="eval").body
    except SyntaxError:
        return None

    def _eval(n: ast.AST) -> float:
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)) and not isinstance(n.value, bool):
            return float(n.value)
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, (ast.UAdd, ast.USub)):
            val = _eval(n.operand)
            return val if isinstance(n.op, ast.UAdd) else -val
        if isinstance(n, ast.BinOp) and type(n.op) in _CALC_BIN_OPS:
            if isinstance(n.op, ast.Pow):
                exp = _eval(n.right)
                if abs(exp) > 100:
                    raise ValueError("exponent_too_large")
            return float(_CALC_BIN_OPS[type(n.op)](_eval(n.left), _eval(n.right)))
        raise ValueError("unsupported_expression")

    try:
        return round(_eval(node), 6)
    except Exception:
        return None


def strip_wake(text: str) -> str:
    """Strip conversational fillers, wake words, and polite prefixes iteratively."""
    cleaned = text.strip()
    for _ in range(4):
        prev = cleaned
        cleaned = WAKE_PREFIX_RE.sub("", cleaned).strip()
        cleaned = WAKE_NAME_RE.sub("", cleaned).strip()
        cleaned = POLITE_PREFIX_RE.sub("", cleaned).strip()
        if cleaned == prev:
            break
    return cleaned or text.strip()


def clean_for_voice(text: str) -> str:
    """Strip emojis and markdown punctuation so spoken TTS sounds natural."""
    no_emoji = EMOJI_RE.sub("", text)
    no_md = no_emoji.replace("**", "").replace("*", "").replace("`", "")
    return re.sub(r"\s{2,}", " ", no_md).strip()


def extract_memory_tags(reply: str) -> tuple[str, list[tuple[str, str, str]]]:
    """Extract `[SAVE_MEMORY: category.key = value]` tags and return `(cleaned_reply, records)`."""
    records: list[tuple[str, str, str]] = []

    def _collect(match: re.Match[str]) -> str:
        lhs = match.group(1).strip()
        val = match.group(2).strip()
        if "." in lhs:
            cat, key = lhs.split(".", 1)
        else:
            cat, key = "user", lhs
        records.append((cat.strip() or "user", key.strip() or "note", val))
        return ""

    return SAVE_MEM_RE.sub(_collect, reply).strip(), records


def pick_strongest_adapter(
    candidates: list[tuple[Any, str]],
    *,
    local_fallback_model: str = "qwen2.5:7b",
) -> tuple[Any | None, str, dict[str, Any]]:
    """Select the strongest available adapter for surgical code patching (cloud > qwen2.5:7b > first)."""
    if not candidates:
        return None, "", {}
    by_name = {name: adapter for adapter, name in candidates}
    for pref in STRONG_PATCH_PROVIDER_ORDER:
        if pref in by_name:
            return by_name[pref], pref, {}
    if "ollama" in by_name:
        return by_name["ollama"], "ollama", {"model": local_fallback_model, "num_ctx": 4096}
    first_adapter, first_name = candidates[0]
    return first_adapter, first_name, {}
