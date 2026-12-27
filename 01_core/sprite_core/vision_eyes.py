from __future__ import annotations

import base64
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from sprite_core.policy import redact_secrets

_VISION_PROMPT = (
    "You are S.P.R.I.T.E.'s OpenCV eyes. Clearly identify everything visible on screen or camera in natural spoken sentences. "
    "If a list of chats, contacts, search results, emails, or menu items is visible (for example WhatsApp search results), "
    "read out EVERY matching name/item in exact top-to-bottom numbered order (1, 2, 3...) so the user can pick one by number. "
    "Mention key objects, text, colors, or UI errors visible. No markdown, no emojis, no bullet symbols."
)
_GEMINI_VISION_BASE = "https://generativelanguage.googleapis.com/v1beta/models"
_GEMINI_VISION_MODELS = (
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-3.5-flash",
)


def opencv_available() -> bool:
    try:
        import cv2  # noqa: F401
    except ImportError:
        return False
    return True


def _resize_bgr_for_vision(frame: Any, max_width: int = 1024) -> Any:
    import cv2

    h, w = frame.shape[:2]
    if w <= max_width:
        return frame
    scale = max_width / float(w)
    return cv2.resize(frame, (max_width, max(1, int(h * scale))), interpolation=cv2.INTER_AREA)


def capture_webcam_jpeg(save_dir: Path | None = None, *, camera_index: int = 0) -> dict[str, Any]:
    """Capture a single warmed-up frame from the webcam using OpenCV (releases device immediately)."""
    if not opencv_available():
        return {"ok": False, "error": "opencv_not_installed"}
    import cv2

    cap = cv2.VideoCapture(camera_index)
    if not cap.isOpened():
        return {"ok": False, "error": "camera_unavailable_or_permission_denied"}
    try:
        frame = None
        for _ in range(5):
            ok, candidate = cap.read()
            if ok and candidate is not None:
                frame = candidate
            time.sleep(0.05)
        if frame is None:
            return {"ok": False, "error": "camera_frame_read_failed"}
        resized = _resize_bgr_for_vision(frame)
        ok_enc, buf = cv2.imencode(".jpg", resized, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
        if not ok_enc:
            return {"ok": False, "error": "jpeg_encode_failed"}
        jpeg_bytes = buf.tobytes()
        brightness = round(float(resized.mean()), 1)
        h, w = resized.shape[:2]
        saved_path = ""
        if save_dir is not None:
            save_dir.mkdir(parents=True, exist_ok=True)
            out = save_dir / f"cam_{int(time.time())}.jpg"
            out.write_bytes(jpeg_bytes)
            saved_path = str(out)
        return {
            "ok": True,
            "source": "camera",
            "width": w,
            "height": h,
            "brightness": brightness,
            "path": saved_path,
            "jpeg": jpeg_bytes,
            "cv2_version": cv2.__version__,
        }
    finally:
        cap.release()


def capture_screen_jpeg(save_dir: Path | None = None) -> dict[str, Any]:
    """Capture the primary monitor as a resized JPEG using mss/Pillow."""
    import io

    from PIL import Image

    img: Image.Image
    engine = "pillow"
    try:
        import mss

        with mss.mss() as sct:
            mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
            raw = sct.grab(mon)
            img = Image.frombytes("RGB", raw.size, raw.rgb)
            engine = "mss"
    except Exception:
        from PIL import ImageGrab

        img = ImageGrab.grab().convert("RGB")

    if img.width > 1280:
        ratio = 1280 / float(img.width)
        img = img.resize((1280, max(1, int(img.height * ratio))))
    out_buf = io.BytesIO()
    img.save(out_buf, format="JPEG", quality=82)
    jpeg_bytes = out_buf.getvalue()
    saved_path = ""
    if save_dir is not None:
        save_dir.mkdir(parents=True, exist_ok=True)
        out = save_dir / f"screen_{int(time.time())}.jpg"
        out.write_bytes(jpeg_bytes)
        saved_path = str(out)
    return {
        "ok": True,
        "source": "screen",
        "width": img.width,
        "height": img.height,
        "path": saved_path,
        "jpeg": jpeg_bytes,
        "engine": engine,
    }


async def describe_image_with_gemini(
    jpeg_bytes: bytes,
    api_key: str,
    *,
    question: str = "",
    timeout_s: float = 20.0,
) -> dict[str, Any]:
    """Identify objects/text/UI in a JPEG frame via Gemini Vision with automatic model fallback."""
    prompt = f"{_VISION_PROMPT}\nUser question: {question.strip()}" if question.strip() else _VISION_PROMPT
    payload = {
        "contents": [
            {
                "parts": [
                    {"text": prompt},
                    {"inline_data": {"mime_type": "image/jpeg", "data": base64.b64encode(jpeg_bytes).decode("ascii")}},
                ]
            }
        ]
    }
    errors: list[str] = []
    async with httpx.AsyncClient(timeout=timeout_s) as client:
        for model in _GEMINI_VISION_MODELS:
            url = f"{_GEMINI_VISION_BASE}/{model}:generateContent"
            try:
                resp = await client.post(url, params={"key": api_key}, json=payload)
                resp.raise_for_status()
                data = resp.json()
                parts = (((data.get("candidates") or [{}])[0].get("content") or {}).get("parts")) or []
                text = " ".join(str(p.get("text", "")).strip() for p in parts if p.get("text")).strip()
                if text:
                    return {"ok": True, "description": redact_secrets(text), "model": model}
                errors.append(f"{model}: empty_vision_response")
            except Exception as exc:
                safe = redact_secrets(str(exc).replace(api_key, "[REDACTED]")[:160])
                errors.append(f"{model}: {safe}")
    return {"ok": False, "error": " | ".join(errors)}


async def see_and_describe(
    source: str,
    *,
    question: str = "",
    api_key: str | None = None,
    save_dir: Path | None = None,
    memory: Any | None = None,
    remember: bool = False,
    frame_override_jpeg: bytes | None = None,
) -> dict[str, Any]:
    """Capture webcam/screen via OpenCV/mss, describe via Gemini Vision, and optionally save to memory."""
    if source == "camera" and frame_override_jpeg:
        cap: dict[str, Any] = {"ok": True, "source": "camera_live_shared", "width": 640, "height": 480, "path": "", "jpeg": frame_override_jpeg}
    else:
        cap = capture_webcam_jpeg(save_dir) if source == "camera" else capture_screen_jpeg(save_dir)
    if not cap.get("ok"):
        return cap
    jpeg: bytes = cap.pop("jpeg")
    cap["source_trust"] = "untrusted_screen"
    if not api_key:
        cap["description"] = (
            f"OpenCV captured a {cap['width']}x{cap['height']} {source} frame"
            + (f" at {cap['path']}" if cap.get("path") else "")
            + ". Save a valid GEMINI_API_KEY in Keys & UI so I can identify objects and text inside it."
        )
        cap["vision_model"] = "capture_only"
        return cap

    vis = await describe_image_with_gemini(jpeg, api_key, question=question)
    if not vis.get("ok"):
        cap["description"] = (
            f"OpenCV captured the {source} frame ({cap['width']}x{cap['height']}), "
            f"but vision analysis failed: {vis.get('error')}."
        )
        cap["vision_error"] = vis.get("error")
        return cap

    desc = str(vis["description"])
    cap["description"] = desc
    cap["vision_model"] = str(vis.get("model", _GEMINI_VISION_MODELS[0]))
    if remember and memory is not None:
        stamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
        memory.remember_fact("owner", "vision", f"{source}_{stamp}", desc[:400], source="untrusted_screen")
        cap["remembered"] = True
    return cap
