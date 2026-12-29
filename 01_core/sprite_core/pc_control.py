"""Mouse and keyboard for the owner. Off until "control on"."""
import asyncio
import re

KEYS = {"press enter": ("enter",), "press tab": ("tab",), "press escape": ("esc",),
        "copy": ("ctrl", "c"), "paste": ("ctrl", "v"), "undo": ("ctrl", "z"),
        "select all": ("ctrl", "a"), "save": ("ctrl", "s")}
MOVES = {"mouse left": (-200, 0), "mouse right": (200, 0),
         "mouse up": (0, -200), "mouse down": (0, 200)}
CLICKS = {"click": "click", "double click": "doubleClick", "right click": "rightClick"}
SCROLL = {"scroll up": 600, "scroll down": -600}
DELAY = 5  # seconds to switch to the window you want


async def handle(brain, low):
    text = low.strip().rstrip(".!?")
    if text in ("control on", "control off"):
        brain._pc_control = text == "control on"
        return _reply("Mouse and keyboard control is " + ("ON." if brain._pc_control else "OFF."))
    typed = re.match(r"^type (.+)$", text)
    if not (typed or text in KEYS or text in MOVES or text in CLICKS or text in SCROLL):
        return None
    if not getattr(brain, "_pc_control", False):
        return _reply('Control is off. Say "control on" first.')
    try:
        import pyautogui  # mouse in a screen corner stops it
    except ImportError:
        return _reply("Install it first: pip install pyautogui")
    await asyncio.sleep(DELAY)
    try:
        if typed:
            pyautogui.write(typed.group(1), interval=0.02)
        elif text in KEYS:
            pyautogui.hotkey(*KEYS[text])
        elif text in MOVES:
            pyautogui.moveRel(*MOVES[text], duration=0.2)
        elif text in CLICKS:
            getattr(pyautogui, CLICKS[text])()
        else:
            pyautogui.scroll(SCROLL[text])
    except pyautogui.FailSafeException:
        return _reply("Stopped: the mouse is in a screen corner.")
    return _reply("Done: " + text)


def _reply(message):
    return {"reply": message, "tool": "pc_control"}

