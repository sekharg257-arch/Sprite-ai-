from unittest.mock import patch

from sprite.desktop.actions import Action
from sprite.desktop import executor


def test_blocked_never_executes():
    result = executor.execute(Action("shutdown", {}))
    assert not result.ok
    assert "blocked" in result.detail


def test_click_prefers_uia():
    action = Action("click", {"window": "Notepad", "name": "Save",
                              "control_type": "Button"})
    with patch.object(executor, "windows_uia") as uia:
        uia.click_control.return_value = True
        result = executor.execute(action)
    assert result.ok
    uia.click_control.assert_called_once()


def test_click_falls_back_to_coords():
    action = Action("click", {"window": "X", "name": "Y", "x": 10, "y": 20})
    with patch.object(executor, "windows_uia") as uia, \
         patch.object(executor, "input_sim") as sim:
        uia.click_control.return_value = False
        sim.click_xy.return_value = True
        result = executor.execute(action)
    assert result.ok
    sim.click_xy.assert_called_once_with(10, 20)


def test_unknown_kind():
    result = executor.execute(Action("teleport", {}))
    assert not result.ok
