"""Example v2 plugin: weather (wttr.in, free, no API key) + dice/coin. Drop-in proof for the plugin system."""
import json, re, urllib.request, urllib.parse, random

def _weather(brain, m, text):
    city = (m.group(1) or "weather").strip() or "weather"
    city = re.sub(r"^(in|ka|ki)\s+", "", city).strip() or "my city"
    try:
        url = f"https://wttr.in/{urllib.parse.quote(city)}?format=j1"
        req = urllib.request.Request(url, headers={"User-Agent": "SPRITE-AI/2.0"})
        with urllib.request.urlopen(req, timeout=8) as r:
            d = json.loads(r.read().decode())
        now = d["current_condition"][0]
        desc = now["weatherDesc"][0]["value"]
        return (f"Weather in {city}, boss: {desc}, {now['temp_C']}°C (feels {now['FeelsLikeC']}°C), "
                f"humidity {now['humidity']}%, wind {now['windspeedKmph']} km/h.")
    except Exception:
        return f"Sorry boss, I couldn't fetch live weather for {city} right now (needs internet). Try again in a bit."

def _dice(brain, m, text):
    n = int(m.group(1)) if m.group(1) else 6
    return f"You rolled a {random.randint(1, max(2, n))} on a d{n}, boss! 🎲"

def _coin(brain, m, text):
    return f"It's {random.choice(['Heads', 'Tails'])}, boss! 🪙"

COMMANDS = [
    (re.compile(r"(?:weather|mausam)(?:\s+(?:in|ka|ki|for))?\s*(.*)?$"), _weather),
    (re.compile(r"(?:roll|throw).*?dice(?:\s+d?(\d+))?"), _dice),
    (re.compile(r"(?:flip|toss).*?coin"), _coin),
]
