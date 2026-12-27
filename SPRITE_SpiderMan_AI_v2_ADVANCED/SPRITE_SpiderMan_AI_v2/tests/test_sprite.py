"""SPRITE v2 unit tests — stdlib unittest only (no pytest needed):  py -m unittest discover -s tests -v"""
import os, sys, tempfile, unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from sprite_pkg.calculator import calculate, extract_math, convert
from sprite_pkg.config import Config
from sprite_pkg.memory import Memory
from sprite_pkg.nlu import parse_reminder, strip_wake, fuzzy_app, normalize_synonyms
from sprite_pkg.brain import Brain

class TestCalculator(unittest.TestCase):
    def test_arithmetic(self):
        self.assertEqual(calculate("calculate 45 * 3 + 10"), "45 * 3 + 10 = 145, boss.")
        self.assertIn("= 18", calculate("what is 100 / 2 - 32"))
    def test_rejects_code(self):
        self.assertIsNone(extract_math("open youtube"))
        self.assertIsNone(extract_math("__import__('os').system('x') + 1"))
    def test_convert(self):
        self.assertIn("miles", convert("10 km in miles"))
        self.assertIn("212", convert("100 celsius in fahrenheit").lower().replace("°f", "") if convert("100 celsius in fahrenheit") else "")

class TestNLU(unittest.TestCase):
    def test_wake_strip(self):
        self.assertEqual(strip_wake("Hey Sprite, open YouTube", ["sprite", "hey sprite"]), "open youtube")
    def test_hinglish(self):
        self.assertEqual(normalize_synonyms("youtube kholo"), "youtube open")
        self.assertIn("open", normalize_synonyms("notepad kholo"))
    def test_fuzzy_app(self):
        apps = {"youtube": "u", "notepad": "n"}
        self.assertEqual(fuzzy_app("youtub", apps), "youtube")
        self.assertEqual(fuzzy_app("notpad", apps), "notepad")
    def test_reminder_relative(self):
        task, due = parse_reminder("remind me to call mom in 10 minutes", datetime(2026, 1, 1, 10, 0))
        self.assertEqual(task, "call mom"); self.assertEqual(due, datetime(2026, 1, 1, 10, 10))
    def test_reminder_at_time(self):
        _, due = parse_reminder("remind me to study at 7:30 pm", datetime(2026, 1, 1, 10, 0))
        self.assertEqual((due.hour, due.minute), (19, 30))

class TestConfigMemory(unittest.TestCase):
    def test_config_clamps(self):
        c = Config(voice_rate=9999); c.validate(); self.assertLessEqual(c.voice_rate, 300)
    def test_memory_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            m = Memory(Path(d) / "t.db")
            m.add_note("buy milk"); m.set_pref("user_name", "Aarav")
            self.assertEqual(m.recent_notes(), ["buy milk"])
            self.assertEqual(m.get_pref("user_name"), "Aarav")
            rid = m.add_reminder("stretch", datetime.now().timestamp() - 1)
            self.assertEqual(len(m.due_reminders()), 1); m.complete_reminder(rid)
            self.assertEqual(m.due_reminders(), []); m.close()

class TestBrain(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = Config(); self.cfg.tts_enabled = False; self.cfg.llm_provider = "offline"
        self.mem = Memory(Path(self.tmp.name) / "t.db")
        self.brain = Brain(self.cfg, self.mem)
        self._patch = patch("sprite_pkg.brain.webbrowser.open", return_value=True); self._patch.start()
    def tearDown(self):
        self._patch.stop(); self.mem.close(); self.tmp.cleanup()
    def test_time_and_joke(self):
        self.assertIn("time is", self.brain.handle("hey sprite what is the time"))
        self.assertTrue(self.brain.handle("tell me a joke"))
    def test_hinglish_open(self):
        self.assertIn("Opening", self.brain.handle("sprite youtube kholo"))
    def test_remember_name(self):
        self.assertIn("Aarav", self.brain.handle("my name is Aarav"))
        self.assertIn("Aarav", self.brain.handle("hello"))
    def test_destructive_needs_confirm(self):
        r = self.brain.handle("hey sprite shutdown")
        self.assertIn("Say 'yes'", r)
        self.assertIn("Cancelled", self.brain.handle("no"))
    def test_notes_and_reminders(self):
        self.brain.handle("note: buy milk"); self.assertIn("buy milk", self.brain.handle("read my notes"))
        self.brain.handle("remind me to stretch in 25 minutes")
        self.assertIn("stretch", self.brain.handle("reminders list"))

if __name__ == "__main__":
    unittest.main()
