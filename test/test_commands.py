"""Every phrase in Jarvis's command list (brain.COMMANDS, shown on the dashboard) reaches a command,
not the AI; and the newer commands do what they say. The other services are stubbed out:
  python test/test_commands.py
"""
import json
import os
import sys
import tempfile

STATE = tempfile.mkdtemp()
os.environ.update(JARVIS_STATE=STATE, JARVIS_RUN=STATE, JARVIS_CONF=os.path.join(STATE, "none.conf"))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "overlay", "opt", "car-jarvis"))

from carjarvis import brain, llm, player, system, youtube  # noqa: E402

fails = 0
restarted, bt_calls = [], []


def check(name, ok, detail=""):
    global fails
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""))
    fails += 0 if ok else 1


def stub():
    llm.answer = lambda q, on_sentence=None: ("(the AI)", False)
    brain.restart_unit = lambda unit, delay=0.0: restarted.append(unit)
    brain.nav_call = lambda path, data=None: {"gps": {"fix": None}, "trip": None, "results": []}
    brain.nav_start = lambda place: {"live": True, "distance": "1 mile", "duration": "3 minutes"}
    brain.try_json = lambda url, data=None, timeout=10: {"output": "USB: Razer Kraken V3 X", "volume": 50, "status": "searching", "data": {}}
    brain.online = lambda: False
    youtube.ready = lambda: True
    youtube.search = lambda q, limit=8: []
    youtube.channel_videos = lambda n, limit=10: (None, [])
    youtube.podcast = lambda q: []
    youtube.feed = lambda n, limit=25: []
    youtube.find_playlist = lambda n: None
    youtube.request_signin = lambda action: None
    youtube.account = lambda: {"desktop": True, "signed_in": False, "state": "browser_open"}
    player.command = lambda *a, **k: None
    player.set_ = lambda *a, **k: None
    player.get = lambda prop: None
    player.seek = lambda s: None
    player.current_path = lambda: None
    player.is_playing = lambda: False
    system.services = lambda: [{"name": "jarvis-nav", "active": "active", "enabled": "enabled"},
                               {"name": "jarvis-obd", "active": "failed", "enabled": "enabled"}]

    def bt(*args, timeout=10):
        bt_calls.append(args)
        return "Connected: yes" if args[:1] == ("bluetoothctl",) and "info" in args else ""
    system.run = bt
    brain.speak = lambda *a, **k: None


def say(text):
    return brain.handle(text, do_speak=False)


def prefs():
    return json.load(open(os.path.join(STATE, "dash.json")))


def main():
    stub()
    # Every example on the dashboard's list must be a command (each part of "a, b, c" examples too).
    for group, examples in brain.COMMANDS:
        for example in examples:
            for part in example.split(","):
                phrase = part.strip().lower()
                if not phrase or phrase.startswith("my ") and group == "YouTube":
                    phrase = "play " + phrase if phrase else phrase
                if not phrase:
                    continue
                r = say(phrase)
                check(f"{group}: '{phrase}'", r["intent"] not in ("question", "empty"), r["intent"])

    r = say("switch to the midnight theme")
    check("changes the theme", r["intent"] == "set_theme" and prefs()["theme"] == "midnight", r["reply"])
    say("dark mode")
    check("'dark mode' means Graphite", prefs()["theme"] == "graphite")
    check("'set volume to 50' is still the volume", say("set volume to 50")["intent"] == "set_volume")
    say("show the map on home"); check("home background", prefs()["home"] == "map")
    say("use 24 hour clock"); check("24-hour clock", prefs()["clock"] == "24")
    say("turn off internet for maps"); check("offline maps", prefs()["online"] == "off")
    say("turn off the greeting"); check("greeting off", prefs()["greeting"] == "off")
    say("stop remembering conversations"); check("memory off", prefs()["memory"] == "off")

    restarted.clear()
    r = say("restart the music player")
    check("restarts one service", restarted == ["jarvis-player"] and "music player" in r["reply"], r["reply"])
    restarted.clear()
    say("restart navigation")
    check("restart navigation", restarted == ["jarvis-nav"])
    restarted.clear()
    say("restart yourself")
    check("restart everything ends with the assistant", restarted and restarted[-1] == "jarvis-brain" and "jarvis-nav" in restarted)
    check("'restart the song' is the song", say("restart the song")["intent"] == "restart_track")
    check("'restart the weather' isn't a service", say("restart the weather")["intent"] != "restart_service")
    r = say("what's not working")
    check("lists stopped services", "car data" in r["reply"] and "navigation" not in r["reply"], r["reply"])
    r = say("is navigation running")
    check("says a service is running", r["reply"] == "The navigation is running.", r["reply"])

    with open(os.path.join(STATE, "bt_device"), "w") as f:
        f.write("00:11:22:33:44:55\n")
    r = say("connect to the car stereo")
    check("Bluetooth: knows it's connected", "already connected" in r["reply"], r["reply"])
    r = say("where is the sound going")
    check("where the sound goes", "Razer" in r["reply"], r["reply"])
    r = say("what version are you")
    check("tells the version", r["intent"] == "tell_version", r["reply"])
    r = say("help with youtube")
    check("help by topic", r["reply"].startswith("For youtube, you can say"), r["reply"][:60])
    r = say("help")
    check("general help names the topics", "music" in r["reply"] and "navigation" in r["reply"], r["reply"])
    r = say("sign in to youtube")
    check("YouTube sign-in opens Settings", r["intent"] == "yt_sign_in" and brain.Ctx.screen["name"] == "system", r["reply"])
    check("'show the video' with nothing playing says so", say("show the video")["reply"] == "No YouTube video is playing.")

    print(f"\n{fails} failed")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
