"""Sprite voice: say Sprite, then a command."""
import difflib
import os
import re
import string
import subprocess
from pathlib import Path

SPRITE_DIR = r"C:\SpriteAssistant"
SPRITE = SPRITE_DIR + r"\.venv\Scripts\sprite.exe"

# Only these apps can be opened. Add your own here.
APPS = {
    "notepad": ["notepad.exe"],
    "calculator": ["calc.exe"],
    "paint": ["mspaint.exe"],
    "explorer": ["explorer.exe"],
    "browser": ["explorer.exe", "https://www.google.com"],
}

MEMORY = Path(SPRITE_DIR) / "13_vendor_reference" / "my-notes" / "memory.md"

# Only these keys and mouse moves can be used by voice.
KEYS = {
    "press enter": ["enter"], "press tab": ["tab"], "press escape": ["esc"],
    "copy": ["ctrl", "c"], "paste": ["ctrl", "v"], "undo": ["ctrl", "z"],
    "select all": ["ctrl", "a"], "save": ["ctrl", "s"],
}
MOVES = {"mouse left": (-200, 0), "mouse right": (200, 0),
         "mouse up": (0, -200), "mouse down": (0, 200)}


def control(text):
    """Mouse and keyboard. Returns True if it was a control command."""
    first, _, rest = text.partition(" ")
    known = text in KEYS or text in MOVES or text in (
        "click", "double click", "right click", "scroll up", "scroll down")
    if not known and not (first == "type" and rest):
        return False
    import pyautogui  # moving the mouse into a screen corner stops it

    try:
        if first == "type":
            pyautogui.write(rest, interval=0.02)
        elif text in KEYS:
            pyautogui.hotkey(*KEYS[text])
        elif text in MOVES:
            pyautogui.moveRel(*MOVES[text], duration=0.2)
        elif text.startswith("scroll"):
            pyautogui.scroll(500 if text == "scroll up" else -500)
        elif text == "click":
            pyautogui.click()
        elif text == "double click":
            pyautogui.doubleClick()
        else:
            pyautogui.rightClick()
        print("Done:", text)
    except pyautogui.FailSafeException:
        print("Stopped: the mouse is in a screen corner.")
    return True


def handle(said):
    """Act on one spoken sentence. Returns False to quit."""
    text = said.lower().strip().strip(string.punctuation + " ")
    called = re.match(r"(hey |ok |okay )?(sprite|spright|sprit)\b[ ,.!?]*", text)
    if not called and not text.startswith("open "):
        print("(ignored - start with 'Sprite')")
        return True
    text = said = text[called.end():] if called else text
    if not text:
        return True
    if text in ("stop listening", "goodbye", "exit"):
        return False
    if control(text):
        return True
    if text.startswith("remember "):
        MEMORY.parent.mkdir(parents=True, exist_ok=True)
        with MEMORY.open("a", encoding="utf-8") as f:
            f.write("- " + text[9:] + "\n")
        print("Saved to memory.")
        return True
    first, _, rest = text.partition(" ")
    if "open " in text and len(text.split()) <= 5:
        name = text.split("open ")[-1].replace(" ", "")
        if name not in APPS:
            close = difflib.get_close_matches(name, APPS, n=1, cutoff=0.5)
            if not close or input(f"Did you mean {close[0]}? (y/n) ").lower() != "y":
                print("I did not open anything.")
                return True
            name = close[0]
        subprocess.Popen(APPS[name])
        print("Opened", name)
        return True
    print("Asking Sprite...")
    prompt = "Never claim you performed an action. " + said
    if MEMORY.exists():
        notes = MEMORY.read_text(encoding="utf-8")[-2000:]
        prompt = f"Things I asked you to remember:\n{notes}\nMy question: {prompt}"
    result = subprocess.run(
        [SPRITE, "ask", prompt], cwd=SPRITE_DIR, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=300,
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
    )
    print("Sprite:", result.stdout.strip() or result.stderr.strip()[-500:])
    return True


def main():
    from RealtimeSTT import AudioToTextRecorder

    recorder = AudioToTextRecorder(
        model="small.en", language="en", device="cpu", compute_type="int8",
        initial_prompt="Sprite.",
        
    )
    try:
        running = True
        while running:
            print('\nSay "Sprite" and your command.')
            said = recorder.text()
            print("You said:", said)
            running = handle(said)
    finally:
        recorder.shutdown()


if __name__ == "__main__":
    main()




