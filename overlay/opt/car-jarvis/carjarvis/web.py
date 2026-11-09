"""jarvis-web: the status and test page, on port WEB_PORT (80) on every network.

Shows which services are up, the mic level, what was heard and answered;
tests the speaker and mic; sends test commands; pairs Bluetooth.
Set WEB_PASSWORD in the config to require a login (user name: jarvis).
"""
import base64
import hmac
import json
import os
import re
import subprocess
import threading
import urllib.error
import urllib.parse

import numpy as np

from . import security, music_library, bluetooth_audio, audio, llm, memory, stt, system, youtube, history_store
from .common import (APP_DIR, RUN_DIR, STATE_DIR, Api, get_logger, http_json, local_url, read_json, setting,
                     speak, try_json, version, write_json_atomic)

log = get_logger("web")
api = Api()
BT_FILE = os.path.join(STATE_DIR, "bt_device")
MAC = re.compile(r"^([0-9A-F]{2}:){5}[0-9A-F]{2}$")


def check_auth(req):
    if not security.request_allowed(req):
        return False
    pw = setting("WEB_PASSWORD")
    if not pw:
        return True
    want = "Basic " + base64.b64encode(f"jarvis:{pw}".encode()).decode()
    if hmac.compare_digest(req.headers.get("Authorization", "").encode("utf-8"), want.encode("utf-8")):
        return True
    req.send(401, {"error": "login needed"}, extra={"WWW-Authenticate": 'Basic realm="Car Jarvis"'})
    return False


def page(name):
    def handler(req):
        with open(os.path.join(APP_DIR, "web", name), "rb") as f:
            req.send(200, f.read(), "text/html; charset=utf-8")
    return handler


api.get("/")(page("index.html"))
api.get("/dash")(page("dash.html"))  # the tablet dashboard


TYPES = {".html": "text/html; charset=utf-8", ".txt": "text/plain; charset=utf-8", ".svg": "image/svg+xml", ".js": "text/javascript", ".css": "text/css", ".json": "application/json", ".pbf": "application/x-protobuf",
         ".png": "image/png", ".pmtiles": "application/octet-stream", ".woff2": "font/woff2"}


def send_file(req, root, rest):
    """Serves a file, with Range requests: the map reads small pieces of one big file."""
    root = os.path.realpath(root)
    path = os.path.realpath(os.path.join(root, rest))
    if not path.startswith(root + os.sep) or not os.path.isfile(path):
        return req.send(404, {"error": "not found"})
    size = os.path.getsize(path)
    start, end, code = 0, size - 1, 200
    m = re.fullmatch(r"bytes=(\d+)-(\d*)", req.headers.get("Range") or "")
    if m:
        start, code = int(m.group(1)), 206
        end = min(int(m.group(2)) if m.group(2) else size - 1, size - 1)
        if start > end:
            req.send_response(416)
            req.send_header("Content-Range", f"bytes */{size}")
            req.end_headers()
            return None
    req.send_response(code)
    req.send_header("Content-Type", TYPES.get(os.path.splitext(path)[1], "application/octet-stream"))
    req.send_header("Content-Length", str(end - start + 1))
    req.send_header("Accept-Ranges", "bytes")
    req.send_header("Cache-Control", "public, max-age=86400")
    if code == 206:
        req.send_header("Content-Range", f"bytes {start}-{end}/{size}")
    req.end_headers()
    with open(path, "rb") as f:
        f.seek(start)
        left = end - start + 1
        while left:
            chunk = f.read(min(left, 262144))
            if not chunk:
                break
            try:
                req.wfile.write(chunk)
            except (BrokenPipeError, ConnectionResetError):  # the map cancels pieces it no longer needs
                return None
            left -= len(chunk)
    return None


@api.files("/vendor/")
def vendor(req, rest):
    return send_file(req, os.path.join(APP_DIR, "web", "vendor"), rest)


@api.files("/nav-data/")
def nav_data(req, rest):
    # Only the map and its fonts and icons; the rest of the folder stays private.
    if ".." in rest.split("/") or (rest != "map.pmtiles" and not rest.startswith("assets/")):
        return req.send(404, {"error": "not found"})
    return send_file(req, setting("NAV_DATA"), rest)


def nav(path, data=None, timeout=20):
    try:
        return http_json(local_url("NAV_PORT", path), data, timeout=timeout)
    except urllib.error.HTTPError as e:
        return e.code, try_loads(e.read())
    except (OSError, ValueError):
        return 503, {"error": "the navigation service isn't running"}


def try_loads(raw):
    try:
        return json.loads(raw)
    except ValueError:
        return {"error": "navigation failed"}


@api.get("/api/nav/state")
def nav_state(req):
    return nav("/state", timeout=3)


@api.get("/api/nav/route")
def nav_route(req):
    return nav("/route", timeout=5)


@api.post("/api/nav/preview")
def nav_preview(req):
    return nav("/preview", req.body, timeout=30)


@api.post("/api/nav/start")
def nav_start(req):
    out = nav("/start", req.body, timeout=30)
    if isinstance(out, dict) and out.get("ok"):
        speak(f"Heading to {req.body.get('name') or 'your destination'}. {out['distance']}, about {out['duration']}.")
    return out


@api.post("/api/nav/stop")
def nav_stop(req):
    return nav("/stop", {}, timeout=5)


PREFS_LOCK = threading.Lock()
PREFS_FILE = os.path.join(STATE_DIR, "dash.json")
PREFS = {"layout": ("auto", "drive", "park"), "appearance": ("manual", "auto"), "homeFocus": ("vehicle", "music", "map"), "density": ("comfortable", "compact"), "history": ("on", "off"), "theme": ("graphite", "midnight", "canyon", "daylight", "glass", "obsidian", "cockpit"), "home": ("art", "map"), "clock": ("12", "24"), "online": ("on", "off"),
         "greeting": ("on", "off"), "memory": ("on", "off"), "ai": ("smart", "fast"),
         "voice": ("alan", "northern", "ryan", "lessac", "cori"), "pace": ("normal", "faster")}


@api.get("/api/prefs")
def get_prefs(req):
    saved = read_json(PREFS_FILE, {}) or {}
    return {k: saved[k] if saved.get(k) in allowed else allowed[0] for k, allowed in PREFS.items()}


@api.post("/api/prefs")
def set_prefs(req):
    with PREFS_LOCK:
        saved = read_json(PREFS_FILE, {}) or {}
        for k, v in req.body.items():
            if v not in PREFS.get(k, ()):
                return 400, {"error": f"bad setting {k}"}
            saved[k] = v
        write_json_atomic(PREFS_FILE, saved)
        return saved


@api.get("/api/memory")
def get_memory(req):
    return memory.summary()


@api.post("/api/memory/forget")
def forget_memory(req):
    kind, item = str(req.body.get("kind", "")), req.body.get("id")
    if kind == "everything":
        memory.forget_everything()
    elif kind == "name":
        memory.put("name", "")
    elif not memory.forget(kind, item):
        return 400, {"error": "unknown kind"}
    return memory.summary()


@api.get("/api/ai")
def ai_state(req):
    st = (try_json(local_url("BRAIN_PORT", "/state"), timeout=5) or {}).get("llm") or {}
    return {**st, "models": llm.installed_models()}


@api.post("/api/voice/try")
def voice_try(req):
    """Says a sentence in the voice just chosen in Settings."""
    try_json(local_url("TTS_PORT", "/speak"), {"text": "Hello, I'm Jarvis. This is how I'll sound."}, timeout=10)
    return {"ok": True}


@api.post("/api/ai/key")
def ai_key(req):
    """Saves (or with an empty key, removes) the Claude API key typed in Settings. The key never comes back out."""
    key = str(req.body.get("key", "")).strip()
    if key and not re.fullmatch(r"sk-[A-Za-z0-9_\-]{20,200}", key):
        return 400, {"error": "that doesn't look like an API key (they start with sk-)"}
    llm.save_cloud_key(key)
    return {"cloud": bool(llm.cloud_key())}


@api.get("/api/commands")
def commands(req):
    return try_json(local_url("BRAIN_PORT", "/commands"), timeout=5) or {"groups": []}


@api.get("/api/search")
def unified_search(req):
    """Places and music together, for the Search screen."""
    q = urllib.parse.quote(req.query.get("q", "").strip())
    if not q:
        return {"places": [], "music": []}
    places = try_json(local_url("NAV_PORT", f"/search?q={q}"), timeout=6) or {}
    music = try_json(local_url("BRAIN_PORT", f"/music/search?q={q}"), timeout=6) or {}
    return {"places": places.get("results", []), "music": music.get("results", [])}


@api.get("/api/youtube/search")
def youtube_search(req):
    q = urllib.parse.quote(req.query.get("q", "").strip())
    return try_json(local_url("BRAIN_PORT", f"/youtube/search?q={q}"), timeout=60) or {"results": [], "error": "the assistant service isn't running"}


@api.get("/api/youtube/list")
def youtube_list(req):
    what = urllib.parse.quote(req.query.get("what", ""), safe="")
    return try_json(local_url("BRAIN_PORT", f"/youtube/list?what={what}"), timeout=60) or {"results": [], "error": "the assistant service isn't running"}


@api.post("/api/youtube/play")
def youtube_play(req):
    return try_json(local_url("BRAIN_PORT", "/youtube/play"), req.body, timeout=30) or {"error": "the assistant service isn't running"}


@api.get("/api/youtube/account")
def youtube_account(req):
    return youtube.account()


@api.post("/api/youtube/signin")
def youtube_signin(req):
    action = "signout" if req.body.get("signout") else "signin"
    try:
        youtube.request_signin(action)
    except OSError as e:
        return 500, {"error": f"couldn't ask the Pi's desktop: {e}"}
    return youtube.account()


music_library_view = music_library.Library()


@api.get("/api/music/library")
def music_library_browse(req):
    try:
        return music_library_view.browse(req.query)
    except ValueError as e:
        return 400, {"error": str(e)}
    except Exception:
        return 503, {"error": "Cannot reach the Jellyfin music library. Check that Jellyfin is running."}


@api.get("/api/music/now")
def music_library_now(req):
    try:
        return music_library_view.now()
    except Exception:
        return {"item": None}


@api.get("/api/music/queue")
def music_queue(req):
    try:
        return music_library_view.queue(req.query.get("start"))
    except ValueError as e:
        return 400, {"error": str(e)}
    except Exception:
        return 503, {"error": "The music queue is unavailable. Check the player and Jellyfin."}


@api.post("/api/music/seek")
def music_seek(req):
    try:
        return music_library_view.seek(req.body.get("seconds"))
    except ValueError as e:
        return 400, {"error": str(e)}
    except Exception:
        return 503, {"error": "The player could not seek. Try again."}


@api.post("/api/music/queue/play")
def music_queue_play(req):
    try:
        return music_library_view.jump(req.body.get("entry_id"))
    except ValueError as e:
        return 409, {"error": str(e)}
    except Exception:
        return 503, {"error": "The player could not change tracks. Try again."}


@api.get("/api/music/art")
def music_library_art(req):
    try:
        data, content_type = music_library_view.artwork(req.query.get("id", ""))
        req.send(200, data, content_type)
    except Exception:
        req.send(404, b"", "text/plain")


@api.post("/api/music/play")
def music_play(req):
    if req.body.get("type") not in ("Audio", "MusicAlbum", "MusicArtist", "Playlist") or not music_library.ID.fullmatch(str(req.body.get("id", ""))):
        return 400, {"error": "Choose a valid library artist, album, playlist or song"}
    try:
        return http_json(local_url("BRAIN_PORT", "/music/play"), req.body, timeout=30)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read())
        except ValueError:
            return e.code, {"error": "Could not play this selection"}
    except OSError:
        return 503, {"error": "The music player is unavailable"}


@api.get("/api/car")
def car(req):
    """Live car data and trips for the dashboard (from jarvis-obd)."""
    st = try_json(local_url("OBD_PORT", "/state"), timeout=3) or {"status": "service down", "data": {}}
    st["trips"] = (try_json(local_url("OBD_PORT", "/trips?n=5"), timeout=3) or {}).get("trips", [])
    brain = try_json(local_url("BRAIN_PORT", "/state"), timeout=3) or {}
    st["music"], st["screen"] = brain.get("music"), brain.get("screen")
    # When the dashboard page changes on the Pi, open dashboards reload themselves.
    st["page"] = int(os.path.getmtime(os.path.join(APP_DIR, "web", "dash.html")))
    listen = read_json(os.path.join(RUN_DIR, "listen.json"), {})
    st["listening"] = listen.get("state") == "listening"
    st["heard"] = listen.get("partial") or listen.get("last_text")
    return st


@api.get("/api/car/dtc")
def car_dtc(req):
    out = try_json(local_url("OBD_PORT", "/dtc"), timeout=20)
    if out is not None:
        try:
            history_store.Store(STATE_DIR).event("codes", "Fault-code scan", out)
        except Exception:
            log.warning("could not record fault-code history", exc_info=True)
    return out if out is not None else (503, {"error": "not connected to the car"})


@api.get("/api/history")
def vehicle_history(req):
    raw = req.query.get("trip")
    try:
        trip_id = int(raw) if raw is not None else None
        if trip_id is not None and trip_id < 1:
            return 400, {"error": "invalid trip"}
    except ValueError:
        return 400, {"error": "invalid trip"}
    try:
        result = history_store.Store(STATE_DIR).overview(trip_id)
    except KeyError:
        return 404, {"error": "trip not found"}
    arrival = result.get("arrival")
    result["arrival_notes"] = []
    if arrival:
        words = {w for w in re.findall(r"[a-z]+", arrival["title"].lower()) if len(w) > 3}
        result["arrival_notes"] = [f["text"] for f in memory.facts() if words.intersection(re.findall(r"[a-z]+",f["text"].lower()))][:3]
    result["engine"] = {"name": "SKYACTIV-G 2.5 naturally aspirated", "redline_rpm": 6500}
    return result


@api.get("/api/health")
def dashboard_health(req):
    # Fast local reachability probe. No model, Bluetooth or internet calls.
    return {"ok": True, "version": version()}


@api.get("/api/security")
def security_status(req):
    return {"authentication": "password" if setting("WEB_PASSWORD") else "trusted-network",
            "cross_site_protection": True, "host_validation": True, "max_json_bytes": 65536,
            "https": False, "message": "Password-free mode permits anyone who can reach this Pi to use the dashboard. Keep it on trusted Wi-Fi/hotspot." if not setting("WEB_PASSWORD") else "Dashboard password is enabled. HTTP is not encrypted; use a trusted network."}


@api.get("/api/status")
def status(req):
    return {
        "system": system.summary(),
        "version": version(),
        "services": system.services(),
        "network": system.network(),
        "listen": read_json(os.path.join(RUN_DIR, "listen.json"), {}),
        "output": try_json(local_url("OUTPUT_PORT", "/state"), timeout=3),
        "brain": try_json(local_url("BRAIN_PORT", "/state"), timeout=5),
        "tts": try_json(local_url("TTS_PORT", "/health"), timeout=3),
        "bluetooth": bluetooth_audio.identity(bluetooth_audio.live_devices(), bt_device()),
        "settings": {k: setting(k) for k in ("WAKE_WORD", "AUDIO_OUTPUT", "USB_SPEAKER", "MIC_DEVICE", "LLM",
                                             "LOCAL_LLM_MODEL", "ASSISTANT_NAME")},
        "jellyfin_url": f"http://{req.headers.get('Host', '').split(':')[0] or 'car-jarvis.local'}:8096",
    }


@api.post("/api/command")
def command(req):
    text = str(req.body.get("text", "")).strip()
    if not text:
        return 400, {"error": "type a command"}
    out = try_json(local_url("BRAIN_PORT", "/command"),
                   {"text": text, "speak": bool(req.body.get("speak", True)), "source": "web"}, timeout=180)
    return out if out is not None else (503, {"error": "the assistant service isn't running"})


@api.post("/api/speaker-test")
def speaker_test(req):
    try_json(local_url("TTS_PORT", "/chime"), {"kind": "test", "wait": True}, timeout=10)
    out = speak("Speaker test. If you can hear me, the speaker works.", wait=True)
    if out is None:
        return 503, {"error": "the speech service isn't running"}
    return {"ok": True, "output": try_json(local_url("OUTPUT_PORT", "/state"), timeout=3)}


@api.post("/api/mic-test")
def mic_test(req):
    secs = max(2, min(8, int(req.body.get("seconds", 4))))
    try:
        pcm = audio.record(secs)
    except Exception as e:
        return 500, {"error": f"recording failed: {e}"}
    samples = np.frombuffer(pcm, np.int16)
    rms, peak = audio.level_db(samples)
    try:
        text = stt.transcribe(pcm)
    except OSError:
        text = None
    if req.body.get("playback", True):
        audio.play_pcm(pcm, 16000)
    verdict = ("silent: check the mic is plugged in and not muted" if peak < -50 else
               "very quiet: move the mic closer or raise its gain" if peak < -30 else
               "clipping: lower the mic gain" if peak > -0.5 else "good")
    return {"seconds": secs, "rms_db": rms, "peak_db": peak, "text": text, "verdict": verdict}


@api.post("/api/volume")
def volume(req):
    out = try_json(local_url("OUTPUT_PORT", "/volume"), {"level": int(req.body.get("level", 70))})
    return out if out is not None else (503, {"error": "audio output service isn't running"})


@api.post("/api/restart")
def restart(req):
    name = str(req.body.get("service", ""))
    if name not in system.SERVICES:
        return 400, {"error": "unknown service"}
    r = subprocess.run(["sudo", "-n", "systemctl", "restart", name], capture_output=True, text=True, timeout=60)
    return {"ok": r.returncode == 0, "error": r.stderr.strip()}


@api.get("/api/logs")
def logs(req):
    name = req.query.get("service", "")
    if name not in system.SERVICES:
        return 400, {"error": "unknown service"}
    return {"log": system.run("journalctl", "-u", name, "-n", "80", "--no-pager", "-o", "short-iso", timeout=15)}


# Output selection is saved by jarvis-output, separately from mic/system config.
@api.get("/api/audio/outputs")
def audio_outputs(req):
    out = try_json(local_url("OUTPUT_PORT", "/options"), timeout=5)
    if out is None:
        return 503, {"error": "Audio output service is unavailable"}
    out["bluetooth"] = bluetooth_audio.identity(bluetooth_audio.live_devices(), bt_device(), out.get("state", {}).get("device") or "")
    return out


@api.post("/api/audio/output")
def audio_output(req):
    try:
        return http_json(local_url("OUTPUT_PORT", "/select"), req.body, timeout=5)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read())
        except ValueError:
            return e.code, {"error": "Could not change the audio output"}
    except (OSError, ValueError):
        return 503, {"error": "Audio output service is unavailable"}


def remember_audio_device(mac):
    temp = BT_FILE + ".new"
    with open(temp, "w") as f:
        f.write(mac + "\n")
    os.replace(temp, BT_FILE)
    try_json(local_url("OUTPUT_PORT", "/reselect"), {})


audio_pairing = bluetooth_audio.Pairing(remember_audio_device)


@api.get("/api/audio/bluetooth")
def audio_bluetooth(req):
    result = audio_pairing.state()
    live = bluetooth_audio.identity(bluetooth_audio.live_devices(), bt_device())
    known = {d["mac"]: dict(d, connected=False) for d in result.get("devices", [])}
    for device in live["devices"]:
        known[device["mac"]] = device
    result["devices"] = list(known.values())
    result["live_available"] = live["available"]
    return result


@api.post("/api/audio/bluetooth")
def audio_bluetooth_action(req):
    action = req.body.get("action")
    try:
        if action == "answer":
            if not isinstance(req.body.get("accept"), bool):
                raise ValueError("Accept must be true or false")
            audio_pairing.answer(req.body.get("id"), req.body["accept"], str(req.body.get("value", "")))
            return audio_pairing.state()
        return audio_pairing.start(action, req.body.get("mac", ""))
    except ValueError as e:
        return 400, {"error": str(e)}
    except RuntimeError as e:
        return 409, {"error": str(e)}


# ---------------------------------------------------------------- bluetooth
def bt_device():
    try:
        mac = open(BT_FILE).read().strip().upper()
    except OSError:
        mac = setting("BT_DEVICE").strip().upper()
    return mac if MAC.match(mac) else ""


def bt_connected(mac):
    return bool(mac) and "Connected: yes" in system.run("bluetoothctl", "info", mac, timeout=5)


@api.post("/api/bt/scan")
def bt_scan(req):
    system.run("bluetoothctl", "power", "on", timeout=5)
    system.run("bluetoothctl", "--timeout", "12", "scan", "on", timeout=20)
    devices = []
    for line in system.run("bluetoothctl", "devices", timeout=5).splitlines():
        m = re.match(r"Device (\S+) (.*)", line)
        if m:
            devices.append({"mac": m.group(1), "name": m.group(2)})
    return {"devices": devices}


@api.post("/api/bt/connect")
def bt_connect(req):
    mac = str(req.body.get("mac", "")).upper()
    if not MAC.match(mac):
        return 400, {"error": "bad address"}
    steps = []
    for args in (["--agent", "NoInputNoOutput", "--timeout", "25", "pair", mac], ["trust", mac],
                 ["--timeout", "15", "connect", mac]):
        steps.append(system.run("bluetoothctl", *args, timeout=40).strip()[-300:])
    connected = bt_connected(mac)
    if connected:
        remember_audio_device(mac)
    return {"connected": connected, "log": steps}


@api.post("/api/bt/forget")
def bt_forget(req):
    mac = bt_device()
    if mac:
        system.run("bluetoothctl", "remove", mac, timeout=10)
    try:
        os.unlink(BT_FILE)
    except OSError:
        pass
    return {"ok": True}


def main():
    port = setting("WEB_PORT")
    log.info("status page on port %s", port)
    api.serve(port, host="0.0.0.0", before=check_auth, strict=True)


if __name__ == "__main__":
    main()
