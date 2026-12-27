from __future__ import annotations
from pywinauto import Desktop


def list_windows() -> list[dict]:
    out = []
    try:
        wins = Desktop(backend="uia").windows()
    except Exception:
        return out
    for win in wins:
        try:
            rect = win.rectangle()
            out.append({
                "title": win.window_text(),
                "class_name": win.class_name(),
                "rect": (rect.left, rect.top, rect.right, rect.bottom),
            })
        except Exception:
            continue
    return out


def find_window(title: str):
    try:
        return Desktop(backend="uia").window(title=title).wrapper_object()
    except Exception:
        return None


def find_control(window_title: str, *, name: str | None = None,
                 control_type: str | None = None, auto_id: str | None = None):
    win = find_window(window_title)
    if win is None:
        return None
    specs: dict = {}
    if name:
        specs["title"] = name
    if control_type:
        specs["control_type"] = control_type
    if auto_id:
        specs["auto_id"] = auto_id
    if not specs:
        return None
    try:
        return win.child_window(**specs).wrapper_object()
    except Exception:
        return None


def click_control(window_title: str, name: str,
                  control_type: str = "Button") -> bool:
    ctrl = find_control(window_title, name=name, control_type=control_type)
    if ctrl is None:
        return False
    try:
        ctrl.click_input()
        return True
    except Exception:
        return False
