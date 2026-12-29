"""Good morning + today's top headlines, printed and spoken. Run: python morning.py"""
import datetime
import os
import subprocess
import urllib.request
import xml.etree.ElementTree as ET

FEED = "https://news.google.com/rss?hl=en-IN&gl=IN&ceid=IN:en"


def headlines(xml_bytes, count=5):
    items = ET.fromstring(xml_bytes).findall("./channel/item")
    return [item.findtext("title", "").strip() for item in items[:count]]


def greeting(hour):
    return "Good morning" if hour < 12 else "Good afternoon" if hour < 17 else "Good evening"


def speak(text):
    if os.name == "nt":
        script = ("Add-Type -AssemblyName System.Speech;"
                  "(New-Object System.Speech.Synthesis.SpeechSynthesizer).Speak($env:SAY)")
        subprocess.run(["powershell", "-NoProfile", "-Command", script],
                       env={**os.environ, "SAY": text})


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
    speak(hello + " Here is today's news. " + ". ".join(news) if news else hello)


if __name__ == "__main__":
    main()
