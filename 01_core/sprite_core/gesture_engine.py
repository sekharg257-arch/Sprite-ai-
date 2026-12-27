"""Live CPU-only OpenCV camera preview & spatial hand-gesture engine for S.P.R.I.T.E.

Adapted from 13_vendor_reference/Ultron/actions/gesture_control.py (YCrCb skin chrominance
+ convex hull defect topology, 0 MB GPU VRAM, ~2-3% CPU) with safe action guardrails:
- OPEN_PALM    -> emits wake/listen event to EventBus (no destructive OS calls)
- SWIPE_RIGHT  -> next media track
- SWIPE_LEFT   -> previous media track
- PEACE_SIGN   -> play/pause media
- HAND_HIGH    -> volume up
- HAND_LOW     -> volume down
- FIST_CLENCH  -> safe 2.5s gesture pause (does NOT lock Windows unexpectedly)

Exposes `get_latest_jpeg()` so `vision_eyes.see_and_describe('camera')` can inspect the live
frame without contending for `cv2.VideoCapture(0)` while the OpenCV window is open.
"""
from __future__ import annotations

import collections
import logging
import math
import platform
import threading
import time
from collections.abc import Callable
from typing import Any

_LOG = logging.getLogger(__name__)
_IS_WIN = platform.system() == "Windows"
_WINDOW_TITLE = "S.P.R.I.T.E. // OpenCV Hands-Free (Q or Esc to close)"
_GESTURE_COOLDOWN_S = 1.2
_SAFE_GESTURES = frozenset(
    {"OPEN_PALM", "FIST_CLENCH", "SWIPE_RIGHT", "SWIPE_LEFT", "PEACE_SIGN", "HAND_HIGH", "HAND_LOW"}
)


def _dispatch_media_key(key: str) -> None:
    try:
        import pyautogui

        pyautogui.FAILSAFE = True
        pyautogui.press(key)
    except Exception as exc:
        _LOG.debug("media key dispatch skipped (%s): %s", key, exc)


def classify_hand_gesture(frame: Any, history_x: collections.deque[tuple[int, float]]) -> tuple[str, dict[str, Any]]:
    """Classify spatial hand gesture using CPU OpenCV YCrCb mask + convex hull defects."""
    import cv2
    import numpy as np

    h, w = frame.shape[:2]
    ycrcb = cv2.cvtColor(frame, cv2.COLOR_BGR2YCrCb)
    mask = cv2.inRange(ycrcb, np.array([0, 133, 77], dtype=np.uint8), np.array([255, 173, 127], dtype=np.uint8))
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    mask = cv2.erode(mask, kernel, iterations=1)
    mask = cv2.dilate(mask, kernel, iterations=2)
    mask = cv2.GaussianBlur(mask, (5, 5), 0)

    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return "NONE", {"area": 0, "defects": 0, "cx": 0, "cy": 0, "contour": None, "points": []}

    hand = max(contours, key=cv2.contourArea)
    area = float(cv2.contourArea(hand))
    if area < (w * h * 0.045):
        return "NONE", {"area": int(area), "defects": 0, "cx": 0, "cy": 0, "contour": None, "points": []}

    moments = cv2.moments(hand)
    if moments["m00"] == 0:
        return "NONE", {"area": int(area), "defects": 0, "cx": 0, "cy": 0, "contour": None, "points": []}
    cx = int(moments["m10"] / moments["m00"])
    cy = int(moments["m01"] / moments["m00"])
    now = time.monotonic()
    history_x.append((cx, now))

    if len(history_x) >= 4:
        old_x, old_t = history_x[0]
        dt = now - old_t
        if 0.1 <= dt <= 0.6:
            speed = (cx - old_x) / dt
            if speed > (w * 1.4):
                history_x.clear()
                return "SWIPE_RIGHT", {"area": int(area), "defects": 0, "cx": cx, "cy": cy, "contour": hand, "points": []}
            if speed < -(w * 1.4):
                history_x.clear()
                return "SWIPE_LEFT", {"area": int(area), "defects": 0, "cx": cx, "cy": cy, "contour": hand, "points": []}

    hull_idx = cv2.convexHull(hand, returnPoints=False)
    num_defects = 0
    valley_points: list[tuple[int, int]] = []
    if hull_idx is not None and len(hull_idx) > 3 and len(hand) > 3:
        try:
            defects = cv2.convexityDefects(hand, hull_idx)
            if defects is not None:
                for i in range(defects.shape[0]):
                    s, e, f, d = defects[i, 0]
                    start = hand[s][0]
                    end = hand[e][0]
                    far = hand[f][0]
                    a = math.dist(start, end)
                    b = math.dist(start, far)
                    c = math.dist(end, far)
                    if b > 0 and c > 0:
                        angle = math.acos(max(-1.0, min(1.0, (b * b + c * c - a * a) / (2 * b * c))))
                        if angle <= (math.pi / 2.0) and d > 3200:
                            num_defects += 1
                            valley_points.append((int(far[0]), int(far[1])))
        except Exception as exc:
            _LOG.debug("convexityDefects skipped: %s", exc)

    hull_pts = cv2.convexHull(hand)
    hull_area = float(cv2.contourArea(hull_pts))
    solidity = area / hull_area if hull_area > 0 else 0.0

    if num_defects >= 3:
        gesture = "OPEN_PALM"
    elif num_defects == 0 and solidity > 0.80:
        gesture = "FIST_CLENCH"
    elif num_defects == 1 and solidity < 0.75:
        gesture = "PEACE_SIGN"
    elif cy < (h * 0.22):
        gesture = "HAND_HIGH"
    elif cy > (h * 0.78):
        gesture = "HAND_LOW"
    else:
        gesture = "TRACKING"

    return gesture, {
        "area": int(area),
        "defects": num_defects,
        "solidity": round(solidity, 2),
        "cx": cx,
        "cy": cy,
        "contour": hand,
        "points": valley_points,
    }


def _annotate_frame(frame: Any, gesture: str, info: dict[str, Any], fps: float, paused: bool) -> Any:
    import cv2

    out = frame.copy()
    h, w = out.shape[:2]
    contour = info.get("contour")
    if contour is not None:
        cv2.drawContours(out, [contour], -1, (65, 36, 230), 2)
        cv2.circle(out, (int(info["cx"]), int(info["cy"])), 7, (255, 240, 0), -1)
        for pt in info.get("points") or []:
            cv2.circle(out, pt, 5, (0, 200, 255), -1)

    cv2.rectangle(out, (0, 0), (w, 46), (18, 12, 24), -1)
    status = f"PAUSED | {gesture}" if paused else f"GESTURE: {gesture}"
    cv2.putText(out, f"S.P.R.I.T.E. OPENCV | {status}", (12, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 240, 255), 1, cv2.LINE_AA)
    cv2.putText(out, f"FPS: {fps:.1f} | CPU-ONLY (0 MB VRAM) | Q/Esc to close", (12, 38), cv2.FONT_HERSHEY_SIMPLEX, 0.42, (180, 220, 255), 1, cv2.LINE_AA)
    cv2.putText(out, "Palm=Wake  Swipe=Track  Peace=Play/Pause  High/Low=Vol  Fist=Pause", (10, h - 12), cv2.FONT_HERSHEY_SIMPLEX, 0.38, (220, 220, 235), 1, cv2.LINE_AA)
    return out


class OpenCVGestureEngine:
    """Thread-safe CPU OpenCV webcam preview & spatial gesture controller."""

    def __init__(self, on_gesture: Callable[[str], None] | None = None) -> None:
        self.on_gesture = on_gesture
        self._running = False
        self._show_window = True
        self._camera_index = 0
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._ready_event = threading.Event()
        self._window_active = False
        self._latest_jpeg: bytes | None = None
        self._last_gesture = "NONE"
        self._last_gesture_at = 0.0
        self._paused_until = 0.0
        self._fps = 0.0
        self._last_error = ""

    def get_latest_jpeg(self) -> bytes | None:
        with self._lock:
            return self._latest_jpeg

    def is_running(self) -> bool:
        return self._running and self._thread is not None and self._thread.is_alive()

    def status(self) -> dict[str, Any]:
        now = time.monotonic()
        age = round(now - self._last_gesture_at, 1) if self._last_gesture_at > 0 else None
        try:
            import cv2

            ver = cv2.__version__
            ok_cv = True
        except ImportError:
            ver = ""
            ok_cv = False
        return {
            "ok": True,
            "opencv_available": ok_cv,
            "cv2_version": ver,
            "running": self.is_running(),
            "show_window": self._show_window,
            "window_active": self._window_active,
            "camera_index": self._camera_index,
            "last_gesture": self._last_gesture,
            "last_gesture_age_s": age,
            "fps": round(self._fps, 1),
            "paused": now < self._paused_until,
            "gpu_vram_mb": 0,
            "last_error": self._last_error,
        }

    def start(self, *, camera_index: int = 0, show_window: bool = True) -> dict[str, Any]:
        if self.is_running():
            return {**self.status(), "already_running": True, "message": "OpenCV camera and gesture window is already open."}
        try:
            import cv2  # noqa: F401
        except ImportError:
            return {"ok": False, "error": "opencv_not_installed"}
        self._camera_index = int(camera_index)
        self._show_window = bool(show_window)
        self._last_error = ""
        self._window_active = False
        self._ready_event.clear()
        self._running = True
        self._thread = threading.Thread(target=self._loop, name="sprite-opencv-gestures", daemon=True)
        self._thread.start()
        self._ready_event.wait(timeout=2.5)
        if not self.is_running():
            return {"ok": False, "error": self._last_error or "camera_failed_to_start"}
        if self._show_window and not self._window_active:
            msg = f"OpenCV camera running in headless mode (GUI unavailable: {self._last_error or 'window init failed'})."
        else:
            msg = "OpenCV live camera and hands-free gesture window opened (Palm=Wake, Swipe=Track, Peace=Play/Pause, High/Low=Volume, Fist=Pause, Q/Esc=Close)."
        return {
            **self.status(),
            "started": True,
            "message": msg,
        }

    def stop(self) -> dict[str, Any]:
        was_running = self.is_running()
        self._running = False
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
        with self._lock:
            self._latest_jpeg = None
        return {"ok": True, "stopped": was_running, "running": False, "message": "OpenCV camera stopped and webcam released."}

    def _trigger(self, gesture: str) -> None:
        now = time.monotonic()
        if now - self._last_gesture_at < _GESTURE_COOLDOWN_S:
            return
        if gesture == "FIST_CLENCH":
            self._paused_until = now + 2.5
            self._last_gesture = gesture
            self._last_gesture_at = now
            if self.on_gesture:
                self.on_gesture(gesture)
            return
        if now < self._paused_until:
            return
        self._last_gesture = gesture
        self._last_gesture_at = now
        if self.on_gesture:
            try:
                self.on_gesture(gesture)
            except Exception as exc:
                _LOG.debug("gesture callback skipped: %s", exc)
        key_map = {
            "SWIPE_RIGHT": "nexttrack",
            "SWIPE_LEFT": "prevtrack",
            "PEACE_SIGN": "playpause",
            "HAND_HIGH": "volumeup",
            "HAND_LOW": "volumedown",
        }
        if gesture in key_map:
            _dispatch_media_key(key_map[gesture])

    def _loop(self) -> None:
        import cv2

        cap = None
        window_created = False
        try:
            backend = cv2.CAP_DSHOW if _IS_WIN else cv2.CAP_ANY
            cap = cv2.VideoCapture(self._camera_index, backend)
            if not cap.isOpened():
                cap = cv2.VideoCapture(self._camera_index)
            if not cap.isOpened():
                self._last_error = "camera_unavailable_or_permission_denied"
                self._running = False
                return
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
            cap.set(cv2.CAP_PROP_FPS, 30)

            history_x: collections.deque[tuple[int, float]] = collections.deque(maxlen=8)
            prev_t = time.monotonic()

            if self._show_window:
                try:
                    cv2.namedWindow(_WINDOW_TITLE, cv2.WINDOW_NORMAL)
                    try:
                        cv2.setWindowProperty(_WINDOW_TITLE, cv2.WND_PROP_TOPMOST, 1)
                    except Exception as exc:
                        _LOG.debug("topmost unsupported: %s", exc)
                    window_created = True
                    self._window_active = True
                except Exception as exc:
                    self._last_error = f"gui_window_unavailable: {exc}"
                    _LOG.warning("OpenCV GUI window unavailable, falling back to headless capture: %s", exc)
                    self._show_window = False
            self._ready_event.set()

            while self._running:
                ok, frame = cap.read()
                if not ok or frame is None:
                    time.sleep(0.04)
                    continue
                frame = cv2.flip(frame, 1)
                now = time.monotonic()
                dt = max(1e-3, now - prev_t)
                prev_t = now
                self._fps = 0.85 * self._fps + 0.15 * (1.0 / dt)

                small = cv2.resize(frame, (320, 240))
                gesture, info = classify_hand_gesture(small, history_x)
                if gesture in _SAFE_GESTURES:
                    self._trigger(gesture)

                scale_x = frame.shape[1] / 320.0
                scale_y = frame.shape[0] / 240.0
                scaled_info = {
                    **info,
                    "cx": int(info["cx"] * scale_x),
                    "cy": int(info["cy"] * scale_y),
                    "points": [(int(px * scale_x), int(py * scale_y)) for px, py in (info.get("points") or [])],
                    "contour": (info["contour"] * [scale_x, scale_y]).astype("int32") if info.get("contour") is not None else None,
                }
                ok_enc, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 82])
                if ok_enc:
                    with self._lock:
                        self._latest_jpeg = buf.tobytes()

                if self._show_window:
                    annotated = _annotate_frame(frame, gesture, scaled_info, self._fps, now < self._paused_until)
                    cv2.imshow(_WINDOW_TITLE, annotated)
                    key = cv2.waitKey(1) & 0xFF
                    if key in (ord("q"), ord("Q"), 27):
                        self._running = False
                        break
                    try:
                        if cv2.getWindowProperty(_WINDOW_TITLE, cv2.WND_PROP_VISIBLE) < 1:
                            self._running = False
                            break
                    except Exception:
                        self._running = False
                        break
                else:
                    time.sleep(0.03)
        except Exception as exc:
            self._last_error = f"{type(exc).__name__}: {exc}"
            _LOG.warning("OpenCV gesture loop error: %s", self._last_error)
        finally:
            self._ready_event.set()
            self._window_active = False
            self._running = False
            if cap is not None:
                try:
                    cap.release()
                except Exception as exc:
                    _LOG.debug("camera release skipped: %s", exc)
            if window_created:
                try:
                    cv2.destroyWindow(_WINDOW_TITLE)
                except Exception as exc:
                    _LOG.debug("window destroy skipped: %s", exc)
