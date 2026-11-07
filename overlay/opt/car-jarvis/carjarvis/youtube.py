"""YouTube through yt-dlp: search, channels, mixes, and (with the driver's cookies) subscriptions,
playlists, Watch later and liked videos.

yt-dlp lives in its own venv (YTDLP_DIR), updated weekly by jarvis-ytdlp-update.timer, because
YouTube changes often and an old yt-dlp stops working. It uses Deno (same venv) for YouTube's scripts.

Signing in: Settings on the dashboard opens Google's sign-in in a browser on the Pi's desktop
(jarvis-youtube-signin), which leaves the account's cookies in YT_DIR/cookies.txt; or
install-youtube-cookies.ps1 copies a cookies.txt exported from a PC. Without them, search,
channels and mixes still work.
Long videos (podcasts) remember where they stopped: STATE_DIR/youtube-positions.json.

The player streams audio from a relay on 127.0.0.1:YT_RELAY_PORT (/yt/<video id>): YouTube's servers
refuse mpv's own connections (403) but accept Python's, so the relay fetches the audio here, in
10 MB pieces the way yt-dlp does, and passes byte ranges through so seeking works.
"""
import json
import os
import re
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .common import STATE_DIR, get_logger, read_json, setting, write_json_atomic

log = get_logger("youtube")
YT_DIR = os.path.join(STATE_DIR, "youtube")
COOKIES = os.path.join(YT_DIR, "cookies.txt")
SIGNIN_STATUS = os.path.join(YT_DIR, "status.json")
POSITIONS = os.path.join(STATE_DIR, "youtube-positions.json")
LONG_S = 15 * 60          # videos this long resume where they stopped
FEEDS = {"subscriptions": ":ytsubs", "watch later": ":ytwatchlater", "liked": "https://www.youtube.com/playlist?list=LL",
         "recommended": ":ytrec"}
ID_RE = re.compile(r"(?:v=|youtu\.be/|shorts/|/yt/)([\w-]{11})")
CHUNK = 10 * 1024 * 1024


class YouTubeError(Exception):
    pass


def bin_dir():
    return os.path.join(setting("YTDLP_DIR"), "bin")


def ready():
    return os.path.exists(os.path.join(bin_dir(), "yt-dlp"))


def has_cookies():
    return os.path.exists(COOKIES) and os.path.getsize(COOKIES) > 0


def ytdlp(args, timeout):
    if has_cookies():
        args = ["--cookies", COOKIES] + args
    env = dict(os.environ, PATH=bin_dir() + os.pathsep + os.environ.get("PATH", "/usr/bin:/bin"))
    try:
        return subprocess.run([os.path.join(bin_dir(), "yt-dlp"), "--no-warnings"] + args,
                              capture_output=True, text=True, timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        raise YouTubeError("YouTube took too long to answer")


def run(target, limit=20, timeout=40, need_cookies=False):
    """Lists the entries of a search, channel, playlist or feed (flat: no stream lookups, so it's quick)."""
    if not ready():
        raise YouTubeError("YouTube isn't installed yet")
    if need_cookies and not has_cookies():
        raise YouTubeError("that needs your YouTube account: sign in from Settings on the dashboard")
    out = ytdlp(["--flat-playlist", "-j", "--ignore-errors", "-I", f"1:{limit}", "--", target], timeout)
    entries = []
    for line in out.stdout.splitlines():
        try:
            entries.append(entry(json.loads(line)))
        except (ValueError, KeyError):
            pass
    entries = [e for e in entries if e]
    if not entries and out.returncode:
        err = (out.stderr.strip().splitlines() or ["no answer"])[-1]
        log.warning("yt-dlp %s: %s", target, err)
        raise YouTubeError("YouTube didn't answer" if "ERROR" in err else err)
    return entries


def entry(d):
    """A flat yt-dlp entry -> {kind, id, title, channel, duration, url, thumb}."""
    url, ie = d.get("url") or d.get("webpage_url") or "", d.get("ie_key") or d.get("extractor_key") or ""
    vid = d.get("id") or ""
    if ie in ("YoutubeTab",) or "/playlist?list=" in url or "/@" in url or "/channel/" in url:
        kind = "playlist" if "list=" in url else "channel"
        return {"kind": kind, "id": vid, "title": d.get("title") or d.get("channel") or "", "channel": d.get("channel") or d.get("uploader") or "",
                "duration": None, "url": url, "thumb": thumb_of(d), "count": d.get("playlist_count")}
    if len(vid) != 11:
        return None
    if d.get("live_status") in ("is_upcoming",):
        return None
    return {"kind": "video", "id": vid, "title": d.get("title") or "", "channel": d.get("channel") or d.get("uploader") or "",
            "duration": d.get("duration"), "url": watch_url(vid), "thumb": f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg"}


def thumb_of(d):
    thumbs = d.get("thumbnails") or []
    return thumbs[-1]["url"] if thumbs and thumbs[-1].get("url") else ""


def watch_url(vid):
    return f"https://www.youtube.com/watch?v={vid}"


def stream_url(vid):
    """What the player plays: the audio through the local relay."""
    return f"http://127.0.0.1:{setting('YT_RELAY_PORT')}/yt/{vid}"


def video_id(url):
    m = ID_RE.search(url or "")
    return m.group(1) if m else None


# ---------------------------------------------------------------- the account
def account():
    """Sign-in state for the dashboard. desktop: the sign-in helper is running on the Pi's desktop."""
    st = read_json(SIGNIN_STATUS, {}) or {}
    return {"signed_in": has_cookies(), "state": st.get("state") or ("signed_in" if has_cookies() else "signed_out"),
            "desktop": time.time() - (st.get("alive") or 0) < 15}


def request_signin(action):
    """Asks the desktop helper to open the sign-in browser ("signin") or to sign out ("signout")."""
    with open(os.path.join(YT_DIR, "request"), "w") as f:
        f.write(action)
    if action == "signout" and not account()["desktop"] and os.path.exists(COOKIES):
        os.remove(COOKIES)    # the helper isn't running; at least stop using the account here


# ---------------------------------------------------------------- what to play
def search(query, limit=8):
    return [e for e in run(f"ytsearch{limit}:{query}", limit) if e["kind"] == "video"]


def find_channel(name):
    url = "https://www.youtube.com/results?search_query=" + urllib.parse.quote(name) + "&sp=EgIQAg%3D%3D"   # channels only
    found = [e for e in run(url, 3) if e["kind"] == "channel"]
    return found[0] if found else None


def channel_videos(name, limit=10):
    ch = find_channel(name)
    if not ch:
        return None, []
    return ch, [e for e in run(ch["url"].rstrip("/") + "/videos", limit) if e["kind"] == "video"]


def mix(video, limit=25):
    """YouTube's endless mix ("radio") that starts with this video."""
    items = run(f"https://www.youtube.com/watch?v={video['id']}&list=RD{video['id']}", limit)
    rest = [e for e in items if e["kind"] == "video" and e["id"] != video["id"]]
    return [video] + rest


def feed(name, limit=25):
    return [e for e in run(FEEDS[name], limit, need_cookies=True) if e["kind"] == "video"]


def my_playlists():
    return [e for e in run("https://www.youtube.com/feed/playlists", 50, need_cookies=True) if e["kind"] == "playlist"]


def playlist(url, limit=50):
    return [e for e in run(url, limit) if e["kind"] == "video"]


def find_playlist(name):
    words = set(re.findall(r"\w+", name.lower()))
    best, score = None, 0
    for p in my_playlists():
        s = len(words & set(re.findall(r"\w+", p["title"].lower())))
        if s > score:
            best, score = p, s
    return best


def podcast(query):
    """The newest long video for a show: its channel's uploads if there's a channel by that name,
    else a search, preferring full episodes over clips."""
    ch, vids = channel_videos(query, 15)
    if not vids:
        vids = search(query + " podcast full episode", 10)
    long_ones = [v for v in vids if (v["duration"] or 0) >= LONG_S]
    return (long_ones or vids)[:1]


# ---------------------------------------------------------------- resume long videos
def positions():
    return read_json(POSITIONS, {}) or {}


def save_position(vid, pos, duration, title):
    saved = positions()
    if duration and pos > duration - 60:
        saved.pop(vid, None)          # finished
    elif duration and duration >= LONG_S and pos > 30:
        saved[vid] = {"pos": int(pos), "duration": int(duration), "title": title, "time": time.time()}
        saved = dict(sorted(saved.items(), key=lambda kv: -kv[1]["time"])[:30])
    else:
        return
    write_json_atomic(POSITIONS, saved)


def resume_position(vid):
    p = positions().get(vid)
    return p["pos"] if p else 0


def last_unfinished():
    saved = positions()
    if not saved:
        return None
    vid, p = max(saved.items(), key=lambda kv: kv[1]["time"])
    return {"kind": "video", "id": vid, "title": p["title"], "channel": "", "duration": p["duration"], "url": watch_url(vid),
            "thumb": f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg", "pos": p["pos"]}


# ---------------------------------------------------------------- audio relay for the player
class Relay:
    streams = {}            # video id -> {"url", "headers", "size", "mime", "until"}
    lock = threading.Lock()

    @classmethod
    def resolve(cls, vid, fresh=False):
        with cls.lock:
            s = cls.streams.get(vid)
            if s and not fresh and s["until"] > time.time():
                return s
        # A plain HTTPS audio-only format (not HLS), so it can be fetched in byte ranges.
        out = ytdlp(["-f", "bestaudio[protocol=https]/bestaudio[protocol=http]", "-j", "--", watch_url(vid)], 60)
        try:
            d = json.loads(out.stdout)
        except ValueError:
            raise YouTubeError((out.stderr.strip().splitlines() or ["no answer"])[-1])
        size = d.get("filesize") or 0
        if not size:
            m = re.search(r"[?&]clen=(\d+)", d["url"])
            size = int(m.group(1)) if m else 0
        mime = "audio/webm" if d.get("ext") == "webm" else "audio/mp4"
        s = {"url": d["url"], "headers": d.get("http_headers") or {}, "size": size, "mime": mime, "format": d.get("format_id"),
             "until": time.time() + 3 * 3600}   # the signed URL lasts about 6 hours
        with cls.lock:
            cls.streams[vid] = s
            if len(cls.streams) > 50:
                cls.streams.pop(next(iter(cls.streams)))
        return s

    @classmethod
    def fetch(cls, vid, start, end):
        """Bytes start..end (inclusive) from YouTube. A new stream address is sometimes refused (403)
        for a few seconds, so it waits and tries again, then looks the stream up afresh."""
        for attempt, wait in enumerate((0, 2, 4, 0, 3)):
            time.sleep(wait)
            s = cls.resolve(vid, fresh=attempt == 3)
            req = urllib.request.Request(f"{s['url']}&range={start}-{end}", headers=s["headers"])
            try:
                return urllib.request.urlopen(req, timeout=20)
            except urllib.error.HTTPError as e:
                if e.code != 403:
                    raise
                log.info("relay %s: refused (try %d)", vid, attempt + 1)
        raise YouTubeError("YouTube refused the audio")

    @classmethod
    def pipe(cls, vid, fmt, skip, length, out):
        """When YouTube keeps refusing the relay, yt-dlp downloads that same format itself and the
        bytes are passed on as they come (no seeking, but the song plays)."""
        env = dict(os.environ, PATH=bin_dir() + os.pathsep + os.environ.get("PATH", "/usr/bin:/bin"))
        args = [os.path.join(bin_dir(), "yt-dlp"), "--no-warnings", "-q", "-f", fmt, "-o", "-"]
        if has_cookies():
            args += ["--cookies", COOKIES]
        proc = subprocess.Popen(args + ["--", watch_url(vid)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env)
        sent = 0
        try:
            while True:
                data = proc.stdout.read(64 * 1024)
                if not data:
                    break
                if skip:
                    cut = min(skip, len(data))
                    data, skip = data[cut:], skip - cut
                data = data[:length - sent]
                out.write(data)
                sent += len(data)
                if sent >= length:
                    break
        finally:
            proc.kill()
            proc.wait()
        return sent


class RelayHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_HEAD(self):
        self.do_GET(body=False)

    def do_GET(self, body=True):
        m = re.fullmatch(r"/yt/([\w-]{11})", self.path)
        if not m:
            return self.fail(404)
        vid = m.group(1)
        try:
            s = Relay.resolve(vid)
        except (YouTubeError, OSError) as e:
            log.warning("relay %s: %s", vid, e)
            return self.fail(502)
        size = s["size"]
        start, end = 0, size - 1
        r = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", ""))
        if r:
            start = int(r.group(1) or 0)
            end = min(int(r.group(2)), size - 1) if r.group(2) else size - 1
        if start >= size:
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{size}")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(206 if r else 200)
        self.send_header("Content-Type", s["mime"])
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if r:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        if not body:
            return
        pos = start
        try:
            try:
                first = Relay.fetch(vid, pos, min(pos + CHUNK - 1, end))
            except YouTubeError:
                log.info("relay %s: playing through yt-dlp instead", vid)
                Relay.pipe(vid, s["format"], start, end - start + 1, self.wfile)
                self.close_connection = True
                return
            while pos <= end:
                piece_end = min(pos + CHUNK - 1, end)
                up, first = first or Relay.fetch(vid, pos, piece_end), None
                with up:
                    while True:
                        data = up.read(64 * 1024)
                        if not data:
                            break
                        self.wfile.write(data)
                        pos += len(data)
                if pos <= piece_end:
                    break    # YouTube sent less than asked: stop rather than loop
        except (BrokenPipeError, ConnectionResetError):
            pass         # the player seeked or stopped
        except (OSError, YouTubeError) as e:
            log.warning("relay %s at %d: %s", vid, pos, e)
            self.close_connection = True

    def fail(self, code):
        self.send_response(code)
        self.send_header("Content-Length", "0")
        self.end_headers()


def serve_relay():
    srv = ThreadingHTTPServer(("127.0.0.1", int(setting("YT_RELAY_PORT"))), RelayHandler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv
