"""Good morning + today's top headlines, printed and spoken. Run: python morning.py"""
import datetime
import os
import subprocess
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

FEED = "https://news.google.com/rss?hl=en-IN&gl=IN&ceid=IN:en"


def headlines(xml_bytes, count=5):
    items = ET.fromstring(xml_bytes).findall("./channel/item")
    return [item.findtext("title", "").strip() for item in items[:count]]


def greeting(hour):
    return "Good morning" if hour < 12 else "Good afternoon" if hour < 17 else "Good evening"


def speak(text):
    if os.name == "nt":
        script = ("Add-Type -AssemblyName System.Speech;"
                  "$v = New-Object System.Speech.Synthesis.SpeechSynthesizer; $v.Rate = -2; $v.Speak($env:SAY)")
        subprocess.run(["powershell", "-NoProfile", "-Command", script],
                       env={**os.environ, "SAY": text})


def first_time_today():
    mark = Path(__file__).with_name("data") / "news_spoken.txt"
    today = datetime.date.today().isoformat()
    if mark.exists() and mark.read_text() == today:
        return False
    mark.parent.mkdir(exist_ok=True)
    mark.write_text(today)
    return True


def main():
    hello = greeting(datetime.datetime.now().hour) + ", Sekhar."
    try:
        with urllib.request.urlopen(FEED, timeout=20) as reply:
            news = headlines(reply.read())
    except Exception as error:
        news = []
        print("News not available:", error)
    print(hello)
    for number, title in enumerate(news, 1):
        print(f"{number}. {title}")
    if not first_time_today():
        return
    speak(hello + " Here is today's news. " + ". ".join(news) if news else hello)


if __name__ == "__main__":
    main()
