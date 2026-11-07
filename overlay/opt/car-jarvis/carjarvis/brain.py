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
from .common import RUN_DIR, Api, get_logger, http_json, local_url, online, setting, speak, try_json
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
    yt_items = {}             # watch URL -> YouTube entry, for what's queued
    watching = False          # the video is showing on the dashboard; the player is paused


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


@intent(r"^(?:yes|yeah|yep|sure|ok|okay|please do|do it|let's go|go ahead|sounds good)$")
def accept_suggestion(m, text):
    if not Ctx.suggestion or time.time() - Ctx.suggestion[0] > 300:
        return None
    place = Ctx.suggestion[1]
    Ctx.suggestion = None
    out = nav_start(place)
    if "error" in out:
        return out["error"][:1].upper() + out["error"][1:] + "."
    return f"Heading to {place['name']}. {out['distance']}, about {out['duration']}."


# ---------------------------------------------------------------- YouTube
# Before the music intents, so "play X on YouTube" isn't looked for in the music library.
def queue_videos(videos, start=0):
    urls = [youtube.stream_url(v["id"]) for v in videos]
    Ctx.queue_titles = {u: v["title"] + (f" from {v['channel']}" if v.get("channel") else "") for u, v in zip(urls, videos)}
    Ctx.yt_items = dict(zip(urls, videos))
    player.play(urls, None, start)
    Ctx.paused_for_wake = Ctx.watching = False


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


@api.post("/youtube/watch")
def yt_watch(req):
    """The dashboard shows the video (parked): pause the sound here and say where it was."""
    v = current_video()
    if not v:
        return {"error": "no YouTube video is playing"}
    pos = player.get("time-pos") or 0
    player.set_("pause", True)
    Ctx.watching = True
    return {"id": v["id"], "pos": pos, "title": v["title"]}


@api.post("/youtube/unwatch")
def yt_unwatch(req):
    """The video closed (or the car moved): carry on with the sound from where the picture got to."""
    if Ctx.watching:
        Ctx.watching = False
        try:
            player.seek(float(req.body.get("pos") or 0))
        except (player.PlayerError, ValueError):
            pass
        player.set_("pause", False)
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
    return try_json(local_url("NAV_PORT", path), data, timeout=30)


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


@intent(r"^(?:navigate|directions|drive|route me|take me|get me|bring me|go)(?: me)? to (.+)$", r"^navigate (.+)$", r"^how (?:do|can) i get to (.+)$")
def navigate_to(m, text):
    where = m.group(1).strip()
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


def schedule_power(action, verb):
    if Ctx.shutdown_timer:
        Ctx.shutdown_timer.cancel()
    Ctx.shutdown_timer = threading.Timer(10, lambda: subprocess.run(["sudo", "-n", "systemctl", action]))
    Ctx.shutdown_timer.start()
    return f"{verb} in 10 seconds. Say hey Jarvis, cancel, to stop."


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
    return ("You can say: play a song, artist or album; pause; next; volume up; set volume to 50; "
            "what's my coolant temperature; check engine codes; how much gas is left; how's my fuel economy; "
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
    Ctx.do_speak = do_speak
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
    with lock:
        result = handle(text, req.body.get("speak", True))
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
                                  "duration": player.get("duration"), "watching": Ctx.watching}
    except player.PlayerError:
        playing = {"playing": False, "title": None}
    return {"history": list(history), "music": playing, "jellyfin_ready": jf.ready(),
            "timers": [{"label": l, "left_s": int(e - time.time())} for e, l, _ in Ctx.timers],
            "llm": {"mode": llm.mode(), "local_model": setting("LOCAL_LLM_MODEL"),
                    "cloud": bool(setting("CLOUD_LLM_API_KEY"))}}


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
    log.info("ready")
    api.serve(setting("BRAIN_PORT"))


if __name__ == "__main__":
    main()
