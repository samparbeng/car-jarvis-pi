"""jarvis-brain: turns what was said into an action and a spoken reply.

Everything here works offline: music through Jellyfin, volume, time and date,
timers, Pi and service status, network info, shutdown. Weather and open
questions use the internet or the local LLM when available. Jarvis remembers
the driver's name, facts, saved places and usual trips (memory.py), and greets
the driver once per boot.

API on 127.0.0.1:BRAIN_PORT:
POST /command {"text": "...", "speak": true}  -> {"intent", "reply"}
POST /wake     the wake word was heard: pause music, play the chime
POST /cancel   nothing was said after the wake word: resume music
GET  /state
"""
import datetime
import json
import os
import random
import re
import subprocess
import threading
import time
import urllib.error
import urllib.parse
from collections import deque

from . import llm, memory, player, system, youtube
from .common import (RUN_DIR, STATE_DIR, Api, get_logger, http_json, local_url, online, read_json, setting, speak, try_json,
                     version, write_json_atomic)
from .jellyfin import Jellyfin

log = get_logger("brain")
api = Api()
jf = Jellyfin()
INTENTS = []
history = deque(maxlen=20)
lock = threading.Lock()


class Ctx:
    paused_for_wake = False   # music was paused because the wake word was heard
    queue_titles = {}         # stream URL -> "Song by Artist"
    timers = []               # [(end_time, label, threading.Timer)]
    shutdown_timer = None
    car_reason = ""
    clear_pending = 0         # when "clear the codes" was asked; needs a spoken confirmation
    forget_pending = 0        # when "forget everything" was asked; needs a spoken confirmation
    suggestion = None         # (time, place) offered in the greeting; "yes" goes there
    do_speak = True           # the command being handled will be answered aloud
    screen = None             # {"name", "time"}: a screen the dashboard should show ("open YouTube")
    yt_items = {}             # stream URL -> YouTube entry, for what's queued


def intent(*patterns):
    def deco(fn):
        INTENTS.append(([re.compile(p) for p in patterns], fn))
        return fn
    return deco


# ---------------------------------------------------------------- memory
# First, so "remember that it might rain" isn't taken as a weather question.
def gps_here():
    st = nav_call("/state")
    return st and st["gps"]["fix"]


@intent(r"^(?:remember|save|mark) (?:this (?:place|spot|location)|here|where (?:we are|i am)) as (?:my |the )?(.+)$",
        r"^(?:set|save) (?:this (?:place|spot|location)|here) as (?:my |the )?(.+)$")
def remember_place(m, text):
    here = gps_here()
    if not here:
        return "I can't tell where we are: the GPS doesn't have a fix."
    label = memory.save_place(m.group(1), here["lat"], here["lon"])
    return f"Saved this place as {label}. Say take me to {label} any time."


@intent(r"^(?:my name is|call me|i'm called|i am called) ([a-z' -]{2,40})$")
def my_name(m, text):
    return f"Nice to meet you, {memory.set_name(m.group(1))}. I'll remember that."


@intent(r"^(?:what(?:'s| is) my name|who am i|do you know (?:my name|who i am))$")
def whats_my_name(m, text):
    n = memory.name()
    return f"You're {n}." if n else "You haven't told me yet. Say: my name is, then your name."


@intent(r"^(?:remember|don't forget|do not forget|make a note) (?:that )?(.{3,})$")
def remember(m, text):
    memory.remember(m.group(1))
    return "Got it, I'll remember that."


@intent(r"^what do you (?:remember|know)(?: about me)?$", r"^what have i (?:told you|asked you to remember)")
def what_you_remember(m, text):
    n, fs, ps = memory.name(), memory.facts(5), memory.places()
    if not (n or fs or ps):
        return "Nothing yet. Tell me things to remember, like: remember that my oil change is due in March."
    out = [f"Your name is {n}."] if n else []
    for f in fs:
        said = memory.second_person(f["text"])
        out.append("You need " + said + "." if said.lower().startswith("to ") else said[:1].upper() + said[1:] + ".")
    if ps:
        out.append("Saved places: " + ", ".join(p["name"] for p in ps) + ".")
    return " ".join(out)


@intent(r"^forget (?:everything|all of it|all that)(?: you know| about me)?$")
def forget_everything(m, text):
    Ctx.forget_pending = time.time()
    return "That erases everything I remember about you, including your name and places. To go ahead, say: confirm forget everything."


@intent(r"^confirm forget(?:ting)? everything$")
def confirm_forget(m, text):
    if time.time() - Ctx.forget_pending > 60:
        return "There's nothing to confirm. Say forget everything first."
    Ctx.forget_pending = 0
    memory.forget_everything()
    return "Done. I've forgotten everything."


@intent(r"^forget (?:that|what i (?:just )?said)$")
def forget_last(m, text):
    f = memory.forget_last()
    return f"Forgotten: {memory.second_person(f['text'])}." if f else "There's nothing to forget."


@intent(r"^forget (?:about )?(.+)$")
def forget_about(m, text):
    what = m.group(1)
    if what == "it":
        return None   # "forget it" means never mind
    p = memory.place(what)
    if p:
        memory.forget("place", p["id"])
        return f"I've forgotten the place {p['name']}."
    gone = memory.forget_matching(what)
    if not gone:
        return f"I don't remember anything about {what}."
    return "Forgotten." if len(gone) == 1 else f"Forgotten {len(gone)} things."


@intent(r"^(?:where were we|what were we (?:talking about|saying)|where did we leave off|pick up where we left off)")
def where_were_we(m, text):
    last = memory.last_talk_before(time.time())
    if not last:
        return "We haven't talked about anything yet."
    when = "Earlier today" if time.time() - last["time"] < 86400 else "Last time"
    return f"{when} you asked: {last['said']}. I said: {last['reply']}"


@intent(r"^where do (?:i|we) usually (?:go|drive)", r"^what are my usual (?:trips|places)")
def usual_places(m, text):
    trips = [t for t in memory.trip_summary(4) if t["name"]]
    if not trips:
        return "I haven't learned your usual trips yet. I learn them as you navigate."
    return "You most often go to " + ", ".join(f"{t['name']} ({t['n']} times)" for t in trips) + "."


@intent(r"^(?:yes|yeah|yep|sure|ok|okay|please do|do it|let's go|go ahead|sounds good|take me there|go there)(?: please)?$")
def accept_suggestion(m, text):
    if not Ctx.suggestion or time.time() - Ctx.suggestion[0] > 300:
        return None
    place = Ctx.suggestion[1]
    Ctx.suggestion = None
    out = nav_start(place)
    if "error" in out:
        return out["error"][:1].upper() + out["error"][1:] + "."
    return f"Heading to {place['name']}. {out['distance']}, about {out['duration']}."


# ---------------------------------------------------------------- screens
SCREENS = {"youtube": "youtube", "music": "music", "navigation": "nav", "the map": "nav", "map": "nav", "maps": "nav",
           "settings": "system", "search": "search", "drive": "drive", "the car": "drive", "home": "home", "jarvis": "jarvis"}


@intent(r"^(?:open|show|show me|go to|switch to|bring up|launch|start)(?: the)? (youtube|music|navigation|the map|maps?|settings|search|drive|the car|home|jarvis)(?: screen| page| app)?$")
def open_screen(m, text):
    name = SCREENS[m.group(1)]
    Ctx.screen = {"name": name, "time": time.time()}
    if name == "youtube":
        return "Here's YouTube. Say play, then what you'd like to hear." if not current_video() else "Here's YouTube."
    return "Here you go."


# ---------------------------------------------------------------- settings, services, Bluetooth, help
PREFS_FILE = os.path.join(STATE_DIR, "dash.json")
THEMES = {"midnight cockpit":"cockpit", "cockpit":"cockpit","obsidian": "obsidian","glass": "glass", "mazda": "glass", "graphite": "graphite", "midnight": "midnight", "canyon": "canyon", "daylight": "daylight",
          "dark": "graphite", "black": "graphite", "blue": "midnight", "night": "midnight", "warm": "canyon",
          "orange": "canyon", "light": "daylight", "bright": "daylight", "day": "daylight"}


def set_pref(key, value):
    """The dashboard's settings (Settings screen); open dashboards pick a change up within seconds."""
    prefs = read_json(PREFS_FILE, {}) or {}
    prefs[key] = value
    write_json_atomic(PREFS_FILE, prefs)


THEME_NAMES = {"glass": "CX-5 Glass", "cockpit": "Midnight Cockpit", "obsidian": "Obsidian Glass"}


# Up to two words, so "midnight cockpit" reaches its theme instead of plain Midnight.
@intent(r"^(?:switch|change|set|go)(?: the)?(?: theme| look| colou?rs?)? to(?: the)? (\w+(?: \w+)?)(?: theme| mode| look)$",
        r"^(?:switch|change|set|go)(?: the)?(?: theme| look| colou?rs?)? to(?: the)? (\w+(?: \w+)?)$",
        r"^(?:use|try)(?: the)? (\w+(?: \w+)?) (?:theme|mode|look)$", r"^(\w+(?: \w+)?) (?:theme|mode)$")
def set_theme(m, text):
    theme = THEMES.get(m.group(1))
    if not theme:
        return None
    set_pref("theme", theme)
    return f"Switched to {THEME_NAMES.get(theme, theme.title())}."


@intent(r"^(?:show|put|use) (?:the )?(map|live map|artwork|art|picture) on (?:the )?home(?: screen)?$")
def set_home(m, text):
    set_pref("home", "map" if "map" in m.group(1) else "art")
    return "Done."


@intent(r"^(?:use|switch to|set) (?:a |the )?(12|24|twelve|twenty four)[ -]hour (?:clock|time)$")
def set_clock(m, text):
    set_pref("clock", "24" if m.group(1) in ("24", "twenty four") else "12")
    return "Done."


@intent(r"^turn (on|off) (?:the )?internet (?:for |on )?(?:the )?maps?$", r"^(?:use|only use) (offline) maps$")
def set_online_maps(m, text):
    on = m.group(1) == "on"
    set_pref("online", "on" if on else "off")
    return "Maps can use the internet again." if on else "Maps and search will stay on the Pi."


@intent(r"^turn (on|off) (?:the |your |my )?(?:morning )?greeting$")
def set_greeting(m, text):
    set_pref("greeting", m.group(1))
    return "I'll greet you when the car starts." if m.group(1) == "on" else "No more greetings."


@intent(r"^(stop|start) remembering(?: our)?(?: conversations?| trips| things)?$")
def set_memory(m, text):
    on = m.group(1) == "start"
    set_pref("memory", "on" if on else "off")
    return ("I'll remember our conversations and trips again." if on else
            "I'll stop keeping our conversations and trips. Things you ask me to remember are still kept.")


@intent(r"^what version(?: are you| is this| of jarvis| is jarvis| do you have)?$", r"^(?:which|what) version are you(?: on| running)?$")
def tell_version(m, text):
    v = version()
    if not v["version"]:
        return "I don't know my version."
    return f"I'm Car Jarvis version {v['version']}."


# Services by the names people use for them.
SERVICE_WORDS = [
    (r"music player|player|music|songs?", "jarvis-player"), (r"navigation|maps?|gps|directions", "jarvis-nav"),
    (r"speech recognition|recognition|understanding", "jarvis-stt"), (r"voice|speech|talking|speaking", "jarvis-tts"),
    (r"wake word|listening|listener|microphone|mic", "jarvis-listen"), (r"car data|obd|car connection|car", "jarvis-obd"),
    (r"bluetooth", "jarvis-bluetooth"), (r"sound|audio|output|speakers?|headphones", "jarvis-output"),
    (r"dashboard|status page|web|screen", "jarvis-web"), (r"wi-?fi|network|internet|hotspot", "jarvis-network"),
    (r"jellyfin|music library|library", "jellyfin"), (r"local ai|ai|ollama|language model", "ollama"),
]


def service_for(words):
    for pattern, unit in SERVICE_WORDS:
        if re.fullmatch(rf"(?:the )?(?:{pattern})(?: service)?", words):
            return unit
    return None


def restart_unit(unit, delay=0.0):
    def go():
        time.sleep(delay)
        subprocess.run(["sudo", "-n", "systemctl", "restart", unit], capture_output=True, timeout=90)
    threading.Thread(target=go, daemon=True).start()


@intent(r"^(?:restart|replay|start over)(?: the| this)? (?:song|track|video)$", r"^start (?:the |this )?(?:song|track|video) (?:again|over)$")
def restart_track(m, text):
    try:
        player.seek(0)
        player.set_("pause", False)
    except player.PlayerError:
        return "Nothing is playing."
    return ""


@intent(r"^(?:restart|reboot|reset|fix) (?:yourself|jarvis|the assistant|everything|all(?: the)? services)$")
def restart_all(m, text):
    for i, unit in enumerate(u for u in system.SERVICES if u.startswith("jarvis-") and u != "jarvis-brain"):
        restart_unit(unit, 2 + i * 0.5)
    restart_unit("jarvis-brain", 12)
    return "Restarting all my services. Give me about twenty seconds."


@intent(r"^(?:restart|reset|fix) (?:the )?(.+?)$")
def restart_service(m, text):
    unit = service_for(m.group(1))
    if not unit:
        return None
    restart_unit(unit, 3 if unit in ("jarvis-tts", "jarvis-output", "jarvis-listen") else 0)
    return f"Restarting the {system.FRIENDLY.get(unit, unit)}."


@intent(r"^(?:is|are) (?:the )?(.+?) (?:running|working|up|on)$")
def service_running(m, text):
    unit = service_for(m.group(1))
    if not unit:
        return None
    state = next((s["active"] for s in system.services() if s["name"] == unit), "unknown")
    name = system.FRIENDLY.get(unit, unit)
    return f"The {name} is running." if state == "active" else f"The {name} isn't running ({state}). Say restart the {name}."


@intent(r"^(?:what(?:'s| is) (?:not working|broken|down|wrong with you)|which services are (?:down|not running|broken)|are all (?:your )?services (?:running|working))$")
def services_down(m, text):
    down = [system.FRIENDLY.get(s["name"], s["name"]) for s in system.services()
            if s["active"] != "active" and s["enabled"] == "enabled"]
    return "Everything is running." if not down else "Not running: " + ", ".join(down) + "."


def bt_saved():
    try:
        mac = open(os.path.join(STATE_DIR, "bt_device")).read().strip().upper()
    except OSError:
        mac = setting("BT_DEVICE").strip().upper()
    return mac if re.fullmatch(r"(?:[0-9A-F]{2}:){5}[0-9A-F]{2}", mac) else ""


def bt_is_connected(mac):
    return bool(mac) and "Connected: yes" in system.run("bluetoothctl", "info", mac, timeout=5)


@intent(r"^(?:connect|reconnect|pair)(?: to)?(?: the| my)? (?:car|car stereo|car radio|stereo|radio|bluetooth)(?: stereo| speaker)?$")
def bt_connect(m, text):
    mac = bt_saved()
    if not mac:
        return "No car stereo is set up yet. Pair it once from the status page, under Bluetooth."
    if bt_is_connected(mac):
        return "It's already connected."
    system.run("bluetoothctl", "power", "on", timeout=5)
    system.run("bluetoothctl", "--timeout", "15", "connect", mac, timeout=25)
    try_json(local_url("OUTPUT_PORT", "/reselect"), {})
    return "Connected to the car stereo." if bt_is_connected(mac) else "I couldn't connect. Is the stereo on and in Bluetooth mode?"


@intent(r"^disconnect(?: from)?(?: the| my)? (?:car|car stereo|car radio|stereo|radio|bluetooth)$")
def bt_disconnect(m, text):
    mac = bt_saved()
    if mac:
        system.run("bluetoothctl", "disconnect", mac, timeout=10)
        try_json(local_url("OUTPUT_PORT", "/reselect"), {})
    return "Disconnected."


@intent(r"^(?:is|are)(?: the| my)? (?:bluetooth|car stereo|stereo|car radio|radio) connected$",
        r"^where(?:'s| is) (?:the )?(?:sound|audio|music) (?:coming from|going|playing)$", r"^what(?:'s| is) (?:the )?sound (?:playing )?(?:on|through)$")
def sound_where(m, text):
    st = try_json(local_url("OUTPUT_PORT", "/state"), timeout=3) or {}
    out = st.get("output") or "nowhere"
    return f"Sound is going to {out.replace('USB: ', 'the USB device ')}."


@intent(r"^sign (?:me )?in(?:to| to) youtube$", r"^log (?:me )?in(?:to| to) youtube$")
def yt_sign_in(m, text):
    try:
        youtube.request_signin("signin")
    except OSError:
        return "I couldn't reach the Pi's desktop to open the sign-in."
    Ctx.screen = {"name": "system", "time": time.time()}
    if not youtube.account()["desktop"]:
        return "The Pi's desktop isn't running, so there's nowhere to show the sign-in."
    return "Google's sign-in is open on the Pi's screen. Sign in there, then close the browser."


@intent(r"^sign (?:me )?out of youtube$", r"^log (?:me )?out of youtube$")
def yt_sign_out(m, text):
    youtube.request_signin("signout")
    return "Signed out of YouTube."


@intent(r"^(?:show|watch|play)(?: me)? the video$", r"^(?:show|watch) (?:it|this)(?: on the screen)?$", r"^show (?:the |this )?video$")
def yt_watch(m, text):
    if not current_video():
        return "No YouTube video is playing."
    Ctx.screen = {"name": "youtube", "time": time.time(), "watch": True}
    return "On the dashboard, when the car is parked."


# What Jarvis can do, for "help" and the dashboard's list.
COMMANDS = [
    ("Music", ["Play Bob Marley", "Play the album Legend", "Shuffle my music", "Pause, resume, next, previous",
               "What's playing", "Restart the song", "Volume up, set volume to 50, mute", "Refresh the music library"]),
    ("YouTube", ["Play lofi hip hop on YouTube", "Play the latest from MKBHD", "Play the Huberman Lab podcast",
                 "Play a mix of Bob Marley", "Play my subscriptions, my watch later, my liked videos",
                 "Play YouTube playlist road trip", "Resume my podcast", "Show the video", "Sign in to YouTube"]),
    ("Navigation", ["Navigate to Independence Hall", "Take me home", "How far is it", "Stop navigation",
                    "Remember this place as the gym", "Where do I usually go"]),
    ("The car", ["How's the car", "What's my coolant temperature", "How much gas is left", "What's my speed",
                 "Check engine codes", "Clear the codes", "How was this trip", "Battery voltage",
                 "The car has 45000 miles", "I just got an oil change", "When is my next oil change", "What's the mileage",
                 "Where did I park", "Find the nearest gas station", "Find coffee nearby", "Find a charging station"]),
    ("Remembering", ["My name is Kojo", "Remember that my oil change is due in March", "Remember to buy milk",
                     "What do you remember", "Forget about the oil change", "Where were we"]),
    ("Screens and settings", ["Open YouTube, open music, show me the map, open settings",
                              "Switch to the midnight theme", "Switch to the cockpit theme", "Use the glass theme", "Show the map on home", "Use 24-hour clock",
                              "Turn off internet for maps", "Turn off the greeting", "Stop remembering conversations"]),
    ("Time and weather", ["What time is it", "What's the date", "Set a timer for 5 minutes", "How much time is left",
                          "What's the weather"]),
    ("Car Jarvis itself", ["System status", "What's not working", "Is navigation running", "Restart the music player",
                           "Restart yourself", "Connect to the car stereo", "Disconnect Bluetooth", "Where is the sound going",
                           "What version are you", "Network status", "Shut down in 10 minutes", "Reboot"]),
]
HELP_TOPICS = {"music": "Music", "songs": "Music", "youtube": "YouTube", "videos": "YouTube", "navigation": "Navigation",
               "maps": "Navigation", "directions": "Navigation", "the car": "The car", "car": "The car",
               "memory": "Remembering", "remembering": "Remembering", "screens": "Screens and settings",
               "settings": "Screens and settings", "time": "Time and weather", "timers": "Time and weather",
               "weather": "Time and weather", "system": "Car Jarvis itself", "services": "Car Jarvis itself", "yourself": "Car Jarvis itself"}


@intent(r"^(?:help|what can (?:you do|i say)|what can i ask)(?: (?:me )?(?:with|about|for))? (.+)$")
def help_topic(m, text):
    group = HELP_TOPICS.get(re.sub(r"^(?:the |my )", "", m.group(1)).strip()) or HELP_TOPICS.get(m.group(1))
    if not group:
        return None
    examples = dict(COMMANDS)[group]
    return f"For {group.lower()}, you can say: " + "; ".join(examples[:6]) + "."


@api.get("/commands")
def commands_api(req):
    return {"groups": [{"name": n, "say": say} for n, say in COMMANDS]}


# ---------------------------------------------------------------- car smarts: service, parking, nearby places
# Jarvis can't read the odometer, so it adds up the trips the OBD adapter logs. "The car has 45,000
# miles" sets where that count starts; "I just got an oil change" records when it was done.
MAINTENANCE = {"oil": ("oil change", 5000, 6), "tires": ("tire rotation", 7500, 0), "air filter": ("air filter", 15000, 0)}
SERVICE_NAMES = {"oil": "oil", "oil change": "oil", "the oil": "oil", "tires": "tires", "tires rotated": "tires", "tire rotation": "tires",
                 "the tires rotated": "tires", "tires rotation": "tires", "air filter": "air filter", "the air filter": "air filter"}
KM_PER_MI = 1.609344


def driven_km():
    """Distance driven while Car Jarvis was connected, or None without the car data service."""
    out = try_json(local_url("OBD_PORT", "/total"), timeout=3)
    return out["km"] if out and "km" in out else None


def service_data():
    try:
        return json.loads(memory.get("service") or "{}")
    except ValueError:
        return {}


def odometer_km(data=None):
    data = data or service_data()
    km = driven_km()
    return None if km is None else km + data.get("offset_km", 0)


def miles(km):
    return f"{round(km / KM_PER_MI):,} miles" if imperial() else f"{round(km):,} kilometers"


def joined_digits(text):
    return re.sub(r"(\d) (?=\d{3}\b)", r"\1", text)   # "45 000" (speech, after normalizing "45,000") -> 45000


@intent(r"^(?:the car has|my car has|my odometer (?:is|says|reads|is at)|the odometer (?:is|says|reads|is at)|(?:my |the )?mileage is) "
        r"([\d ]+|[a-z -]+?)(?: miles| kilometers| km)?(?: on it)?$")
def set_odometer(m, text):
    n = int(joined_digits(m.group(1)).replace(" ", "")) if re.fullmatch(r"[\d ]+", m.group(1)) else words_to_number(m.group(1))
    if not n:
        return None
    km_now = driven_km()
    if km_now is None:
        return "I need the car data connection to keep count. Plug in the OBD adapter first."
    data = service_data()
    data["offset_km"] = n * (KM_PER_MI if imperial() else 1) - km_now
    memory.put("service", json.dumps(data))
    return f"Got it, {miles(n * (KM_PER_MI if imperial() else 1))}. I'll keep count from here."


@intent(r"^i (?:just )?(?:changed|got|had|did) (?:the |an |my )?(oil change|oil|tires rotated|tire rotation|air filter)(?: changed| done| replaced)?(?: today)?$",
        r"^(?:just )?(?:got|had) (?:an |the |my )?(oil change|tire rotation|tires rotated)(?: today)?$")
def service_done(m, text):
    key = SERVICE_NAMES.get(m.group(1), "oil")
    name, every_mi, _ = MAINTENANCE[key]
    data = service_data()
    data.setdefault("done", {})[key] = {"km": odometer_km(data), "time": time.time()}
    memory.put("service", json.dumps(data))
    return f"Noted your {name}. I'll remind you in {every_mi:,} miles" + (", or six months." if key == "oil" else ".")


def service_status():
    """[(name, miles_left or None, days_left or None)] for each service that has been recorded."""
    data, now_km, out = service_data(), None, []
    now_km = odometer_km(data)
    for key, done in data.get("done", {}).items():
        name, every_mi, every_months = MAINTENANCE[key]
        mi_left = None
        if done.get("km") is not None and now_km is not None:
            mi_left = every_mi - (now_km - done["km"]) / KM_PER_MI
        days_left = every_months * 30.4 - (time.time() - done["time"]) / 86400 if every_months else None
        out.append((name, mi_left, days_left))
    return out


def service_line(name, mi_left, days_left):
    parts = []
    if mi_left is not None:
        parts.append(f"{round(-mi_left):,} miles overdue" if mi_left < 0 else f"due in {round(mi_left):,} miles")
    if days_left is not None and (mi_left is None or days_left < 30):
        parts.append(f"{round(-days_left)} days overdue" if days_left < 0 else f"due in {round(days_left)} days")
    return f"Your {name} is " + " or ".join(parts) + "." if parts else ""


@intent(r"^when(?:'s| is) (?:my |the )?next (oil change|tire rotation|service)$", r"^(?:what|which) (?:service|maintenance) is due$",
        r"^is (?:any |my )?(?:service|maintenance|an oil change) due$", r"^(?:car )?(?:service|maintenance) status$")
def service_due(m, text):
    status = service_status()
    if not status:
        return "I don't know your service history yet. Say: I just got an oil change, after the next one."
    want = m.group(1) if m.groups() and m.group(1) in ("oil change", "tire rotation") else None
    lines = [service_line(*s) for s in status if not want or s[0] == want]
    return " ".join(l for l in lines if l) or f"I don't have your {want} recorded yet."


@intent(r"^how (?:many|far) (?:miles|kilometers) (?:have i|has the car|did i) (?:driven|drive|gone)(?: with you)?$",
        r"^what(?:'s| is) (?:the |my )?(?:odometer|mileage)$")
def odometer(m, text):
    data = service_data()
    km = odometer_km(data)
    if km is None:
        return "I need the car data connection for that."
    return (f"The car is at about {miles(km)}." if "offset_km" in data else
            f"You've driven {miles(km)} with me. Tell me the odometer, like: the car has 45,000 miles, and I'll track it.")


def service_reminder():
    """For the greeting: services due within 300 miles or 14 days."""
    due = [s for s in service_status() if (s[1] is not None and s[1] < 300) or (s[2] is not None and s[2] < 14)]
    return " ".join(service_line(*s) for s in due)


@intent(r"^where(?:'s| is| did i (?:park|leave)) (?:my |the )?(?:car|truck)(?: parked)?$", r"^where did i park(?: the car)?$")
def where_parked(m, text):
    st = nav_call("/state")
    if not st:
        return "Navigation isn't running."
    pos = st["gps"].get("fix") or st["gps"].get("last")
    if not pos:
        return "I don't know: the GPS hasn't had a fix yet."
    near = nav_call(f"/nearby?lat={pos['lat']}&lon={pos['lon']}&limit=1") or {}
    spot = near.get("results", [{}])[0] if near.get("results") else {}
    when = time.strftime("%I:%M %p", time.localtime(pos["time"])).lstrip("0") if pos.get("time") else ""
    Ctx.screen = {"name": "nav", "time": time.time(), "focus": {"lat": pos["lat"], "lon": pos["lon"], "label": "Parked here"}}
    where = f"near {spot['name']}" + (f", {spot['area']}" if spot.get("area") else "") if spot else "where the map shows"
    return f"The car is {where}" + (f", as of {when}." if when else ".") + " It's on the dashboard map."


# Things to find nearby: what you say -> OpenStreetMap kinds in the offline places.
NEARBY = {"gas station": ["fuel"], "gas": ["fuel"], "petrol station": ["fuel"], "fuel": ["fuel"],
          "charging station": ["charging_station"], "charger": ["charging_station"], "ev charger": ["charging_station"],
          "coffee": ["cafe"], "coffee shop": ["cafe"], "cafe": ["cafe"], "food": ["fast_food", "restaurant"],
          "restaurant": ["restaurant"], "fast food": ["fast_food"], "parking": ["parking"], "parking lot": ["parking"],
          "hospital": ["hospital"], "pharmacy": ["pharmacy"], "atm": ["atm"], "bank": ["bank"], "rest stop": ["rest_area"],
          "restroom": ["toilets"], "bathroom": ["toilets"], "grocery store": ["supermarket"], "supermarket": ["supermarket"]}


@intent(r"^(?:find|where(?:'s| is)|take me to|navigate to|i need)(?: me)? (?:a |an |the |some )?(?:nearest |closest |nearby )?(.+?)(?: nearby| near me| around here| close by)?$")
def find_nearby(m, text):
    what = m.group(1)
    kinds = NEARBY.get(what) or NEARBY.get(what.rstrip("s"))
    if not kinds:
        return None
    found = nav_call("/nearby?kinds=" + ",".join(kinds) + "&limit=1")
    if found is None:
        return "Navigation isn't running."
    if "error" in found:
        return "I don't know where we are yet: the GPS hasn't had a fix."
    if not found["results"]:
        return f"I couldn't find a {what} nearby on the offline map."
    p = found["results"][0]
    Ctx.suggestion = (time.time(), p)
    if text.startswith(("take me", "navigate")):
        return accept_suggestion(None, "yes")
    away = say_distance_m(p["distance_m"])
    return f"The closest {what} is {p['name']}" + (f" on {p['area']}" if p.get("area") else "") + f", {away} away. Want me to take you there?"


def say_distance_m(m):
    if imperial():
        mi = m / 1609.344
        return f"{mi:.1f} miles" if mi < 10 else f"{round(mi)} miles"
    return f"{m / 1000:.1f} kilometers"


@api.post("/announce/fuel")
def announce_fuel(req):
    """From jarvis-obd when the tank is low: say so, with the nearest gas station."""
    pct = req.body.get("pct")
    text = f"Fuel is down to {pct} percent."
    found = nav_call("/nearby?kinds=fuel&limit=1") or {}
    if found.get("results") and found["results"][0]["distance_m"] < 40000:
        p = found["results"][0]
        Ctx.suggestion = (time.time(), p)
        text += f" The closest gas station is {p['name']}, {say_distance_m(p['distance_m'])} away. Say hey Jarvis, take me there."
    with lock:
        speak(text, wait=True)
    history.appendleft({"time": time.time(), "text": "", "intent": "low_fuel", "reply": text, "source": "jarvis"})
    return {"ok": True}


# ---------------------------------------------------------------- YouTube
# Before the music intents, so "play X on YouTube" isn't looked for in the music library.
def queue_videos(videos, start=0):
    urls = [youtube.stream_url(v["id"]) for v in videos]
    Ctx.queue_titles = {u: v["title"] + (f" from {v['channel']}" if v.get("channel") else "") for u, v in zip(urls, videos)}
    Ctx.yt_items = dict(zip(urls, videos))
    player.play(urls, None, start)
    Ctx.paused_for_wake = False


def append_mix(video):
    """Keeps a song going like a radio: YouTube's mix for it, added after it starts."""
    def work():
        try:
            rest = youtube.mix(video)[1:]
        except youtube.YouTubeError as e:
            log.info("no mix for %s: %s", video["id"], e)
            return
        if player.current_path() != youtube.stream_url(video["id"]):
            return     # something else is playing now
        for v in rest:
            url = youtube.stream_url(v["id"])
            Ctx.queue_titles[url] = v["title"] + (f" from {v['channel']}" if v.get("channel") else "")
            Ctx.yt_items[url] = v
            player.command("loadfile", url, "append")
    threading.Thread(target=work, daemon=True).start()


def play_video(video, then_mix=True):
    start = youtube.resume_position(video["id"])
    queue_videos([video], start)
    if then_mix and (video.get("duration") or 0) < youtube.LONG_S:
        append_mix(video)
    return start


def one_moment():
    if Ctx.do_speak:
        speak("Looking on YouTube.")


def yt_intent(fn):
    """Turns YouTube errors into a spoken reason."""
    def wrapped(m, text):
        if not youtube.ready():
            return "YouTube isn't installed yet. Run the setup again."
        one_moment()
        try:
            return fn(m, text)
        except youtube.YouTubeError as e:
            return str(e)[:1].upper() + str(e)[1:] + "."
    wrapped.__name__ = fn.__name__
    return wrapped


def said_from(start, video):
    when = f", from {start // 60} minutes in" if start >= 60 else ""
    return f"Playing {video['title']}" + (f" from {video['channel']}" if video.get("channel") else "") + when + "."


@intent(r"^(?:play|put on) (?:my )?(?:youtube )?(subscriptions|watch later|liked(?: videos)?|recommended(?: videos)?)(?: on youtube| from youtube)?$")
@yt_intent
def yt_feed(m, text):
    name = m.group(1).replace(" videos", "")
    videos = youtube.feed(name)
    if not videos:
        return f"Your {name} list is empty."
    queue_videos(videos)
    label = {"liked": "liked videos", "watch later": "Watch later list", "recommended": "recommended videos"}.get(name, name)
    return f"Playing your {label}, starting with {videos[0]['title']}."


@intent(r"^(?:play|shuffle) (?:my )?youtube playlist (.+)$", r"^(?:play|shuffle) (?:my )?playlist (.+) (?:on|from) youtube$")
@yt_intent
def yt_playlist(m, text):
    pl = youtube.find_playlist(m.group(1))
    if not pl:
        return f"I couldn't find a playlist called {m.group(1)} in your YouTube account."
    videos = youtube.playlist(pl["url"])
    if text.startswith("shuffle"):
        random.shuffle(videos)
    if not videos:
        return f"{pl['title']} is empty."
    queue_videos(videos)
    return f"Playing your playlist {pl['title']}."


@intent(r"^(?:resume|continue|finish) (?:my |the )?(?:podcast|video|episode|show)$", r"^continue where i left off$")
@yt_intent
def yt_resume(m, text):
    v = youtube.last_unfinished()
    if not v:
        return "There's nothing to pick up. Long videos remember where they stopped."
    start = play_video(v, then_mix=False)
    return said_from(start, v)


@intent(r"^(?:play|put on) (?:the )?(?:latest|newest|new|last) (?:video |episode )?(?:from|by|of) (.+?)(?: on youtube)?$")
@yt_intent
def yt_latest(m, text):
    ch, videos = youtube.channel_videos(m.group(1), 10)
    if not videos:
        return f"I couldn't find a YouTube channel called {m.group(1)}."
    queue_videos(videos)
    return f"Playing the latest from {ch['title']}: {videos[0]['title']}."


@intent(r"^(?:play|put on) (?:the )?(?:latest |newest )?(?:episode of )?(?:the )?(.+?) podcast(?: on youtube)?$")
@yt_intent
def yt_podcast(m, text):
    found = youtube.podcast(m.group(1))
    if not found:
        return f"I couldn't find the {m.group(1)} podcast on YouTube."
    start = play_video(found[0], then_mix=False)
    return said_from(start, found[0])


@intent(r"^(?:play|put on) (?:a )?(?:youtube )?(?:mix|radio) (?:of|for|based on|like) (.+?)(?: on youtube)?$",
        r"^(?:play|put on) (.+?) (?:mix|radio) on youtube$")
@yt_intent
def yt_mix(m, text):
    found = youtube.search(m.group(1), 1)
    if not found:
        return f"I couldn't find {m.group(1)} on YouTube."
    videos = youtube.mix(found[0])
    queue_videos(videos)
    return f"Playing a mix based on {found[0]['title']}."


@intent(r"^(?:play|put on|watch) (.+?) (?:on|from) youtube$", r"^(?:play )?youtube (.+)$", r"^search youtube for (.+)$")
@yt_intent
def yt_play(m, text):
    found = youtube.search(m.group(1), 1)
    if not found:
        return f"I couldn't find {m.group(1)} on YouTube."
    start = play_video(found[0])
    return said_from(start, found[0])


def current_video():
    v = Ctx.yt_items.get(player.current_path() or "")
    return v if v and youtube.video_id(v["url"]) else None


def save_positions():
    """Every few seconds: where the long YouTube video is, so it can resume later."""
    while True:
        time.sleep(10)
        try:
            v = current_video()
            if v and not player.get("pause"):
                pos, dur = player.get("time-pos"), player.get("duration")
                if pos is not None:
                    youtube.save_position(v["id"], pos, dur, v["title"])
        except (player.PlayerError, OSError) as e:
            log.debug("position: %s", e)


@api.get("/youtube/search")
def yt_search_api(req):
    q = req.query.get("q", "").strip()
    try:
        return {"results": youtube.search(q, 8) if q else []}
    except youtube.YouTubeError as e:
        return {"results": [], "error": str(e)}


@api.get("/youtube/list")
def yt_list_api(req):
    what = req.query.get("what", "")
    try:
        if what == "playlists":
            return {"results": youtube.my_playlists(), "signed_in": youtube.has_cookies()}
        if what in youtube.FEEDS:
            return {"results": youtube.feed(what), "signed_in": True}
        if what.startswith("https://www.youtube.com/playlist?list="):
            return {"results": youtube.playlist(what)}
        if what == "continue":
            v = youtube.last_unfinished()
            return {"results": [v] if v else []}
    except youtube.YouTubeError as e:
        return {"results": [], "error": str(e), "signed_in": youtube.has_cookies()}
    return {"results": [], "error": "unknown list"}


@api.post("/youtube/play")
def yt_play_api(req):
    """{"items": [entries], "index": n}: plays from item n, then the rest; one song continues as a mix."""
    items = [i for i in req.body.get("items") or [] if isinstance(i, dict) and youtube.video_id(i.get("url"))]
    n = int(req.body.get("index") or 0)
    if not items or not 0 <= n < len(items):
        return {"error": "nothing to play"}
    with lock:
        if len(items) == 1 or req.body.get("mix"):
            play_video(items[n])
        else:
            queue_videos(items[n:], youtube.resume_position(items[n]["id"]))
    return {"ok": True}


# ---------------------------------------------------------------- numbers
UNITS = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen " \
        "fifteen sixteen seventeen eighteen nineteen".split()
TENS = "_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()


def words_to_number(text):
    """'twenty five' -> 25, 'a hundred' -> 100, '40' -> 40; None if no number."""
    m = re.search(r"\d+", text)
    if m:
        return int(m.group())
    total, found = 0, False
    for w in text.replace("-", " ").split():
        if w in UNITS:
            total += UNITS.index(w)
            found = True
        elif w in TENS:
            total += TENS.index(w) * 10
            found = True
        elif w == "hundred":
            total = max(total, 1) * 100
            found = True
        elif w in ("a", "an") and not found:
            total = 1 if "hundred" in text else total
        elif w == "half" and not found:
            return 0.5
    return total if found else None


def say_number(n):
    return str(int(n)) if float(n).is_integer() else str(n)


# ---------------------------------------------------------------- music
def queue_songs(songs):
    urls = []
    Ctx.queue_titles, Ctx.yt_items = {}, {}
    for s in songs:
        url = jf.stream_url(s["Id"])
        artist = s.get("AlbumArtist") or ", ".join(s.get("Artists") or [])
        Ctx.queue_titles[url] = f"{s.get('Name', 'unknown')}" + (f" by {artist}" if artist else "")
        urls.append(url)
    player.play(urls, jf.auth_header())
    Ctx.paused_for_wake = False


def describe(item):
    kind = {"MusicArtist": "", "MusicAlbum": "the album ", "Playlist": "the playlist ", "Audio": ""}
    name = item.get("Name", "")
    if item["Type"] == "Audio" and item.get("AlbumArtist"):
        name += f" by {item['AlbumArtist']}"
    return kind.get(item["Type"], "") + name


@intent(r"^(?:play|shuffle|put on) (?:some |my |all )?(?:music|songs|something|anything)(?: please)?$",
        r"^shuffle(?: all| everything)?$", r"^(?:play|shuffle) (?:all|everything)$")
def play_random(m, text):
    if not jf.ready():
        return "The music library is still being set up."
    songs = jf.random_songs()
    if not songs:
        return "Your music library is empty. Copy some songs into the Music folder first."
    queue_songs(songs)
    return "Shuffling your music."


@intent(r"^(play|shuffle|put on) (?:the )?(album|playlist|artist) (.+)$",
        r"^(play|shuffle|put on) (?:some )?(?:songs|music|tracks) (by) (.+)$",
        r"^(play|shuffle|put on) (.+)$")
def play_query(m, text):
    if not jf.ready():
        return "The music library is still being set up."
    groups = m.groups()
    shuffle = groups[0] == "shuffle"
    if len(groups) == 3:
        kind, query = groups[1], groups[2]
        types = {"album": ["MusicAlbum"], "playlist": ["Playlist"]}.get(kind, ["MusicArtist"])
    else:
        query, types = groups[1], None
    item = jf.find(query, types)
    if not item and " by " in query:
        item = jf.find(query.split(" by ")[0], ["Audio"])
    if not item:
        return f"I couldn't find {query} in your music."
    songs = jf.songs_for(item, shuffle)
    if not songs:
        return f"{describe(item)} has no songs."
    queue_songs(songs)
    return f"Playing {describe(item)}."


@intent(r"^(?:pause|hold on|wait)(?: the)?(?: music| song)?$")
def pause(m, text):
    player.set_("pause", True)
    Ctx.paused_for_wake = False
    return ""


@intent(r"^(?:stop|stop (?:the )?(?:music|song|playing)|quiet|silence|shut up)$")
def stop(m, text):
    player.command("stop")
    Ctx.paused_for_wake = False
    try_json(local_url("TTS_PORT", "/stop"), {})
    return ""


@intent(r"^(?:resume|continue|unpause|play again|keep playing|carry on)(?: the)?(?: music| song)?$",
        r"^play$")
def resume(m, text):
    if player.get("idle-active"):
        return play_random(None, text)
    player.set_("pause", False)
    Ctx.paused_for_wake = False
    return ""


@intent(r"^(?:next|skip)(?: (?:song|track|one|this))?$", r"^skip (?:this|it)(?: song)?$")
def next_song(m, text):
    player.command("playlist-next", "force")
    Ctx.paused_for_wake = False
    return ""


@intent(r"^(?:previous|go back|last|back)(?: (?:song|track|one))?$", r"^play the (?:previous|last) (?:song|track|one)$")
def prev_song(m, text):
    player.command("playlist-prev", "force")
    Ctx.paused_for_wake = False
    return ""


@intent(r"what(?:'s| is) (?:this|playing|this song|the song|the name of this song)",
        r"^(?:who|what) (?:sings|is singing|is this)", r"^what song is (?:this|playing)")
def now_playing(m, text):
    title = Ctx.queue_titles.get(player.current_path() or "")
    if not title:
        return "Nothing is playing right now."
    return f"This is {title}."


@intent(r"^(?:scan|refresh|update|rescan) (?:the |my )?(?:music )?library$")
def refresh(m, text):
    jf.refresh()
    return "Scanning the music library for new songs."


@intent(r"^how many songs")
def song_count(m, text):
    return f"You have {jf.song_count()} songs."


# ---------------------------------------------------------------- volume
def output(path, data):
    out = try_json(local_url("OUTPUT_PORT", path), data)
    if out is None:
        raise RuntimeError("the audio output service isn't running")
    return out


@intent(r"^(?:set )?(?:the )?volume (?:to |at )?(.+?)(?: percent)?$", r"^(?:turn|set) (?:it|the volume) to (.+?)(?: percent)?$")
def set_volume(m, text):
    n = words_to_number(m.group(1))
    if n is None:
        return None  # not a number: let another intent try
    if n <= 10:
        n *= 10  # "volume seven" means 70 %
    return f"Volume {output('/volume', {'level': int(n)})['volume']}."


@intent(r"^(?:volume up|louder|turn (?:it|the volume|the music) up|increase (?:the )?volume|a bit louder)$")
def volume_up(m, text):
    return f"Volume {output('/volume', {'delta': 10})['volume']}."


@intent(r"^(?:volume down|quieter|softer|turn (?:it|the volume|the music) down|decrease (?:the )?volume|lower (?:the )?volume|a bit quieter)$")
def volume_down(m, text):
    return f"Volume {output('/volume', {'delta': -10})['volume']}."


@intent(r"^mute$", r"^mute (?:the )?(?:sound|audio|volume)$")
def mute(m, text):
    output("/mute", {"on": True})
    return ""


@intent(r"^unmute")
def unmute(m, text):
    output("/mute", {"on": False})
    return "Sound is back on."


@intent(r"^what(?:'s| is) the volume")
def get_volume(m, text):
    st = output("/state", None)
    return f"Volume is {st['volume']}" + (", muted." if st["muted"] else ".")


# ---------------------------------------------------------------- time
def clock_caveat():
    return "" if system.clock_synced() else " My clock hasn't been synced since I started, so it may be off."


@intent(r"what(?:'s| is) the time", r"^what time is it", r"^(?:the )?time$", r"^tell me the time",
        r"^(?:what|was|whats|what's)\b(?:(?!timer| left).)*\btime\b(?: is it| now)?$")
def tell_time(m, text):
    now = datetime.datetime.now()
    return f"It's {now.strftime('%I:%M %p').lstrip('0')}." + clock_caveat()


@intent(r"what(?:'s| is) (?:the |today's )?date", r"what day is (?:it|today)", r"^(?:the )?date$")
def tell_date(m, text):
    now = datetime.datetime.now()
    return f"It's {now.strftime('%A, %B')} {now.day}." + clock_caveat()


@intent(r"^(?:set )?(?:a )?timer (?:for )?(.+?) (second|minute|hour)s?$")
def set_timer(m, text):
    n = words_to_number(m.group(1))
    if not n:
        return "How long should the timer be?"
    secs = n * {"second": 1, "minute": 60, "hour": 3600}[m.group(2)]
    label = f"{say_number(n)} {m.group(2)}{'' if n == 1 else 's'}"

    def ring():
        Ctx.timers = [t for t in Ctx.timers if t[2] is not timer]
        try_json(local_url("TTS_PORT", "/chime"), {"kind": "timer"})
        speak(f"Your {label} timer is done.")

    timer = threading.Timer(secs, ring)
    timer.daemon = True
    timer.start()
    Ctx.timers.append((time.time() + secs, label, timer))
    return f"Timer set for {label}."


@intent(r"^(?:cancel|stop|delete) (?:the |my |all )?timers?$")
def cancel_timer(m, text):
    for _, _, t in Ctx.timers:
        t.cancel()
    n, Ctx.timers = len(Ctx.timers), []
    return "Timer cancelled." if n else "There's no timer running."


@intent(r"how (?:much time|long) (?:is )?left", r"^(?:check )?(?:the )?timer$")
def timer_left(m, text):
    if not Ctx.timers:
        return "There's no timer running."
    end, label, _ = min(Ctx.timers)
    left = int(end - time.time())
    return f"{left // 60} minutes and {left % 60} seconds left on your {label} timer."


# ---------------------------------------------------------------- the car (OBD-II, see obd.py)
def imperial():
    return setting("UNITS").lower() == "imperial"


def car_state():
    """Live car data, or None with a spoken reason in Ctx.car_reason."""
    st = try_json(local_url("OBD_PORT", "/state"), timeout=5)
    if st is None:
        Ctx.car_reason = "The car data service isn't running."
    elif st["status"] == "off":
        Ctx.car_reason = "Car data is switched off in the settings."
    elif st["status"] != "connected" or (st.get("age_s") or 99) > 30:
        Ctx.car_reason = "I'm not connected to the car right now. Is the engine on and the OBD adapter plugged in?"
    else:
        return st
    return None


def say_temp(c):
    return f"{round(c * 9 / 5 + 32)} degrees" if imperial() else f"{c} degrees"


def say_speed(kmh):
    return f"{round(kmh / 1.609344)} miles per hour" if imperial() else f"{kmh} kilometers per hour"


def car_value(key, fmt):
    st = car_state()
    if not st:
        return Ctx.car_reason
    v = st["data"].get(key)
    return fmt(v) if v is not None else "The car isn't reporting that."


@intent(r"(?:coolant|engine) temp(?:erature)?", r"how hot is the engine", r"is the engine (?:hot|overheating|warm)")
def coolant(m, text):
    hot = float(setting("OBD_OVERHEAT_C") or 110)
    return car_value("coolant_c", lambda c: f"Engine coolant is at {say_temp(c)}." +
                     (" That's too hot: pull over safely." if c >= hot else " That's normal." if 75 <= c < hot else
                      " It's still warming up." if c < 75 else ""))


@intent(r"\b(?:rpm|revs|engine speed)\b")
def rpm(m, text):
    return car_value("rpm", lambda r: f"The engine is at {r} RPM.")


@intent(r"how fast am i", r"(?:what's|what is) my speed", r"current speed")
def speed(m, text):
    return car_value("speed_kmh", lambda s: f"You're doing {say_speed(s)}.")


@intent(r"(?:battery|car|charging) voltage", r"(?:how's|how is|check) the (?:car )?battery", r"^battery$")
def battery(m, text):
    return car_value("battery_v", lambda v: f"Battery is at {v} volts." +
                     (" That's low." if v < 11.8 else " The alternator is charging." if v >= 13.2 else ""))


@intent(r"(?:fuel|gas) (?:level|left|tank)", r"how much (?:fuel|gas)", r"(?:am i|are we) low on (?:fuel|gas)")
def fuel(m, text):
    return car_value("fuel_pct", lambda p: f"The tank is {p} percent full." + (" You should fill up soon." if p < 15 else ""))


def nav_call(path, data=None):
    """nav's answer, its error ({"error": ...}) when it refused, or None when it isn't running."""
    try:
        return http_json(local_url("NAV_PORT", path), data, timeout=30)
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read())
        except ValueError:
            return {"error": str(e)}
    except (OSError, ValueError):
        return None


def nav_start(place):
    try:
        return http_json(local_url("NAV_PORT", "/start"), {"lat": place["lat"], "lon": place["lon"], "name": place["name"]}, timeout=30)
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read())
        except ValueError:
            return {"error": "I couldn't plan that route"}
    except OSError:
        return {"error": "navigation isn't running"}


@intent(r"^(?:navigate|directions|drive|route me|take me|get me|bring me|go)(?: me)? to (.+)$", r"^navigate (.+)$", r"^how (?:do|can) i get to (.+)$",
        r"^(?:take|drive|get|bring) me home$", r"^(?:go|head|navigate) home$")
def navigate_to(m, text):
    where = (m.group(1) if m.groups() else "home").strip()
    best = memory.place(where)
    if best:
        best = {"name": best["name"], "lat": best["lat"], "lon": best["lon"]}
    else:
        found = nav_call("/search?q=" + urllib.parse.quote(where))
        if found is None:
            return "Navigation isn't running."
        if not found["results"]:
            return f"I couldn't find {where}."
        best = found["results"][0]
    out = nav_start(best)
    if "error" in out:
        return out["error"][:1].upper() + out["error"][1:] + "."
    note = "" if out["live"] else " I'll start guiding once the GPS has a fix."
    return f"Heading to {best['name']}. {out['distance']}, about {out['duration']}.{note}"


@intent(r"^(?:stop|cancel|end|quit)(?: the)? (?:navigation|navigating|route|directions)$", r"^(?:stop|cancel) guiding$")
def navigate_stop(m, text):
    nav_call("/stop", {})
    return "Navigation stopped."


@intent(r"^how (?:far|long)(?: is it| until| till| to go| left| are we| away)", r"^when (?:will|do|are) (?:we|i) (?:arrive|get there)", r"\beta\b",
        r"^how much (?:further|farther)")
def navigate_eta(m, text):
    st = nav_call("/state")
    trip = st and st.get("trip")
    if not trip:
        return "We're not navigating anywhere right now."
    arrive = time.strftime("%I:%M %p", time.localtime(trip["eta"])).lstrip("0")
    mi = trip["remaining_m"] / (1609.344 if st["imperial"] else 1000)
    unit = "miles" if st["imperial"] else "kilometers"
    left = f"{mi:.1f}" if mi < 10 else str(round(mi))
    return f"{left} {unit} to go, arriving around {arrive}."


@intent(r"(?:car|engine|vehicle) (?:status|report|health)", r"how(?:'s| is) the car\b", r"^car$")
def car_status(m, text):
    st = car_state()
    if not st:
        return Ctx.car_reason
    d = st["data"]
    parts = []
    if d.get("coolant_c") is not None:
        parts.append(f"engine at {say_temp(d['coolant_c'])}")
    if d.get("battery_v") is not None:
        parts.append(f"battery {d['battery_v']} volts")
    if d.get("fuel_pct") is not None:
        parts.append(f"fuel {d['fuel_pct']} percent")
    if d.get("rpm") is not None:
        parts.append(f"{d['rpm']} RPM")
    return ("Car: " + ", ".join(parts) + ".") if parts else "The car isn't sending data yet."


@intent(r"^(?:clear|reset|erase|delete|turn off) (?:the |all )?(?:(?:check engine|trouble|diagnostic|error|fault|engine) )?(?:light|codes?)$")
def clear_codes(m, text):
    if not car_state():
        return Ctx.car_reason
    Ctx.clear_pending = time.time()
    return ("This erases the trouble codes and turns off the check engine light; if the fault is still there "
            "it will come back. To go ahead, say: hey Jarvis, confirm clear codes.")


@intent(r"^confirm(?: clear| clearing)?(?: the)?(?: trouble)? codes$")
def confirm_clear(m, text):
    if time.time() - getattr(Ctx, "clear_pending", 0) > 60:
        return "There's nothing to confirm. Say clear the codes first."
    Ctx.clear_pending = 0
    out = try_json(local_url("OBD_PORT", "/clear"), {"confirm": True}, timeout=20)
    return "Trouble codes cleared." if out and out.get("cleared") else "The car didn't accept the clear command."


@intent(r"check engine", r"(?:trouble|diagnostic|error|fault|engine) codes?", r"what(?:'s| is) wrong with (?:the|my) car",
        r"^(?:read|scan) (?:the )?(?:car|codes)")
def read_codes(m, text):
    if not car_state():
        return Ctx.car_reason
    out = try_json(local_url("OBD_PORT", "/dtc"), timeout=20)
    if out is None or "codes" not in out:
        return "I couldn't read the codes from the car."
    codes = out["codes"]
    if not codes:
        return "No trouble codes. The engine computer hasn't logged any faults."
    parts = [f"{len(codes)} trouble code{'s' if len(codes) > 1 else ''}."]
    for c in codes[:5]:
        meaning = c["meaning"]
        if meaning.startswith("a ") and llm.mode() != "off":  # not in the built-in list: ask the AI
            ai, _ = llm.answer(f"In one short sentence, what does OBD-II trouble code {c['code']} mean on a Mazda CX-5, "
                               "and is it urgent?")
            meaning = ai or meaning
        parts.append(f"{' '.join(c['code'])}: {meaning}.")
    return " ".join(parts)


@intent(r"(?:fuel economy|gas mileage|\bmpg\b|miles per gallon|fuel consumption)", r"(?:this|current|my|last) trip",
        r"how far have i (?:driven|gone)")
def trip(m, text):
    st = try_json(local_url("OBD_PORT", "/state"), timeout=5) or {}
    cur = st.get("trip")
    last = (try_json(local_url("OBD_PORT", "/trips?n=1"), timeout=5) or {}).get("trips") or []
    t, which = (cur, "This trip") if cur and "last" not in text else ((last[0], "Your last trip") if last else (None, ""))
    if not t:
        return "I haven't logged any trips yet."
    if imperial():
        s = f"{which}: {t['distance_mi']} miles in {round(t['minutes'])} minutes"
        if t.get("mpg"):
            s += f", averaging {t['mpg']} miles per gallon"
    else:
        s = f"{which}: {t['distance_km']} kilometers in {round(t['minutes'])} minutes"
        if t.get("l_per_100km"):
            s += f", using {t['l_per_100km']} liters per 100 kilometers"
    return s + "."


# ---------------------------------------------------------------- status
@intent(r"(?:system|pi|car jarvis|jarvis|service|services) status", r"^status(?: report)?$",
        r"^how are you(?: doing)?$", r"^are you (?:ok|okay|alright|working)",
        r"^is (?:everything|jellyfin|the music server) (?:ok|okay|running|working|up)")
def status(m, text):
    s = system.summary()
    down = [system.FRIENDLY.get(x["name"], x["name"]) for x in system.services()
            if x["active"] != "active" and x["enabled"] == "enabled" and x["name"] in system.FRIENDLY]
    mem = s["memory"]
    parts = ["All systems are running." if not down else f"Warning: {', '.join(down)} {'is' if len(down) == 1 else 'are'} down."]
    if s["cpu_temp_c"]:
        parts.append(f"CPU at {round(s['cpu_temp_c'])} degrees.")
    parts.append(f"Memory {mem['used'] / 2**30:.1f} of {mem['total'] / 2**30:.0f} gigabytes used.")
    th = s["throttled"] or {}
    if th.get("undervoltage_now") or th.get("undervoltage_since_boot"):
        parts.append("My power supply is too weak: I've seen under-voltage.")
    net = system.network()
    if net["hotspot"]:
        parts.append("I'm running my own Wi-Fi hotspot.")
    elif net["connections"]:
        parts.append(f"Connected to {net['connections'][0]['label']}.")
    return " ".join(parts)


@intent(r"(?:what(?:'s| is) )?(?:your|my|the) ip(?: address)?", r"(?:network|wi-?fi|internet) status",
        r"^(?:am i|are you|are we) (?:online|connected)", r"^is there internet")
def network(m, text):
    net = system.network()
    ips = [i["ip"] for i in net["ips"]]
    where = "my own hotspot" if net["hotspot"] else (net["connections"][0]["label"] if net["connections"] else "no network")
    reply = f"I'm on {where}"
    if ips:
        reply += f", address {ips[0].replace('.', ' dot ')}"
    return reply + (". The internet is reachable." if net["online"] else ". There's no internet connection.")


@intent(r"how hot are you", r"(?:cpu|processor|pi) temperature", r"^(?:are you|is the pi) (?:hot|overheating)")
def temperature(m, text):
    t = system.cpu_temp()
    return f"My processor is at {round(t)} degrees." if t else "I can't read my temperature."


# ---------------------------------------------------------------- power
@intent(r"^(?:shut ?down|power off|turn (?:yourself )?off)(?: now)?$")
def shutdown(m, text):
    return schedule_power("poweroff", "Shutting down")


@intent(r"^(?:reboot|restart)(?: yourself| now| the pi)?$")
def reboot(m, text):
    return schedule_power("reboot", "Restarting")


@intent(r"^(?:shut ?down|power off|turn (?:yourself )?off) in (.+?) (minute|hour)s?$")
def shutdown_later(m, text):
    n = words_to_number(m.group(1))
    if not n:
        return None
    seconds = n * (3600 if m.group(2) == "hour" else 60)
    return schedule_power("poweroff", "Shutting down", seconds, f"{say_number(n)} {m.group(2)}{'s' if n != 1 else ''}")


def schedule_power(action, verb, seconds=10, when="10 seconds"):
    if Ctx.shutdown_timer:
        Ctx.shutdown_timer.cancel()
    Ctx.shutdown_timer = threading.Timer(seconds, lambda: subprocess.run(["sudo", "-n", "systemctl", action]))
    Ctx.shutdown_timer.start()
    return f"{verb} in {when}. Say hey Jarvis, cancel, to stop."


@intent(r"^(?:cancel|never ?mind|nothing|forget it|no|stop listening)$")
def cancel(m, text):
    Ctx.suggestion = None
    if Ctx.shutdown_timer:
        Ctx.shutdown_timer.cancel()
        Ctx.shutdown_timer = None
        return "Cancelled."
    return ""


# ---------------------------------------------------------------- online extras
WEATHER = {0: "clear", 1: "mostly clear", 2: "partly cloudy", 3: "overcast", 45: "foggy", 48: "foggy",
           51: "light drizzle", 53: "drizzle", 55: "heavy drizzle", 61: "light rain", 63: "rain",
           65: "heavy rain", 71: "light snow", 73: "snow", 75: "heavy snow", 80: "rain showers",
           81: "rain showers", 82: "heavy showers", 95: "thunderstorms", 96: "thunderstorms with hail",
           99: "thunderstorms with hail"}


def weather_here():
    """Today's forecast where the car is (GPS), else at WEATHER_LAT/LON; or a reason string."""
    here = gps_here()
    lat, lon = (here["lat"], here["lon"]) if here else (setting("WEATHER_LAT"), setting("WEATHER_LON"))
    if not (lat and lon):
        return "Weather isn't set up. Add your location to the config file, or plug in the GPS."
    if not online():
        return "I need an internet connection for the weather."
    url = ("https://api.open-meteo.com/v1/forecast?latitude=%s&longitude=%s&current=temperature_2m,weather_code"
           "&daily=temperature_2m_max,temperature_2m_min,precipitation_probability_max&forecast_days=1&timezone=auto%s"
           % (lat, lon, "&temperature_unit=fahrenheit" if imperial() else ""))
    return try_json(url, timeout=8) or "I couldn't get the weather right now."


@intent(r"weather", r"temperature outside", r"(?:is it|will it|going to) (?:rain|snow)", r"forecast")
def weather(m, text):
    d = weather_here()
    if isinstance(d, str):
        return d
    cur, day = d["current"], d["daily"]
    return (f"It's {round(cur['temperature_2m'])} degrees and {WEATHER.get(cur['weather_code'], 'unsettled')}. "
            f"Today, high {round(day['temperature_2m_max'][0])}, low {round(day['temperature_2m_min'][0])}, "
            f"with a {day['precipitation_probability_max'][0]} percent chance of rain.")


@intent(r"^(?:help|what can you do|what do you do|what can i say)")
def help_(m, text):
    return ("I can help with " + ", ".join(n.lower() for n, _ in COMMANDS[:-1]) + ", and myself. "
            "Say help with, then one of those, for examples. The full list is on the dashboard's Jarvis screen.")


# ---------------------------------------------------------------- plumbing
FILLER = re.compile(r"^(?:(?:hey |ok |okay )?jarvis[, ]*|please |can you |could you |would you |will you |"
                    r"i want to |i'd like to |let's |go ahead and )+")


# What speech recognition writes for words it doesn't know as one word.
HEARD_AS = [(re.compile(r"\b(?:you ?tube|u tube|you chew|you tubes?)\b"), "youtube")]


def normalize(text):
    t = text.lower().strip()
    t = re.sub(r"[^a-z0-9' -]+", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    for pattern, word in HEARD_AS:
        t = pattern.sub(word, t)
    t = FILLER.sub("", t)
    return re.sub(r" please$", "", t).strip()


def run_intents(t):
    """The first command that matches and accepts t: (name, reply), or None."""
    for patterns, fn in INTENTS:
        for p in patterns:
            m = p.search(t)
            if not m:
                continue
            try:
                reply = fn(m, t)
            except Exception as e:
                log.exception("intent %s failed", fn.__name__)
                reply = f"Sorry, that didn't work: {e}"
            if reply is not None:
                return fn.__name__, reply
    return None


def handle(text, do_speak=True, alternatives=()):
    """alternatives: other versions of what was heard (the second speech recognizer's); the first
    version that's a command wins, and only if none is, the first goes to the AI."""
    Ctx.do_speak = do_speak
    t = normalize(text)
    if not t:
        return {"intent": "empty", "reply": ""}
    for cand in [t] + [normalize(a) for a in alternatives if a]:
        if not cand:
            continue
        found = run_intents(cand)
        if found:
            name, reply = found
            if do_speak and reply:
                speak(reply, wait=True)
            return {"intent": name, "reply": reply, "heard": cand}
    # Nothing matched: it's a question for the LLM.
    if do_speak and llm.mode() != "off" and not llm.cloud_ready():
        speak("Let me think.")
    on_sentence = (lambda s: speak(s)) if do_speak else None
    reply, spoken = llm.answer(t, on_sentence)
    if reply is None:
        reply, spoken = "Sorry, I didn't understand that.", False
    if do_speak and not spoken:
        speak(reply, wait=True)
    return {"intent": "question", "reply": reply}


def resume_if_paused():
    if Ctx.paused_for_wake:
        Ctx.paused_for_wake = False
        try:
            player.set_("pause", False)
        except player.PlayerError:
            pass


@api.get("/music/search")
def music_search(req):
    q = req.query.get("q", "").strip()
    if not q or not jf.ready():
        return {"results": []}
    hits = jf.items(searchTerm=q, IncludeItemTypes="MusicArtist,MusicAlbum,Playlist,Audio", Limit=12)
    return {"results": [{"id": h["Id"], "type": h["Type"], "name": h.get("Name", ""), "label": describe(h)} for h in hits]}


@api.post("/music/play")
def music_play(req):
    item = {"Id": str(req.body.get("id", "")), "Type": str(req.body.get("type", ""))}
    if not jf.ready() or not item["Id"]:
        return 503, {"error": "the music library isn't ready"}
    if item["Type"] == "Audio":
        songs = [jf.get(f"/Items/{item['Id']}", userId=jf.user)]
    else:
        songs = jf.songs_for(item)
    if not songs:
        return 404, {"error": "no songs there"}
    with lock:
        queue_songs(songs)
    return {"ok": True}


@api.post("/wake")
def on_wake(req):
    if player.is_playing():
        player.set_("pause", True)
        Ctx.paused_for_wake = True
    try_json(local_url("TTS_PORT", "/chime"), {"kind": "wake"})
    return {"ok": True}


@api.post("/cancel")
def on_cancel(req):
    resume_if_paused()
    return {"ok": True}


@api.post("/command")
def on_command(req):
    text = str(req.body.get("text", ""))
    alternatives = [str(a) for a in (req.body.get("alternatives") or [])][:3]
    with lock:
        result = handle(text, req.body.get("speak", True), alternatives)
        # Jarvis asked something back, or it's a conversation: the listener waits for an answer.
        result["followup"] = bool(result["reply"]) and (result["reply"].rstrip().endswith("?") or result["intent"] == "question")
        if not result["followup"]:
            resume_if_paused()
    log.info("%r -> %s: %r", text, result["intent"], result["reply"])
    if result["intent"] == "question":
        try:
            memory.log_talk(normalize(text), result["reply"])
        except Exception as e:
            log.warning("couldn't save the conversation: %s", e)
    history.appendleft({"time": time.time(), "text": text, **result, "source": req.body.get("source", "web")})
    return result


@api.get("/state")
def state(req):
    try:
        playing = {"playing": player.is_playing(), "title": Ctx.queue_titles.get(player.current_path() or "")}
        v = current_video()
        if v:
            playing["youtube"] = {"id": v["id"], "thumb": v["thumb"], "pos": player.get("time-pos"),
                                  "duration": player.get("duration")}
    except player.PlayerError:
        playing = {"playing": False, "title": None}
    return {"history": list(history), "music": playing, "screen": Ctx.screen, "jellyfin_ready": jf.ready(),
            "timers": [{"label": l, "left_s": int(e - time.time())} for e, l, _ in Ctx.timers],
            "llm": {"mode": llm.mode(), "local_model": llm.local_model(), "cloud": bool(llm.cloud_key()),
                    "cloud_model": setting("CLOUD_LLM_MODEL"), "online": online()}}


# ---------------------------------------------------------------- greeting
def weather_heads_up():
    d = weather_here()
    if isinstance(d, str):
        return ""
    cur, day = d["current"], d["daily"]
    temp, code = round(cur["temperature_2m"]), cur["weather_code"]
    out = f"It's {temp} degrees and {WEATHER.get(code, 'unsettled')}."
    if temp <= (32 if imperial() else 0):
        out += " It's freezing out, so watch for ice."
    elif code in (71, 73, 75, 77, 85, 86):
        out += " Take it easy on the roads."
    elif (day["precipitation_probability_max"][0] or 0) >= 60 and code not in (61, 63, 65, 80, 81, 82, 95, 96, 99):
        out += " Rain is likely later."
    return out


def greeting_text():
    synced = system.clock_synced()
    hour = datetime.datetime.now().hour
    part = ("morning" if 4 <= hour < 12 else "afternoon" if 12 <= hour < 17 else "evening") if synced else ""
    who = memory.name()
    parts = [(f"Good {part}" if part else "Hello") + (f", {who}." if who else ".")]
    parts.append(weather_heads_up())
    try:
        parts.append(service_reminder())
    except Exception as e:
        log.info("no service reminder: %s", e)
    todo = [f for f in memory.facts(20) if f["text"].lower().startswith("to ") and time.time() - f["created"] < 7 * 86400]
    if todo:
        parts.append("Don't forget " + " and ".join(memory.second_person(f["text"]) for f in todo[:2]) + ".")
    usual = memory.usual_trip(here=gps_here()) if synced else None
    if usual and not (nav_call("/state") or {}).get("trip"):
        Ctx.suggestion = (time.time(), usual)
        parts.append(f"Around now you usually head to {usual['name']}. Want me to take you there?")
    return " ".join(p for p in parts if p)


def greet():
    """Once per boot (the Pi starts with the car): wait for the voice, then say hello."""
    marker = os.path.join(RUN_DIR, "greeted")
    if os.path.exists(marker) or not memory.pref("greeting"):
        return
    for _ in range(60):
        if try_json(local_url("TTS_PORT", "/health"), timeout=3) is not None:
            break
        time.sleep(2)
    time.sleep(3)   # let the network and GPS settle a little
    open(marker, "w").close()
    try:
        text = greeting_text()
    except Exception:
        log.exception("greeting failed")
        return
    log.info("greeting: %s", text)
    with lock:
        speak(text, wait=True)
    history.appendleft({"time": time.time(), "text": "", "intent": "greeting", "reply": text, "source": "jarvis"})


def main():
    threading.Thread(target=greet, daemon=True).start()
    threading.Thread(target=save_positions, daemon=True).start()
    youtube.serve_relay()
    llm.warm_up()
    log.info("ready")
    api.serve(setting("BRAIN_PORT"))


if __name__ == "__main__":
    main()
