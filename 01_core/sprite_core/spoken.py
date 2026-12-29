"""Tidy spoken commands before Sprite matches them."""
import re

FILLER = re.compile(r"^(?:(?:hey|ok|okay) )?(?:sprite\b[ ,.:!]*)?(?:(?:can|could) you )?(?:please )?")
NUMBERS = {"one": "1", "first": "1", "two": "2", "second": "2", "three": "3", "third": "3",
           "four": "4", "fourth": "4", "five": "5", "fifth": "5", "six": "6", "sixth": "6",
           "seven": "7", "seventh": "7", "eight": "8", "eighth": "8"}


def clean(low):
    text = low.strip().rstrip(".!?")
    text = FILLER.sub("", text)
    text = re.sub(r" please$", "", text)
    text = re.sub(r"\bnote pad\b", "notepad", text)
    picked = re.match(r"^open (?:the |number )?(\w+)(?: one| file)?$", text)
    if picked and picked.group(1) in NUMBERS:
        return "open " + NUMBERS[picked.group(1)]
    return text or low
