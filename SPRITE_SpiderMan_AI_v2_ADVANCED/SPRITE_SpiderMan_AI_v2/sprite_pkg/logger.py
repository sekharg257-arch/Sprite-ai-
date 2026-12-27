"""Rotating file logger + console. Logs go to sprite.log (git-ignored), never contain secrets."""
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent

def get_logger(name="sprite"):
    log = logging.getLogger(name)
    if log.handlers: return log
    log.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S")
    fh = RotatingFileHandler(BASE / "sprite.log", maxBytes=500_000, backupCount=3, encoding="utf-8")
    fh.setFormatter(fmt); log.addHandler(fh)
    ch = logging.StreamHandler(); ch.setFormatter(fmt); log.addHandler(ch)
    return log
