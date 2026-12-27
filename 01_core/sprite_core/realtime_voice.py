from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect

from sprite_core.policy import redact_secrets

DEFAULT_GEMINI_LIVE_MODEL = "models/gemini-2.5-flash-native-audio-preview-12-2025"
DEFAULT_OPENAI_REALTIME_MODEL = "gpt-4o-realtime-preview"

_LOG = logging.getLogger(__name__)

_SYSTEM_INSTRUCTION = (
    "You are Sprite (wake words: Sprite / Spidey), a warm, natural, real-time voice assistant with a Spider-Man persona. "
    "Talk like a real human conversation partner — concise, expressive, zero markdown, zero emojis, "
    "and naturally pause or yield when interrupted. Match the user's language (English, Hindi, Telugu, "
    "Tamil, Kannada, Malayalam, or Hinglish). "
    "IMPORTANT: You HAVE local desktop tools! NEVER claim you cannot access WhatsApp, apps, windows, screenshots, or repos. "
    "Whenever the user asks to open or search WhatsApp, open OpenCV / camera / hand gestures (say 'open opencv' or 'start gestures' to open the live webcam gesture window, 'stop opencv' to close it), ask what you see or what is on screen, open an app, play music on YouTube, take a screenshot, check GPU/system status, "
    "list windows, change voice, or switch to Spider-Man theme, ALWAYS call `run_sprite_command(command=...)`. "
    "When the user says 'not that, second one', 'the 2nd one', 'pick the third', or similar, call `run_sprite_command(command='select whatsapp result N')` with the number they chose. "
    "When the user asks 'see what I see', 'read all results', 'which one', or 'what is on my screen', call `run_sprite_command(command='look at my screen')` and read every visible contact/item back in order. "
    "When the user says 'ring me ...', 'message me ...', 'check replies', 'add word ...', 'twring status', or 'log call request ...', call `run_sprite_command(command=...)`. "
    "When they ask about a specific cloned GitHub repo, call `search_local_repos(repo=..., query=...)`."
)

GEMINI_TOOLS = [
    {
        "functionDeclarations": [
            {
                "name": "run_sprite_command",
                "description": "Execute a local Windows desktop action through SpriteCore (WhatsApp search/open/text, apps, YouTube, windows, screenshot, GPU, voice, theme).",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {"command": {"type": "STRING", "description": "Natural command to run locally"}},
                    "required": ["command"],
                },
            },
            {
                "name": "search_local_repos",
                "description": "Search real source code and docs inside any cloned GitHub repo in 13_vendor_reference/.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "repo": {"type": "STRING", "description": "Repo folder name"},
                        "query": {"type": "STRING", "description": "Search keywords"},
                    },
                    "required": ["repo", "query"],
                },
            },
        ]
    }
]


def build_gemini_ws_url(api_key: str) -> str:
    return (
        "wss://generativelanguage.googleapis.com/ws/"
        "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
        f"?key={api_key}"
    )


def build_gemini_setup(model: str = DEFAULT_GEMINI_LIVE_MODEL, voice: str = "Aoede") -> dict[str, Any]:
    return {
        "setup": {
            "model": model,
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}},
            },
            "systemInstruction": {"parts": [{"text": _SYSTEM_INSTRUCTION}]},
            "tools": GEMINI_TOOLS,
            "inputAudioTranscription": {},
            "outputAudioTranscription": {},
        }
    }


def build_openai_session_update(voice: str = "coral") -> dict[str, Any]:
    return {
        "type": "session.update",
        "session": {
            "modalities": ["audio", "text"],
            "instructions": _SYSTEM_INSTRUCTION,
            "voice": voice,
            "input_audio_format": "pcm16",
            "output_audio_format": "pcm16",
            "turn_detection": {"type": "server_vad"},
            "input_audio_transcription": {"model": "whisper-1"},
        },
    }


def _extract_gemini_events(raw_msg: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    sc = raw_msg.get("serverContent")
    if not isinstance(sc, dict):
        return out
    if sc.get("interrupted"):
        out.append({"type": "interrupted"})
    it = sc.get("inputTranscription")
    if isinstance(it, dict) and it.get("text"):
        out.append({"type": "transcript", "role": "user", "text": redact_secrets(str(it["text"]))})
    ot = sc.get("outputTranscription")
    if isinstance(ot, dict) and ot.get("text"):
        out.append({"type": "transcript", "role": "sprite", "text": redact_secrets(str(ot["text"]))})
    mt = sc.get("modelTurn")
    if isinstance(mt, dict):
        for part in mt.get("parts") or []:
            inline = part.get("inlineData") if isinstance(part, dict) else None
            if isinstance(inline, dict) and inline.get("data"):
                out.append({"type": "audio", "pcm16": str(inline["data"]), "sample_rate": 24000})
    return out


def _extract_openai_events(raw_msg: dict[str, Any]) -> list[dict[str, Any]]:
    mtype = str(raw_msg.get("type", ""))
    if mtype == "response.audio.delta" and raw_msg.get("delta"):
        return [{"type": "audio", "pcm16": str(raw_msg["delta"]), "sample_rate": 24000}]
    if mtype == "input_audio_buffer.speech_started":
        return [{"type": "interrupted"}]
    if mtype == "response.audio_transcript.delta" and raw_msg.get("delta"):
        return [{"type": "transcript", "role": "sprite", "text": redact_secrets(str(raw_msg["delta"]))}]
    if mtype == "conversation.item.input_audio_transcription.completed" and raw_msg.get("transcript"):
        return [{"type": "transcript", "role": "user", "text": redact_secrets(str(raw_msg["transcript"]))}]
    if mtype == "error":
        err = raw_msg.get("error") or {}
        msg = err.get("message", "realtime_error") if isinstance(err, dict) else str(err)
        return [{"type": "error", "message": redact_secrets(str(msg))}]
    return []


async def bridge_realtime_session(
    client_ws: WebSocket,
    *,
    provider: str,
    api_key: str,
    voice: str = "",
    tool_executor: Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]] | None = None,
) -> None:
    """Bidirectional PCM16 bridge keeping DPAPI API keys strictly on the local Python server."""
    import websockets

    chosen = provider.strip().lower()
    if chosen not in {"gemini", "openai"}:
        await client_ws.send_text(json.dumps({"type": "error", "message": f"Unsupported provider: {provider}"}))
        return

    if chosen == "gemini":
        url = build_gemini_ws_url(api_key)
        headers: dict[str, str] = {}
        init_frame = build_gemini_setup(voice=voice or "Aoede")
        sample_rate = 16000
    else:
        url = f"wss://api.openai.com/v1/realtime?model={DEFAULT_OPENAI_REALTIME_MODEL}"
        headers = {"Authorization": f"Bearer {api_key}", "OpenAI-Beta": "realtime=v1"}
        init_frame = build_openai_session_update(voice=voice or "coral")
        sample_rate = 24000

    try:
        async with websockets.connect(url, additional_headers=headers or None, max_size=8 * 1024 * 1024) as upstream:
            await upstream.send(json.dumps(init_frame))
            await client_ws.send_text(
                json.dumps({"type": "ready", "provider": chosen, "input_sample_rate": sample_rate, "output_sample_rate": 24000})
            )

            async def _client_to_upstream() -> None:
                while True:
                    raw = await client_ws.receive_text()
                    msg = json.loads(raw)
                    mtype = msg.get("type")
                    if mtype == "stop":
                        break
                    if mtype == "audio" and msg.get("pcm16"):
                        payload: dict[str, Any]
                        if chosen == "gemini":
                            payload = {
                                "realtimeInput": {
                                    "audio": {"mimeType": "audio/pcm;rate=16000", "data": str(msg["pcm16"])}
                                }
                            }
                        else:
                            payload = {"type": "input_audio_buffer.append", "audio": str(msg["pcm16"])}
                        await upstream.send(json.dumps(payload))
                    elif mtype == "text" and msg.get("text"):
                        txt = str(msg["text"])
                        text_payload: dict[str, Any]
                        if chosen == "gemini":
                            text_payload = {
                                "clientContent": {
                                    "turns": [{"role": "user", "parts": [{"text": txt}]}],
                                    "turnComplete": True,
                                }
                            }
                        else:
                            text_payload = {
                                "type": "conversation.item.create",
                                "item": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": txt}]},
                            }
                        await upstream.send(json.dumps(text_payload))
                        if chosen == "openai":
                            await upstream.send(json.dumps({"type": "response.create"}))

            async def _upstream_to_client() -> None:
                async for raw in upstream:
                    parsed = json.loads(raw if isinstance(raw, str) else raw.decode("utf-8", errors="ignore"))
                    if chosen == "gemini" and tool_executor is not None and isinstance(parsed.get("toolCall"), dict):
                        fcs = parsed["toolCall"].get("functionCalls") or []
                        responses: list[dict[str, Any]] = []
                        for fc in fcs:
                            fname = str(fc.get("name", ""))
                            fargs = fc.get("args") if isinstance(fc.get("args"), dict) else {}
                            fid = fc.get("id")
                            try:
                                result = await tool_executor(fname, fargs)
                            except Exception as tool_exc:
                                result = {"ok": False, "error": redact_secrets(str(tool_exc)[:240])}
                            if result.get("theme_change"):
                                await client_ws.send_text(json.dumps({"type": "theme", "theme": result["theme_change"]}))
                            if result.get("voice_change"):
                                await client_ws.send_text(json.dumps({"type": "voice_change", "voice_change": result["voice_change"]}))
                            responses.append({"id": fid, "name": fname, "response": {"result": result}})
                        if responses:
                            await upstream.send(json.dumps({"toolResponse": {"functionResponses": responses}}))
                        continue
                    events = _extract_gemini_events(parsed) if chosen == "gemini" else _extract_openai_events(parsed)
                    for ev in events:
                        await client_ws.send_text(json.dumps(ev))

            c2u = asyncio.create_task(_client_to_upstream())
            u2c = asyncio.create_task(_upstream_to_client())
            done, pending = await asyncio.wait({c2u, u2c}, return_when=asyncio.FIRST_COMPLETED)
            for t in pending:
                t.cancel()
            for t in done:
                exc = t.exception()
                if exc and not isinstance(exc, WebSocketDisconnect):
                    raise exc
    except WebSocketDisconnect:
        return
    except Exception as exc:
        err_msg = redact_secrets(str(exc)).replace(api_key, "[REDACTED]")
        _LOG.warning("realtime bridge error (%s): %s", chosen, err_msg)
        try:
            await client_ws.send_text(json.dumps({"type": "error", "message": err_msg}))
        except Exception as send_exc:
            _LOG.debug("realtime error send skipped: %s", send_exc)
