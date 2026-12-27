from __future__ import annotations

import collections
import sys
import time
import types
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import cv2
import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
p = str(ROOT / "01_core")
if p not in sys.path:
    sys.path.insert(0, p)

from sprite_core.gesture_engine import (  # noqa: E402
    OpenCVGestureEngine,
    _annotate_frame,
    _dispatch_media_key,
    classify_hand_gesture,
)
from sprite_core.vision_eyes import (  # noqa: E402
    _resize_bgr_for_vision,
    capture_screen_jpeg,
    capture_webcam_jpeg,
    describe_image_with_gemini,
    opencv_available,
    see_and_describe,
)
from sprite_core.whatsapp_desktop import (  # noqa: E402
    _focus_whatsapp_compose_box,
    _focus_whatsapp_window,
    _ui_auto_available,
    search_whatsapp_contact,
    select_whatsapp_result,
    send_whatsapp_desktop,
)


def _skin_bgr() -> tuple[int, int, int]:
    ycrcb = np.uint8([[[160, 150, 100]]])
    bgr = cv2.cvtColor(ycrcb, cv2.COLOR_YCrCb2BGR)[0, 0]
    return int(bgr[0]), int(bgr[1]), int(bgr[2])


def _make_palm_frame(w: int = 320, h: int = 240) -> np.ndarray:
    frame = np.zeros((h, w, 3), dtype=np.uint8)
    color = _skin_bgr()
    cx, cy = w // 2, int(h * 0.6)
    cv2.circle(frame, (cx, cy), 42, color, -1)
    for angle_deg in (-60, -30, 0, 30, 60):
        rad = np.deg2rad(angle_deg - 90)
        ex = int(cx + np.cos(rad) * 95)
        ey = int(cy + np.sin(rad) * 95)
        cv2.line(frame, (cx, cy), (ex, ey), color, 18)
    return frame


def test_whatsapp_desktop_dry_run_validation_and_mocked_helpers() -> None:
    # Validation & dry_run
    assert search_whatsapp_contact("   ")["error"] == "missing_contact"
    s_dry = search_whatsapp_contact(" Mom ", select_index=99, dry_run=True)
    assert s_dry == {"ok": True, "dry_run": True, "contact": "Mom", "select_index": 10, "action": "search_only"}

    assert select_whatsapp_result(0, dry_run=True)["select_index"] == 1
    assert select_whatsapp_result(2, contact="Mom", dry_run=True)["contact"] == "Mom"

    assert send_whatsapp_desktop("", "hi")["error"] == "missing_contact_or_message"
    assert send_whatsapp_desktop("Mom", "")["error"] == "missing_contact_or_message"
    w_dry = send_whatsapp_desktop("Mom", "Hi there", select_index=0, press_enter=False, dry_run=True)
    assert w_dry == {"ok": True, "dry_run": True, "contact": "Mom", "message": "Hi there", "select_index": 1, "press_enter": False}

    # Missing pyautogui/pyperclip
    with patch("sprite_core.whatsapp_desktop._ui_auto_available", return_value=False):
        assert search_whatsapp_contact("Mom")["error"] == "pyautogui_or_pyperclip_missing"
        assert select_whatsapp_result(1)["error"] == "pyautogui_or_pyperclip_missing"
        assert send_whatsapp_desktop("Mom", "hi")["error"] == "pyautogui_or_pyperclip_missing"
    assert isinstance(_ui_auto_available(), bool)

    # _focus_whatsapp_window branches
    ps_win = MagicMock(title="Windows PowerShell - WhatsApp", isMinimized=False)
    wa_win = MagicMock(title="WhatsApp", isMinimized=True, left=10, top=20, width=800, height=600)
    fake_gw = types.SimpleNamespace(getWindowsWithTitle=lambda _t: [ps_win, wa_win])
    with (
        patch.dict(sys.modules, {"pygetwindow": fake_gw}),
        patch("sprite_core.whatsapp_desktop.time.sleep"),
    ):
        found = _focus_whatsapp_window(timeout_s=0.5)
        assert found is wa_win
        wa_win.restore.assert_called_once()
        wa_win.activate.assert_called_once()

    fake_gw_empty = types.SimpleNamespace(getWindowsWithTitle=lambda _t: [])
    with (
        patch.dict(sys.modules, {"pygetwindow": fake_gw_empty}),
        patch("sprite_core.whatsapp_desktop.time.sleep"),
    ):
        assert _focus_whatsapp_window(timeout_s=0.05) is None

    # _focus_whatsapp_compose_box: UIA match, last edit, fallback click, unfocused
    fake_pyauto = MagicMock()
    msg_ctrl = MagicMock()
    msg_ctrl.is_enabled.return_value = True
    msg_ctrl.is_visible.return_value = True
    msg_ctrl.window_text.return_value = "Type a message"
    msg_ctrl.element_info.name = "Message"
    fake_uia_win = MagicMock()
    fake_uia_win.descendants.return_value = [msg_ctrl]
    fake_desktop = MagicMock()
    fake_desktop.return_value.window.return_value = fake_uia_win
    with patch.dict(sys.modules, {"pyautogui": fake_pyauto, "pywinauto": types.SimpleNamespace(Desktop=fake_desktop)}):
        assert _focus_whatsapp_compose_box(wa_win) == "uia_message_edit"
        msg_ctrl.window_text.return_value = "search"
        msg_ctrl.element_info.name = "other"
        assert _focus_whatsapp_compose_box(wa_win) == "uia_last_edit"
        fake_desktop.side_effect = RuntimeError("no uia")
        assert _focus_whatsapp_compose_box(wa_win) == "window_bottom_click"
        fake_pyauto.click.assert_called_once()
        assert _focus_whatsapp_compose_box(None) == "unfocused"

    # Mocked search/select/send without real OS calls
    fake_clip = MagicMock()
    fake_clip.paste.return_value = "old-clip"
    with (
        patch("sprite_core.whatsapp_desktop._ui_auto_available", return_value=True),
        patch("sprite_core.whatsapp_desktop._focus_whatsapp_window", return_value=wa_win),
        patch("sprite_core.whatsapp_desktop._focus_whatsapp_compose_box", return_value="uia_message_edit"),
        patch("sprite_core.whatsapp_desktop.os.startfile", create=True),
        patch("sprite_core.whatsapp_desktop.time.sleep"),
        patch.dict(sys.modules, {"pyautogui": fake_pyauto, "pyperclip": fake_clip}),
    ):
        assert search_whatsapp_contact("Mom", select_index=2)["ok"] is True
        assert select_whatsapp_result(2)["ok"] is True
        sent = send_whatsapp_desktop("Mom", "Hello!", press_enter=True)
        assert sent["ok"] is True and sent["sent"] is True and sent["focus_method"] == "uia_message_edit"
        # Restore clipboard called
        fake_clip.copy.assert_any_call("old-clip")

    # Window not focused & exception paths
    with (
        patch("sprite_core.whatsapp_desktop._ui_auto_available", return_value=True),
        patch("sprite_core.whatsapp_desktop._focus_whatsapp_window", return_value=None),
        patch("sprite_core.whatsapp_desktop.os.startfile", create=True),
        patch.dict(sys.modules, {"pyautogui": fake_pyauto, "pyperclip": fake_clip}),
    ):
        assert search_whatsapp_contact("Mom")["error"] == "whatsapp_window_not_focused"
        assert select_whatsapp_result(1)["error"] == "whatsapp_window_not_focused"
        assert send_whatsapp_desktop("Mom", "hi")["error"] == "whatsapp_window_not_focused"

    fake_pyauto.hotkey.side_effect = RuntimeError("hotkey fail")
    with (
        patch("sprite_core.whatsapp_desktop._ui_auto_available", return_value=True),
        patch("sprite_core.whatsapp_desktop._focus_whatsapp_window", return_value=wa_win),
        patch("sprite_core.whatsapp_desktop.os.startfile", create=True),
        patch("sprite_core.whatsapp_desktop.time.sleep"),
        patch.dict(sys.modules, {"pyautogui": fake_pyauto, "pyperclip": fake_clip}),
    ):
        assert search_whatsapp_contact("Mom")["error"] == "hotkey fail"
        assert send_whatsapp_desktop("Mom", "hi")["error"] == "hotkey fail"


def test_gesture_engine_synthetic_frames_cooldown_and_mocked_capture() -> None:
    color = _skin_bgr()
    # Blank frame -> NONE
    g_blank, _ = classify_hand_gesture(np.zeros((240, 320, 3), dtype=np.uint8), collections.deque(maxlen=8))
    assert g_blank == "NONE"

    # Tiny blob -> NONE
    tiny = np.zeros((240, 320, 3), dtype=np.uint8)
    cv2.circle(tiny, (160, 120), 8, color, -1)
    assert classify_hand_gesture(tiny, collections.deque(maxlen=8))[0] == "NONE"

    # Solid circle -> FIST_CLENCH
    fist = np.zeros((240, 320, 3), dtype=np.uint8)
    cv2.circle(fist, (160, 120), 55, color, -1)
    g_fist, info_fist = classify_hand_gesture(fist, collections.deque(maxlen=8))
    assert g_fist == "FIST_CLENCH"

    # High and low solid circles
    high = np.zeros((240, 320, 3), dtype=np.uint8)
    cv2.ellipse(high, (160, 36), (60, 35), 0, 0, 360, color, -1)
    assert classify_hand_gesture(high, collections.deque(maxlen=8))[0] in {"FIST_CLENCH", "HAND_HIGH"}

    low = np.zeros((240, 320, 3), dtype=np.uint8)
    cv2.ellipse(low, (160, 205), (60, 35), 0, 0, 360, color, -1)
    assert classify_hand_gesture(low, collections.deque(maxlen=8))[0] in {"FIST_CLENCH", "HAND_LOW"}

    # Open palm synthetic frame
    palm = _make_palm_frame()
    g_palm, info_palm = classify_hand_gesture(palm, collections.deque(maxlen=8))
    assert g_palm in {"OPEN_PALM", "PEACE_SIGN", "TRACKING", "HAND_HIGH", "FIST_CLENCH"}

    # Swipe right and swipe left
    now = time.monotonic()
    hist_r: collections.deque[tuple[int, float]] = collections.deque([(10, now - 0.2), (60, now - 0.15), (120, now - 0.1)], maxlen=8)
    right = np.zeros((240, 320, 3), dtype=np.uint8)
    cv2.circle(right, (250, 120), 50, color, -1)
    assert classify_hand_gesture(right, hist_r)[0] == "SWIPE_RIGHT"

    hist_l: collections.deque[tuple[int, float]] = collections.deque([(300, now - 0.2), (240, now - 0.15), (180, now - 0.1)], maxlen=8)
    left = np.zeros((240, 320, 3), dtype=np.uint8)
    cv2.circle(left, (60, 120), 50, color, -1)
    assert classify_hand_gesture(left, hist_l)[0] == "SWIPE_LEFT"

    # _annotate_frame with and without contour
    ann1 = _annotate_frame(palm, g_palm, info_palm, 24.5, False)
    ann2 = _annotate_frame(palm, "FIST_CLENCH", {"contour": None, "points": []}, 10.0, True)
    assert ann1.shape == palm.shape and ann2.shape == palm.shape
    assert info_fist["area"] > 0

    # _dispatch_media_key mocked
    fake_pyauto = MagicMock()
    with patch.dict(sys.modules, {"pyautogui": fake_pyauto}):
        _dispatch_media_key("playpause")
        fake_pyauto.press.assert_called_once_with("playpause")
        fake_pyauto.press.side_effect = RuntimeError("fail")
        _dispatch_media_key("nexttrack")

    # Cooldown and fist pause
    seen: list[str] = []
    eng = OpenCVGestureEngine(on_gesture=seen.append)
    with patch("sprite_core.gesture_engine._dispatch_media_key") as mk:
        eng._trigger("FIST_CLENCH")
        assert eng.status()["paused"] is True
        eng._last_gesture_at = 0.0  # bypass cooldown to test fist pause block
        eng._trigger("OPEN_PALM")
        assert seen == ["FIST_CLENCH"]
        eng._paused_until = 0.0
        eng._last_gesture_at = 0.0
        eng._trigger("PEACE_SIGN")
        mk.assert_called_once_with("playpause")
        eng._trigger("SWIPE_RIGHT")  # blocked by cooldown
        assert seen == ["FIST_CLENCH", "PEACE_SIGN"]

    # Mocked start / GUI fallback / frame processing / stop
    fake_frame = _make_palm_frame(640, 480)
    fake_cap = MagicMock()
    fake_cap.isOpened.return_value = True
    reads = [(True, fake_frame), (False, None), (True, fake_frame)]

    def _read():
        return reads.pop(0) if reads else (True, fake_frame)

    fake_cap.read.side_effect = _read
    with (
        patch("cv2.VideoCapture", return_value=fake_cap),
        patch("cv2.namedWindow", side_effect=RuntimeError("no gui")),
        patch("sprite_core.gesture_engine._dispatch_media_key"),
    ):
        st = eng.start(camera_index=0, show_window=True)
        assert st["ok"] is True and st["started"] is True
        assert st["window_active"] is False and st["show_window"] is False
        assert "gui_window_unavailable" in st["last_error"]
        assert eng.start()["already_running"] is True
        time.sleep(0.15)
        assert eng.get_latest_jpeg() is not None
        stopped = eng.stop()
        assert stopped["ok"] is True and stopped["stopped"] is True
        assert eng.get_latest_jpeg() is None
    fake_cap.release.assert_called()

    # Camera unavailable error path
    closed_cap = MagicMock()
    closed_cap.isOpened.return_value = False
    with patch("cv2.VideoCapture", return_value=closed_cap):
        bad_start = eng.start(camera_index=9, show_window=False)
        assert bad_start["ok"] is False and bad_start["error"] == "camera_unavailable_or_permission_denied"


@pytest.mark.asyncio
async def test_vision_eyes_resize_capture_gemini_fallback_and_remember(tmp_path: Path) -> None:
    assert opencv_available() is True

    # Resize wide vs narrow frame
    wide = np.zeros((600, 2000, 3), dtype=np.uint8)
    resized = _resize_bgr_for_vision(wide, max_width=1024)
    assert resized.shape[1] == 1024
    narrow = np.zeros((480, 640, 3), dtype=np.uint8)
    assert _resize_bgr_for_vision(narrow, max_width=1024).shape == (480, 640, 3)

    # capture_webcam_jpeg branches
    with patch("sprite_core.vision_eyes.opencv_available", return_value=False):
        assert capture_webcam_jpeg()["error"] == "opencv_not_installed"

    closed_cap = MagicMock()
    closed_cap.isOpened.return_value = False
    with patch("cv2.VideoCapture", return_value=closed_cap):
        assert capture_webcam_jpeg()["error"] == "camera_unavailable_or_permission_denied"

    empty_cap = MagicMock()
    empty_cap.isOpened.return_value = True
    empty_cap.read.return_value = (False, None)
    with patch("cv2.VideoCapture", return_value=empty_cap), patch("sprite_core.vision_eyes.time.sleep"):
        assert capture_webcam_jpeg()["error"] == "camera_frame_read_failed"

    ok_cap = MagicMock()
    ok_cap.isOpened.return_value = True
    ok_cap.read.return_value = (True, narrow)
    with patch("cv2.VideoCapture", return_value=ok_cap), patch("sprite_core.vision_eyes.time.sleep"):
        cam_ok = capture_webcam_jpeg(save_dir=tmp_path / "shots")
        assert cam_ok["ok"] is True and Path(cam_ok["path"]).is_file() and cam_ok["jpeg"]

    # capture_screen_jpeg: mss path + Pillow fallback with resize
    fake_raw = MagicMock(size=(1600, 900), rgb=bytes(1600 * 900 * 3))
    fake_sct = MagicMock()
    fake_sct.__enter__.return_value = fake_sct
    fake_sct.monitors = [{"left": 0}, {"left": 0}]
    fake_sct.grab.return_value = fake_raw
    fake_mss = types.SimpleNamespace(mss=lambda: fake_sct)
    with patch.dict(sys.modules, {"mss": fake_mss}):
        scr = capture_screen_jpeg(save_dir=tmp_path / "scr")
        assert scr["ok"] is True and scr["engine"] == "mss" and scr["width"] == 1280 and Path(scr["path"]).is_file()

    from PIL import Image

    fake_mss_err = types.SimpleNamespace(mss=MagicMock(side_effect=RuntimeError("no mss")))
    with (
        patch.dict(sys.modules, {"mss": fake_mss_err}),
        patch("PIL.ImageGrab.grab", return_value=Image.new("RGB", (640, 480), (10, 20, 30))),
    ):
        scr2 = capture_screen_jpeg()
        assert scr2["ok"] is True and scr2["engine"] == "pillow"

    # Gemini fallback chain: model 1 raises (redacts key), model 2 empty, model 3 succeeds
    api_key = "fake-gem-" + "1234567890"
    r_empty = MagicMock()
    r_empty.raise_for_status = MagicMock()
    r_empty.json.return_value = {"candidates": [{"content": {"parts": []}}]}
    r_ok = MagicMock()
    r_ok.raise_for_status = MagicMock()
    r_ok.json.return_value = {"candidates": [{"content": {"parts": [{"text": "A blue mug."}]}}]}
    mock_client = AsyncMock()
    mock_client.__aenter__.return_value.post = AsyncMock(side_effect=[RuntimeError(f"bad {api_key}"), r_empty, r_ok])
    with patch("sprite_core.vision_eyes.httpx.AsyncClient", return_value=mock_client):
        g_ok = await describe_image_with_gemini(b"jpg", api_key, question="what is it?")
    assert g_ok["ok"] is True and g_ok["model"] == "gemini-3.5-flash"

    mock_client.__aenter__.return_value.post = AsyncMock(side_effect=RuntimeError(f"quota {api_key}"))
    with patch("sprite_core.vision_eyes.httpx.AsyncClient", return_value=mock_client):
        g_fail = await describe_image_with_gemini(b"jpg", api_key)
    assert g_fail["ok"] is False and api_key not in g_fail["error"] and "[REDACTED]" in g_fail["error"]

    # see_and_describe with frame_override_jpeg, failure fallback, and memory remember
    fake_mem = MagicMock()
    with patch("sprite_core.vision_eyes.describe_image_with_gemini", new=AsyncMock(return_value={"ok": True, "description": "Keyboard", "model": "m1"})):
        res = await see_and_describe("camera", api_key=api_key, memory=fake_mem, remember=True, frame_override_jpeg=b"\xff\xd8jpg")
    assert res["ok"] is True and res["source"] == "camera_live_shared" and res["remembered"] is True
    fake_mem.remember_fact.assert_called_once()

    with patch("sprite_core.vision_eyes.describe_image_with_gemini", new=AsyncMock(return_value={"ok": False, "error": "down"})):
        res_err = await see_and_describe("camera", api_key=api_key, frame_override_jpeg=b"\xff\xd8jpg")
    assert res_err["ok"] is True and res_err["vision_error"] == "down"

    with patch("sprite_core.vision_eyes.capture_webcam_jpeg", return_value={"ok": False, "error": "busy"}):
        assert (await see_and_describe("camera"))["error"] == "busy"
