"""Reminder scheduler: background thread polling SQLite memory; fires callback(text) when due."""
import threading, time
from .logger import get_logger
log = get_logger("scheduler")

class Scheduler(threading.Thread):
    def __init__(self, memory, on_reminder, interval=5):
        super().__init__(daemon=True, name="sprite-scheduler")
        self.memory, self.on_reminder, self.interval = memory, on_reminder, interval
        self._stop = threading.Event()

    def stop(self): self._stop.set()

    def run(self):
        while not self._stop.is_set():
            try:
                for r in self.memory.due_reminders():
                    self.memory.complete_reminder(r["id"])
                    log.info("Reminder fired: %s", r["text"])
                    self.on_reminder(r["text"])
            except Exception as e:
                log.warning("scheduler tick failed: %s", e)
            self._stop.wait(self.interval)
