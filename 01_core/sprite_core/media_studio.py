from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any

from sprite_core.policy import redact_secrets
from sprite_core.voice_tts import neural_tts_available, synthesize_mp3

_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def _slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return (slug or "short")[:40]


def _render_slide(path: Path, title: str, body: str, badge: str) -> None:
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (1080, 1920), (8, 12, 24))
    draw = ImageDraw.Draw(img)
    draw.rectangle([0, 0, 1080, 18], fill=(239, 35, 60))
    draw.rectangle([0, 1902, 1080, 1920], fill=(56, 189, 248))
    draw.rounded_rectangle([64, 140, 1016, 1780], radius=36, outline=(56, 189, 248), width=4)

    font_big = ImageFont.load_default(size=64)
    font_med = ImageFont.load_default(size=44)
    font_sm = ImageFont.load_default(size=32)

    draw.text((120, 220), badge.upper(), fill=(239, 35, 60), font=font_sm)
    draw.text((120, 340), title[:26], fill=(241, 245, 249), font=font_big)

    words = body.split()
    lines: list[str] = []
    cur = ""
    for w in words:
        cand = f"{cur} {w}".strip()
        if len(cand) > 30:
            lines.append(cur)
            cur = w
        else:
            cur = cand
    if cur:
        lines.append(cur)
    y = 560
    for ln in lines[:12]:
        draw.text((120, y), ln, fill=(186, 230, 253), font=font_med)
        y += 76
    draw.text((120, 1660), "Created by Sprite Creator Studio", fill=(148, 163, 184), font=font_sm)
    img.save(path)


async def create_video_pack(
    topic: str,
    script: str,
    out_root: Path,
    *,
    platform: str = "youtube_shorts",
    lang: str = "en-IN",
    voice: str = "en-IN",
) -> dict[str, Any]:
    """Generate a ready-to-post YouTube Shorts / Instagram Reels local content pack."""
    clean_topic = redact_secrets(topic.strip())
    clean_script = redact_secrets(script.strip())
    if not clean_topic or not clean_script:
        return {"ok": False, "error": "missing_topic_or_script"}

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    pack_dir = out_root / f"{stamp}_{_slugify(clean_topic)}"
    pack_dir.mkdir(parents=True, exist_ok=True)

    tags = [f"#{w}" for w in re.findall(r"[a-z0-9]+", clean_topic.lower())[:5]] + ["#shorts", "#reels", "#ai"]
    metadata = {
        "topic": clean_topic,
        "platform": platform,
        "title": f"{clean_topic.title()[:70]} #Shorts",
        "description": f"{clean_script}\n\n{' '.join(tags)}",
        "hashtags": tags,
        "upload_note": (
            "Auto-upload requires official OAuth credentials: YouTube Data API v3 (client_secrets.json) "
            "or Meta Instagram Graph API token, always confirmed via HITL before posting."
        ),
    }
    (pack_dir / "metadata.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    (pack_dir / "script.md").write_text(f"# {metadata['title']}\n\n{clean_script}\n\n{' '.join(tags)}\n", encoding="utf-8")

    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", clean_script) if s.strip()] or [clean_script]
    slide_paths: list[str] = []
    for idx, chunk in enumerate(sentences[:3], start=1):
        p = pack_dir / f"slide_{idx}.png"
        _render_slide(p, clean_topic if idx == 1 else f"Part {idx}", chunk, f"{platform} · {idx}/3")
        slide_paths.append(str(p))

    voiceover_path = ""
    if neural_tts_available():
        try:
            mp3 = await synthesize_mp3(clean_script, lang=lang, voice=voice)
            if mp3:
                vp = pack_dir / "voiceover.mp3"
                vp.write_bytes(mp3)
                voiceover_path = str(vp)
        except Exception:
            voiceover_path = ""

    mp4_path = ""
    ffmpeg_bin = shutil.which("ffmpeg")
    if ffmpeg_bin and voiceover_path and slide_paths:
        out_mp4 = pack_dir / "final_short.mp4"
        proc = subprocess.run(  # noqa: S603
            [
                ffmpeg_bin,
                "-y",
                "-loop",
                "1",
                "-i",
                slide_paths[0],
                "-i",
                voiceover_path,
                "-c:v",
                "libx264",
                "-tune",
                "stillimage",
                "-c:a",
                "aac",
                "-shortest",
                str(out_mp4),
            ],
            capture_output=True,
            text=True,
            timeout=60.0,
            check=False,
            creationflags=_CREATE_NO_WINDOW,
        )
        if proc.returncode == 0 and out_mp4.is_file():
            mp4_path = str(out_mp4)

    return {
        "ok": True,
        "pack_dir": str(pack_dir),
        "slides": slide_paths,
        "voiceover_mp3": voiceover_path,
        "final_mp4": mp4_path,
        "ffmpeg_available": bool(ffmpeg_bin),
        "hint": "" if ffmpeg_bin else "Install ffmpeg ('winget install Gyan.FFmpeg') to auto-stitch final_short.mp4.",
    }
