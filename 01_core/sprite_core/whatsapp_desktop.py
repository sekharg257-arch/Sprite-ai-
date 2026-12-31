from __future__ import annotations

import logging
import os
import re
import time
from typing import Any

_GENERIC_WA_HEADERS = frozenset(
    {
        "whatsapp",
        "chats",
        "status",
        "calls",
        "communities",
        "archived",
        "search",
        "search or start new chat",
        "type a message",
        "online",
        "typing...",
    }
)
_IGNORED_HEADER_PREFIXES = ("click here for", "tap here for", "last seen", "select a chat")


def _chat_matches_contact(win_title_or_uia: str, contact: str) -> bool:
    """Case-insensitive token/digit check verifying active chat header matches contact."""
    header = win_title_or_uia.strip()
    target = contact.strip()
    if not header or not target:
        return True
    c_digits = "".join(ch for ch in target if ch.isdigit())
    h_digits = "".join(ch for ch in header if ch.isdigit())
    if len(c_digits) >= 7 and h_digits:
        return c_digits[-7:] in h_digits or h_digits[-7:] in c_digits
    h_tokens = set(re.findall(r"\w+", header.lower()))
    c_tokens = set(re.findall(r"\w+", target.lower()))
    if not c_tokens:
        return True
    h_norm = " ".join(re.findall(r"\w+", header.lower()))
    c_norm = " ".join(re.findall(r"\w+", target.lower()))
    return c_norm in h_norm or c_tokens.issubset(h_tokens)


def _read_whatsapp_chat_header() -> str:
    """Best-effort UIA read of the open WhatsApp chat header; returns '' if unavailable."""
    try:
        from pywinauto import Desktop

        uia_win = Desktop(backend="uia").window(title_re=".*WhatsApp.*")
        if hasattr(uia_win, "exists") and not uia_win.exists(timeout=0.3):
            return ""
        for ctrl in uia_win.descendants(control_type="Text"):
            if not (ctrl.is_visible() if hasattr(ctrl, "is_visible") else True):
                continue
            text = (ctrl.window_text() or getattr(ctrl.element_info, "name", "") or "").strip()
            low = text.lower()
            if not low or low in _GENERIC_WA_HEADERS or low.startswith(_IGNORED_HEADER_PREFIXES):
                continue
            return text
    except Exception as exc:
        logging.getLogger(__name__).debug("whatsapp header read skipped: %s", exc)
    return ""


def _ui_auto_available() -> bool:
    try:
        import pyautogui  # noqa: F401
        import pyperclip  # noqa: F401
    except ImportError:
        return False
    return True


def _focus_whatsapp_window(timeout_s: float = 6.0):
    """Bring WhatsApp Desktop window to the foreground, returning window or None."""
    try:
        import pygetwindow as gw
    except ImportError:
        return None
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        wins = [w for w in gw.getWindowsWithTitle("WhatsApp") if w.title and "powershell" not in w.title.lower()]
        if wins:
            win = wins[0]
            try:
                if win.isMinimized:
                    win.restore()
                win.activate()
            except Exception as exc:
                logging.getLogger(__name__).debug("whatsapp activate skipped: %s", exc)
            time.sleep(0.35)
            return win
        time.sleep(0.25)
    return None


def _focus_whatsapp_compose_box(win: Any) -> str:
    """Focus WhatsApp Desktop message composer via UIA Edit control or window bottom bar."""
    import pyautogui

    try:
        from pywinauto import Desktop

        uia_win = Desktop(backend="uia").window(title_re=".*WhatsApp.*")
        uia_win.set_focus()
        edits = [c for c in uia_win.descendants(control_type="Edit") if c.is_enabled() and c.is_visible()]
        for ctrl in reversed(edits):
            label = (ctrl.window_text() or "").lower()
            name = (ctrl.element_info.name or "").lower()
            if "message" in label or "message" in name or "type" in name:
                ctrl.click_input()
                return "uia_message_edit"
        if edits:
            edits[-1].click_input()
            return "uia_last_edit"
    except Exception as exc:
        logging.getLogger(__name__).debug("whatsapp UIA focus fallback: %s", exc)
    if win is not None and win.width > 300 and win.height > 200:
        pyautogui.click(int(win.left + win.width * 0.62), int(win.top + win.height - 52))
        return "window_bottom_click"
    return "unfocused"


def search_whatsapp_contact(
    contact: str,
    *,
    select_index: int = 1,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Open & focus WhatsApp Desktop and search/open the Nth matching contact (no message sent)."""
    who = contact.strip()
    idx = max(1, min(10, int(select_index)))
    if not who:
        return {"ok": False, "error": "missing_contact"}
    if dry_run:
        return {"ok": True, "dry_run": True, "contact": who, "select_index": idx, "action": "search_only"}
    if not _ui_auto_available():
        return {"ok": False, "error": "pyautogui_or_pyperclip_missing"}
    import pyautogui
    import pyperclip

    pyautogui.FAILSAFE = True
    pyautogui.PAUSE = 0.08
    previous_clip = ""
    try:
        previous_clip = str(pyperclip.paste())
    except Exception:
        previous_clip = ""
    try:
        if os.name == "nt":
            os.startfile("whatsapp:")  # noqa: S606, S607
        win = _focus_whatsapp_window(timeout_s=6.0)
        if win is None:
            return {"ok": False, "error": "whatsapp_window_not_focused"}
        pyautogui.hotkey("ctrl", "f")
        time.sleep(0.35)
        pyautogui.hotkey("ctrl", "a")
        pyperclip.copy(who)
        pyautogui.hotkey("ctrl", "v")
        time.sleep(1.1)
        for _ in range(idx):
            pyautogui.press("down")
            time.sleep(0.12)
        pyautogui.press("enter")
        return {"ok": True, "searched": who, "select_index": idx, "opened_chat": True, "window_title": win.title}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    finally:
        try:
            pyperclip.copy(previous_clip)
        except Exception as exc:
            logging.getLogger(__name__).debug("clipboard restore skipped: %s", exc)


def select_whatsapp_result(
    index: int,
    contact: str = "",
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Select the Nth WhatsApp search result (1-indexed), re-searching contact if supplied."""
    idx = max(1, min(10, int(index)))
    if contact.strip():
        return search_whatsapp_contact(contact, select_index=idx, dry_run=dry_run)
    if dry_run:
        return {"ok": True, "dry_run": True, "select_index": idx, "action": "select_result"}
    if not _ui_auto_available():
        return {"ok": False, "error": "pyautogui_or_pyperclip_missing"}
    import pyautogui

    win = _focus_whatsapp_window(timeout_s=4.0)
    if win is None:
        return {"ok": False, "error": "whatsapp_window_not_focused"}
    pyautogui.hotkey("ctrl", "f")
    time.sleep(0.25)
    for _ in range(idx):
        pyautogui.press("down")
        time.sleep(0.12)
    pyautogui.press("enter")
    return {"ok": True, "select_index": idx, "opened_chat": True, "window_title": win.title}


def _perform_whatsapp_send(
    who: str, body: str, idx: int, *, press_enter: bool, verify_contact_title: bool
) -> dict[str, Any]:
    """Focus WhatsApp, select Nth contact, verify header, paste, and optionally send."""
    import pyautogui
    import pyperclip

    if os.name == "nt":
        os.startfile("whatsapp:")  # noqa: S606, S607
    win = _focus_whatsapp_window(timeout_s=6.0)
    if win is None:
        return {"ok": False, "error": "whatsapp_window_not_focused"}
    pyautogui.hotkey("ctrl", "f")
    time.sleep(0.35)
    pyautogui.hotkey("ctrl", "a")
    pyperclip.copy(who)
    pyautogui.hotkey("ctrl", "v")
    time.sleep(1.1)
    for _ in range(idx):
        pyautogui.press("down")
        time.sleep(0.12)
    pyautogui.press("enter")
    time.sleep(0.8)
    win = _focus_whatsapp_window(timeout_s=3.0) or win
    if verify_contact_title:
        header = _read_whatsapp_chat_header()
        if header and not _chat_matches_contact(header, who):
            return {"ok": False, "error": "target_chat_mismatch", "expected": who, "actual": header}
    focus_method = _focus_whatsapp_compose_box(win)
    time.sleep(0.2)
    pyperclip.copy(body)
    pyautogui.hotkey("ctrl", "v")
    time.sleep(0.3)
    if press_enter:
        pyautogui.press("enter")
        time.sleep(0.2)
    return {
        "ok": True, "sent": press_enter, "contact": who, "select_index": idx,
        "chars": len(body), "focus_method": focus_method, "window_title": win.title,
    }


def send_whatsapp_desktop(
    contact: str, message: str, *, press_enter: bool = True,
    select_index: int = 1, verify_contact_title: bool = True, dry_run: bool = False,
) -> dict[str, Any]:
    """Open WhatsApp Desktop, search contact inbox (Nth match), paste, and optionally send.

    Must ONLY be invoked through MCPBus RiskTier.MUTATION (HITL ApprovalToken verified).
    """
    who, body = contact.strip(), message.strip()
    idx = max(1, min(10, int(select_index)))
    if not who or not body:
        return {"ok": False, "error": "missing_contact_or_message"}
    if dry_run:
        return {"ok": True, "dry_run": True, "contact": who, "message": body, "select_index": idx, "press_enter": press_enter}
    if not _ui_auto_available():
        return {"ok": False, "error": "pyautogui_or_pyperclip_missing"}
    import pyautogui
    import pyperclip

    pyautogui.FAILSAFE = True
    pyautogui.PAUSE = 0.08
    try:
        previous_clip = str(pyperclip.paste())
    except Exception:
        previous_clip = ""
    try:
        return _perform_whatsapp_send(
            who, body, idx, press_enter=press_enter, verify_contact_title=verify_contact_title
        )
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    finally:
        try:
            pyperclip.copy(previous_clip)
        except Exception as exc:
            logging.getLogger(__name__).debug("clipboard restore skipped: %s", exc)
