from sprite.desktop.actions import Action
from sprite.desktop.safety import is_blocked, needs_confirmation


def test_blocked_kind():
    blocked, _ = is_blocked(Action("shutdown", {}))
    assert blocked


def test_blocked_pattern():
    blocked, _ = is_blocked(Action("type", {"text": "format C: /q"}))
    assert blocked


def test_blocked_delete():
    blocked, _ = is_blocked(Action("type", {"text": "del /f important.txt"}))
    assert blocked


def test_click_needs_confirmation():
    assert needs_confirmation(Action("click", {"window": "Notepad", "name": "Save"}))


def test_screenshot_does_not_need_confirmation():
    assert not needs_confirmation(Action("screenshot", {}))
