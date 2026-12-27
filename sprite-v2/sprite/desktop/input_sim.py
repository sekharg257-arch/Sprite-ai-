from __future__ import annotations
import pyautogui

pyautogui.FAILSAFE = True
pyautogui.PAUSE = 0.15


def click_xy(x: int, y: int) -> bool:
    try:
        pyautogui.click(x, y)
        return True
    except Exception:
        return False


def type_text(text: str, interval: float = 0.02) -> bool:
    try:
        pyautogui.write(text, interval=interval)
        return True
    except Exception:
        return False


def hotkey(*keys: str) -> bool:
    try:
        pyautogui.hotkey(*keys)
        return True
    except Exception:
        return False


def scroll(amount: int) -> bool:
    try:
        pyautogui.scroll(amount)
        return True
    except Exception:
        return False


def screenshot(path: str | None = None) -> str:
    img = pyautogui.screenshot()
    if path:
        img.save(path)
    return path or "(in-memory screenshot)"
