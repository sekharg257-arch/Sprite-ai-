from __future__ import annotations

import importlib.util
import re

_EMOJI_RE = re.compile(r"[\U00010000-\U0010ffff\u2600-\u27bf\ufe0f]+")
_MD_RE = re.compile(r"[*_`#]+")

VOICE_MAP: dict[str, str] = {
    "en-IN": "en-IN-NeerjaExpressiveNeural",
    "en-IN-male": "en-IN-PrabhatNeural",
    "en-US": "en-US-AvaMultilingualNeural",
    "en-GB-jarvis": "en-GB-RyanNeural",
    "hi-IN": "hi-IN-SwaraNeural",
    "te-IN": "te-IN-ShrutiNeural",
    "ta-IN": "ta-IN-PallaviNeural",
    "kn-IN": "kn-IN-SapnaNeural",
    "ml-IN": "ml-IN-SobhanaNeural",
}

VOICE_PRESETS: dict[str, dict[str, str]] = {
    "neerja_aoede": {
        "label": "Neerja / Aoede (Warm Female IN)",
        "tts_profile": "en-IN",
        "gemini_voice": "Aoede",
        "openai_voice": "coral",
        "aliases": "neerja,aoede,female,woman,girl,indian female,default,coral",
    },
    "prabhat_puck": {
        "label": "Prabhat / Puck (Natural Male IN)",
        "tts_profile": "en-IN-male",
        "gemini_voice": "Puck",
        "openai_voice": "echo",
        "aliases": "prabhat,puck,male,man,boy,indian male,echo",
    },
    "ryan_charon": {
        "label": "Ryan / Charon (JARVIS UK Male)",
        "tts_profile": "en-GB-jarvis",
        "gemini_voice": "Charon",
        "openai_voice": "alloy",
        "aliases": "ryan,charon,jarvis,british,uk,deep,deep male,alloy",
    },
    "ava_kore": {
        "label": "Ava / Kore (Warm Female US)",
        "tts_profile": "en-US",
        "gemini_voice": "Kore",
        "openai_voice": "sage",
        "aliases": "ava,kore,us,american,soft,calm,sage",
    },
    "fenrir_verse": {
        "label": "Fenrir / Verse (Bold Male)",
        "tts_profile": "en-GB-jarvis",
        "gemini_voice": "Fenrir",
        "openai_voice": "verse",
        "aliases": "fenrir,verse,bold,strong,spidey,spiderman",
    },
}


def resolve_voice_preset(query: str) -> tuple[str, dict[str, str]] | None:
    low = query.strip().lower()
    if low in VOICE_PRESETS:
        return low, VOICE_PRESETS[low]
    for preset_id, meta in VOICE_PRESETS.items():
        aliases = {a.strip() for a in meta["aliases"].split(",")}
        if low in aliases:
            return preset_id, meta
    for preset_id, meta in VOICE_PRESETS.items():
        if any(a.strip() in low for a in meta["aliases"].split(",") if len(a.strip()) >= 3):
            return preset_id, meta
    return None


def neural_tts_available() -> bool:
    return importlib.util.find_spec("edge_tts") is not None


def clean_speech_text(text: str, max_chars: int = 1200) -> str:
    stripped = _EMOJI_RE.sub("", text)
    stripped = _MD_RE.sub("", stripped)
    stripped = re.sub(r"https?://\S+", "link", stripped)
    return re.sub(r"\s+", " ", stripped).strip()[:max_chars]


def resolve_voice(lang: str = "en-IN", voice_override: str = "") -> str:
    if voice_override in VOICE_MAP:
        return VOICE_MAP[voice_override]
    if voice_override.endswith("Neural"):
        return voice_override
    return VOICE_MAP.get(lang, VOICE_MAP["en-IN"])


async def synthesize_mp3(text: str, *, lang: str = "en-IN", voice: str = "") -> bytes:
    """Synthesize natural neural MP3 speech in memory (no temp files left on disk)."""
    if not neural_tts_available():
        raise RuntimeError("edge_tts_not_installed")
    import edge_tts

    cleaned = clean_speech_text(text)
    if not cleaned:
        return b""
    chosen = resolve_voice(lang, voice)
    comm = edge_tts.Communicate(cleaned, chosen)
    chunks: list[bytes] = []
    async for msg in comm.stream():
        if msg.get("type") == "audio":
            data = msg.get("data")
            if isinstance(data, (bytes, bytearray)):
                chunks.append(bytes(data))
    return b"".join(chunks)
