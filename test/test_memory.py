"""Checks what Jarvis remembers: the voice commands, the LLM context, usual trips and the greeting.

Runs the real brain's intent handling with the other services stubbed out:
  python test/test_memory.py
"""
import datetime
import os
import sys
import tempfile
import time

STATE = tempfile.mkdtemp()
os.environ.update(JARVIS_STATE=STATE, JARVIS_RUN=STATE, JARVIS_CONF=os.path.join(STATE, "none.conf"))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "overlay", "opt", "car-jarvis"))

from carjarvis import brain, llm, memory, system  # noqa: E402

fails = 0
HERE = {"lat": 39.9526, "lon": -75.1652}
nav_started = []


def check(name, ok, detail=""):
    global fails
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""))
    fails += 0 if ok else 1


def fake_nav(path, data=None):
    if path == "/state":
        return {"gps": {"fix": HERE}, "trip": None}
    if path.startswith("/search"):
        return {"results": [{"name": "Independence Hall", "lat": 39.9489, "lon": -75.15}]}
    return {}


def fake_start(place):
    nav_started.append(place)
    return {"live": True, "distance": "3 miles", "duration": "10 minutes"}


brain.nav_call = fake_nav
brain.nav_start = fake_start
brain.online = lambda: False
system.clock_synced = lambda: True


def say(text):
    return brain.handle(text, do_speak=False)


def main():
    r = say("hey jarvis my name is kojo")
    check("learns the name", memory.name() == "Kojo" and "Kojo" in r["reply"], r["reply"])
    check("says the name back", say("what's my name")["reply"] == "You're Kojo.")

    r = say("remember that my oil change is due in March")
    check("remembers a fact", r["intent"] == "remember" and memory.facts()[0]["text"] == "my oil change is due in March", r["intent"])
    r = say("remember that it might rain on Friday")
    check("'remember' wins over the weather", r["intent"] == "remember", r["intent"])
    say("remember to pick up my dry cleaning")
    r = say("what do you remember about me")
    check("lists what it remembers in the second person", "Your oil change is due in March" in r["reply"] and "Kojo" in r["reply"], r["reply"])

    system_text, msgs = memory.context()
    check("the LLM is told the name and facts", "Kojo" in system_text and "oil change" in system_text, system_text[:120])

    r = say("forget about the oil change")
    check("forgets by topic", r["reply"] == "Forgotten." and not any("oil" in f["text"] for f in memory.facts()), r["reply"])
    check("'forget it' still means never mind", say("forget it")["intent"] == "cancel")

    r = say("remember this place as the gym")
    check("saves a place from the GPS", memory.place("gym") and "gym" in r["reply"], r["reply"])
    nav_started.clear()
    r = say("take me to the gym")
    check("navigates to a saved place", nav_started and nav_started[0]["lat"] == HERE["lat"], r["reply"])

    # Conversation carries on: logged questions go back to the LLM.
    memory.log_talk("who won the world series in 2024", "The Los Angeles Dodgers.")
    seen = {}

    def fake_local(question, on_sentence=None):
        seen["system"], seen["messages"] = llm.conversation(question)
        return "They beat the Yankees.", False
    llm.ask_local = fake_local
    llm.cloud_ready = lambda: False
    r = say("who did they beat")
    msgs = seen.get("messages", [])
    check("follow-up question gets the earlier exchange", len(msgs) == 3 and "world series" in msgs[0]["content"], str(msgs)[:150])
    check("where were we", "world series" in say("where were we")["reply"].lower())

    # Usual trips: twice to work around 8 on weekdays.
    monday8 = datetime.datetime(2026, 11, 2, 8, 5).timestamp()
    tuesday8 = datetime.datetime(2026, 11, 3, 7, 50).timestamp()
    memory.record_trip("Work", 40.0, -75.3, monday8)
    memory.record_trip("Work", 40.0, -75.3, tuesday8)
    memory.record_trip("Mall", 40.1, -75.2, datetime.datetime(2026, 11, 7, 14, 0).timestamp())
    wed = datetime.datetime(2026, 11, 4, 8, 20).timestamp()
    check("learns a weekday habit", (memory.usual_trip(wed) or {}).get("name") == "Work")
    check("no habit on a weekend morning", memory.usual_trip(datetime.datetime(2026, 11, 8, 8, 0).timestamp()) is None)
    check("no habit in the evening", memory.usual_trip(datetime.datetime(2026, 11, 4, 19, 0).timestamp()) is None)
    check("no suggestion when already there", memory.usual_trip(wed, {"lat": 40.0005, "lon": -75.3005}) is None)

    # The greeting, at a weekday 8 am.
    real_now = datetime.datetime

    class Fixed(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return real_now.fromtimestamp(wed)
    brain.datetime.datetime = Fixed
    real_usual = memory.usual_trip
    memory.usual_trip = lambda when=None, here=None: real_usual(wed, here)
    text = brain.greeting_text()
    brain.datetime.datetime = real_now
    memory.usual_trip = real_usual
    check("greets by name and time of day", text.startswith("Good morning, Kojo."), text)
    check("reminds of a to-do", "Don't forget to pick up your dry cleaning." in text, text)
    check("offers the usual trip", "usually head to Work" in text, text)
    nav_started.clear()
    r = say("yes")
    check("'yes' starts the suggested trip", nav_started and nav_started[0]["name"] == "Work", r["reply"])
    check("'yes' without a suggestion goes to the LLM", say("yes")["intent"] == "question")

    r = say("forget everything")
    check("forgetting everything asks first", memory.name() == "Kojo" and "confirm" in r["reply"])
    say("confirm forget everything")
    check("then forgets everything", not memory.name() and not memory.facts() and not memory.places())

    with open(os.path.join(STATE, "dash.json"), "w") as f:
        f.write('{"memory": "off"}')
    memory.log_talk("a", "b")
    check("memory off keeps no conversation", memory.recent_talk() == [] and memory.context() == ("", []))

    print(f"\n{fails} failed")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
