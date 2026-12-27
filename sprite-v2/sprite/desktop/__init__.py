"""Skydive-style desktop control layer (Windows UIA + pyautogui fallback)."""
from .actions import Action, ActionResult
from .safety import is_blocked, needs_confirmation

__all__ = ["Action", "ActionResult", "is_blocked", "needs_confirmation"]
