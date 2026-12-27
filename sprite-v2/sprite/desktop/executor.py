from __future__ import annotations
import subprocess
import time
from .actions import Action, ActionResult
from .safety import is_blocked

try:
    from . import windows_uia
    _uia_error = ""
except Exception as exc:
    windows_uia = None
    _uia_error = str(exc)

try:
    from . import input_sim
    _sim_error = ""
except Exception as exc:
    input_sim = None
    _sim_error = str(exc)


def _missing() -> str:
    parts = []
    if windows_uia is None:
        parts.append(f"UIA unavailable: {_uia_error}")
    if input_sim is None:
        parts.append(f"input sim unavailable: {_sim_error}")
    return "; ".join(parts)


def execute(action: Action) -> ActionResult:
    blocked, reason = is_blocked(action)
    if blocked:
        return ActionResult(action, False, reason)

    try:
        if action.kind == "open_app":
            target = str(action.params.get("target", "")).strip()
            if not target:
                return ActionResult(action, False, "missing target")
            subprocess.Popen(["cmd", "/c", "start", "", target], shell=False)
            time.sleep(1.2)
            return ActionResult(action, True, f"launched {target}")

        if action.kind == "click":
            win = action.params.get("window", "")
            name = action.params.get("name", "")
            ctype = action.params.get("control_type", "Button")
            if win and name and windows_uia is not None:
                try:
                    if windows_uia.click_control(win, name, ctype):
                        return ActionResult(action, True, f"UIA click {win}/{name}")
                except Exception:
                    pass
            x, y = action.params.get("x"), action.params.get("y")
            if x is not None and y is not None and input_sim is not None:
                try:
                    if input_sim.click_xy(int(x), int(y)):
                        return ActionResult(action, True, f"coordinate click ({x},{y})")
                except Exception:
                    pass
            return ActionResult(action, False,
                                f"click failed: {_missing() or 'no match'}")

        if action.kind == "type":
            if input_sim is None:
                return ActionResult(action, False, _missing())
            ok = input_sim.type_text(str(action.params.get("text", "")))
            return ActionResult(action, ok, "typed" if ok else "type failed")

        if action.kind == "hotkey":
            if input_sim is None:
                return ActionResult(action, False, _missing())
            keys = action.params.get("keys", [])
            ok = input_sim.hotkey(*keys) if keys else False
            return ActionResult(action, ok, f"hotkey {keys}")

        if action.kind == "scroll":
            if input_sim is None:
                return ActionResult(action, False, _missing())
            ok = input_sim.scroll(int(action.params.get("amount", -3)))
            return ActionResult(action, ok, "scrolled")

        if action.kind == "screenshot":
            if input_sim is None:
                return ActionResult(action, False, _missing())
            path = input_sim.screenshot(action.params.get("path"))
            return ActionResult(action, True, f"screenshot {path}")

        if action.kind == "find_window":
            if windows_uia is None:
                return ActionResult(action, False, _missing())
            wins = windows_uia.list_windows()
            return ActionResult(action, bool(wins), extra={"windows": wins})

        return ActionResult(action, False, f"unknown kind: {action.kind}")
    except Exception as exc:
        return ActionResult(action, False, f"exception: {exc}")
