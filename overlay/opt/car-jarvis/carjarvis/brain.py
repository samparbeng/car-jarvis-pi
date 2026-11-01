"""jarvis-brain: turns what was said into an action and a spoken reply.

Everything here works offline: music through Jellyfin, volume, time and date,
timers, Pi and service status, network info, shutdown. Weather and open
questions use the internet or the local LLM when available.

API on 127.0.0.1:BRAIN_PORT:
POST /command {"text": "...", "speak": true}  -> {"intent", "reply"}
POST /wake     the wake word was heard: pause music, play the chime
POST /cancel   nothing was said after the wake word: resume music
GET  /state
"""
import datetime
import re
import subprocess
import threading
import time
from collections import deque

from . import llm, player, system
from .common import Api, get_logger, local_url, online, setting, speak, try_json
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


def intent(*patterns):
    def deco(fn):
        INTENTS.append(([re.compile(p) for p in patterns], fn))
        return fn
    return deco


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
    Ctx.queue_titles = {}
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


@intent(r"what(?:'s| is) the time", r"^what time is it", r"^(?:the )?time$", r"^tell me the time")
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


def schedule_power(action, verb):
    if Ctx.shutdown_timer:
        Ctx.shutdown_timer.cancel()
    Ctx.shutdown_timer = threading.Timer(10, lambda: subprocess.run(["sudo", "-n", "systemctl", action]))
    Ctx.shutdown_timer.start()
    return f"{verb} in 10 seconds. Say hey Jarvis, cancel, to stop."


@intent(r"^(?:cancel|never ?mind|nothing|forget it|no|stop listening)$")
def cancel(m, text):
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


@intent(r"weather", r"temperature outside", r"(?:is it|will it|going to) (?:rain|snow)", r"forecast")
def weather(m, text):
    lat, lon = setting("WEATHER_LAT"), setting("WEATHER_LON")
    if not (lat and lon):
        return "Weather isn't set up. Add your location to the config file."
    if not online():
        return "I need an internet connection for the weather."
    imperial = setting("UNITS").lower() == "imperial"
    url = ("https://api.open-meteo.com/v1/forecast?latitude=%s&longitude=%s&current=temperature_2m,weather_code"
           "&daily=temperature_2m_max,temperature_2m_min,precipitation_probability_max&forecast_days=1&timezone=auto%s"
           % (lat, lon, "&temperature_unit=fahrenheit" if imperial else ""))
    d = try_json(url, timeout=8)
    if not d:
        return "I couldn't get the weather right now."
    cur, day = d["current"], d["daily"]
    return (f"It's {round(cur['temperature_2m'])} degrees and {WEATHER.get(cur['weather_code'], 'unsettled')}. "
            f"Today, high {round(day['temperature_2m_max'][0])}, low {round(day['temperature_2m_min'][0])}, "
            f"with a {day['precipitation_probability_max'][0]} percent chance of rain.")


@intent(r"^(?:help|what can you do|what do you do|what can i say)")
def help_(m, text):
    return ("You can say: play a song, artist or album; pause; next; volume up; set volume to 50; "
            "what time is it; set a timer for 5 minutes; system status; what's the weather; "
            "or ask me a question.")


# ---------------------------------------------------------------- plumbing
FILLER = re.compile(r"^(?:(?:hey |ok |okay )?jarvis[, ]*|please |can you |could you |would you |will you |"
                    r"i want to |i'd like to |let's |go ahead and )+")


def normalize(text):
    t = text.lower().strip()
    t = re.sub(r"[^a-z0-9' -]+", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    t = FILLER.sub("", t)
    return re.sub(r" please$", "", t).strip()


def handle(text, do_speak=True):
    t = normalize(text)
    if not t:
        return {"intent": "empty", "reply": ""}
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
            if reply is None:
                continue
            if do_speak and reply:
                speak(reply, wait=True)
            return {"intent": fn.__name__, "reply": reply}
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
    with lock:
        result = handle(text, req.body.get("speak", True))
        resume_if_paused()
    log.info("%r -> %s: %r", text, result["intent"], result["reply"])
    history.appendleft({"time": time.time(), "text": text, **result, "source": req.body.get("source", "web")})
    return result


@api.get("/state")
def state(req):
    try:
        playing = {"playing": player.is_playing(), "title": Ctx.queue_titles.get(player.current_path() or "")}
    except player.PlayerError:
        playing = {"playing": False, "title": None}
    return {"history": list(history), "music": playing, "jellyfin_ready": jf.ready(),
            "timers": [{"label": l, "left_s": int(e - time.time())} for e, l, _ in Ctx.timers],
            "llm": {"mode": llm.mode(), "local_model": setting("LOCAL_LLM_MODEL"),
                    "cloud": bool(setting("CLOUD_LLM_API_KEY"))}}


def main():
    log.info("ready")
    api.serve(setting("BRAIN_PORT"))


if __name__ == "__main__":
    main()
