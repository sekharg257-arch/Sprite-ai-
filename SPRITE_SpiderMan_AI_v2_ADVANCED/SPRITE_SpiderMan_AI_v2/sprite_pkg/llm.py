"""LLM providers (all local-first): Ollama -> OpenAI-compatible (LM Studio etc.) -> offline brain.
Auto mode tries each in order with short timeouts, so SPRITE always answers even with no AI installed."""
from __future__ import annotations
import json, random, urllib.request, urllib.error
from .logger import get_logger
log = get_logger("llm")

SYSTEM = ("You are SPRITE, a friendly Spider-Man themed JARVIS-style assistant running on the user's laptop. "
          "Answer briefly (2-4 sentences), warmly, and helpfully. If asked a command-like request, suggest the exact voice command.")

def _post(url, payload, timeout=20):
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())

class OllamaProvider:
    name = "ollama (local)"
    def __init__(self, cfg): self.cfg = cfg
    def available(self):
        try: _post_health(self.cfg.ollama_url.replace("/api/generate", "/api/tags"), timeout=2); return True
        except Exception: return False
    def chat(self, messages, context=""):
        msgs = ([{"role": "system", "content": SYSTEM + context}] + messages)
        prompt = "\n".join(f"{m['role']}: {m['content']}" for m in msgs)
        data = _post(self.cfg.ollama_url, {"model": self.cfg.ollama_model, "prompt": prompt, "stream": False}, timeout=60)
        return (data.get("response") or "").strip() or None

class OpenAICompatProvider:
    name = "local OpenAI-compatible"
    def __init__(self, cfg): self.cfg = cfg
    def available(self):
        # Quick 1.5s probe so 'auto' mode never stalls chat when no local server is running.
        try:
            url = self.cfg.llm_base_url.rstrip("/") + "/models"
            headers = {}
            if self.cfg.llm_api_key: headers["Authorization"] = f"Bearer {self.cfg.llm_api_key}"
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=1.5) as r: return r.status == 200
        except Exception:
            return False
    def chat(self, messages, context=""):
        headers_key = self.cfg.llm_api_key
        url = self.cfg.llm_base_url.rstrip("/") + "/chat/completions"
        payload = {"model": self.cfg.llm_model, "messages": [{"role": "system", "content": SYSTEM + context}] + messages, "temperature": 0.7}
        req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers={
            "Content-Type": "application/json", **({"Authorization": f"Bearer {headers_key}"} if headers_key else {})})
        with urllib.request.urlopen(req, timeout=60) as r:
            data = json.loads(r.read().decode())
        return (data["choices"][0]["message"]["content"] or "").strip() or None

def _post_health(url, timeout=2):
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as r: return r.read()

def offline_brain(q: str):
    ql = q.lower()
    if any(w in ql for w in ["who are you", "your name", "tum kaun ho"]):
        return ("I'm SPRITE v2 — Smart Personal Robotic Intelligence Task Executor. Your Spider-Man themed local AI. "
                "Install Ollama for a full smart brain, or use my many laptop powers: say 'commands'.")
    if any(w in ql for w in ["spider-man", "spiderman", "spider man"]):
        return ("Spider-Man is Peter Parker — bitten by a radioactive spider, he got super strength, wall-crawling "
                "and spider-sense. With great power comes great responsibility. That's my motto too, boss.")
    if "how are you" in ql or "kaise ho" in ql:
        return "Feeling super, boss! Webs loaded, systems swinging. How can I help you today?"
    if "thank" in ql or "dhanyavad" in ql:
        return "Anytime, hero. That's what I'm here for."
    if "joke" in ql:
        return random.choice([
            "Why did Spider-Man go to school? To improve his web-site!",
            "Why do spiders make good programmers? They love the web!",
            "I told my computer I needed a break... now it won't stop sending me Kit Kat ads."])
    if any(w in ql for w in ["motivate", "motivation", "inspire"]):
        return random.choice([
            "Every hero was once a beginner who refused to give up. Swing on, boss.",
            "Peter Parker failed, fell, got back up — every single time. So will you."])
    return None

def ask_llm(cfg, messages, context=""):
    """Returns (text, provider_name) or (None, None). Respects cfg.llm_provider."""
    order = []
    if cfg.llm_provider in ("auto", "ollama"): order.append(OllamaProvider(cfg))
    if cfg.llm_provider in ("auto", "openai_compat"): order.append(OpenAICompatProvider(cfg))
    for p in order:
        try:
            if not p.available(): continue
            out = p.chat(messages, context)
            if out: return out, p.name
        except Exception as e:
            log.info("LLM %s failed: %s", p.name, e)
    return None, None
