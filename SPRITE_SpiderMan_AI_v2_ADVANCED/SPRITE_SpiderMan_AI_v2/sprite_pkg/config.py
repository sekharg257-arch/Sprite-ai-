"""Typed config: defaults -> config.json -> SPRITE_* environment overrides. Validated, migratable."""
from __future__ import annotations
import json, os
from dataclasses import dataclass, field
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent

DEFAULT_APPS = {
    "youtube": "https://www.youtube.com", "google": "https://www.google.com",
    "gmail": "https://mail.google.com", "whatsapp": "https://web.whatsapp.com",
    "instagram": "https://www.instagram.com", "spotify web": "https://open.spotify.com",
    "chatgpt": "https://chatgpt.com", "notepad": "notepad", "calculator": "calc",
    "paint": "mspaint", "file explorer": "explorer", "task manager": "taskmgr",
    "chrome": "chrome", "edge": "msedge", "code": "code", "vs code": "code",
    "terminal": "cmd", "settings": "ms-settings:",
}

@dataclass
class Config:
    assistant_name: str = "SPRITE"
    wake_words: list = field(default_factory=lambda: ["sprite", "spider", "hey sprite", "ok sprite"])
    voice_rate: int = 175
    voice_id_contains: str = ""
    stt_provider: str = "google"            # google | whisper (local, needs faster-whisper)
    whisper_model: str = "tiny"
    tts_enabled: bool = True
    llm_provider: str = "auto"              # auto | ollama | openai_compat | offline
    ollama_url: str = "http://localhost:11434/api/generate"
    ollama_model: str = "llama3.2"
    llm_base_url: str = "http://localhost:1234/v1"   # LM Studio / any OpenAI-compatible local server
    llm_model: str = "local-model"
    llm_api_key_env: str = "SPRITE_LLM_API_KEY"      # env var name; key itself never stored in config.json
    plugins_enabled: bool = True
    confirm_destructive: bool = True
    apps: dict = field(default_factory=lambda: dict(DEFAULT_APPS))
    routines: dict = field(default_factory=lambda: {
        "morning routine": ["what is the time", "open gmail", "play lofi music"],
        "movie mode": ["open youtube", "volume up"],
        "study mode": ["open youtube", "play lofi music"],
        "night mode": ["lock my laptop"],
    })

    @classmethod
    def load(cls, path: Path | None = None) -> "Config":
        p = path or (BASE / "config.json")
        data = {}
        if p.exists():
            try: data = json.loads(p.read_text(encoding="utf-8"))
            except Exception as e: print(f"[SPRITE] config.json invalid ({e}); using defaults.")
        known = {f for f in cls.__dataclass_fields__}
        cfg = cls(**{k: v for k, v in data.items() if k in known})
        cfg.apps = {**DEFAULT_APPS, **(data.get("apps") or {})}   # user apps merge over defaults
        # env overrides (secrets live in env, never in repo)
        if os.getenv("SPRITE_OLLAMA_MODEL"): cfg.ollama_model = os.environ["SPRITE_OLLAMA_MODEL"]
        if os.getenv("SPRITE_LLM_PROVIDER"): cfg.llm_provider = os.environ["SPRITE_LLM_PROVIDER"]
        if os.getenv("SPRITE_LLM_BASE_URL"): cfg.llm_base_url = os.environ["SPRITE_LLM_BASE_URL"]
        cfg.validate()
        return cfg

    def validate(self):
        self.voice_rate = max(80, min(300, int(self.voice_rate)))
        if not self.wake_words: self.wake_words = ["sprite"]
        if self.stt_provider not in ("google", "whisper"): self.stt_provider = "google"
        if self.llm_provider not in ("auto", "ollama", "openai_compat", "offline"): self.llm_provider = "auto"
        for k, v in list(self.apps.items()):
            self.apps[str(k).lower()] = str(v)
        return self

    def save(self, path: Path | None = None):
        p = path or (BASE / "config.json")
        import dataclasses
        p.write_text(json.dumps(dataclasses.asdict(self), indent=2, ensure_ascii=False), encoding="utf-8")
        return p

    @property
    def llm_api_key(self):
        return os.getenv(self.llm_api_key_env, "")
