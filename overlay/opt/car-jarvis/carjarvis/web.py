"""jarvis-web: the status and test page, on port WEB_PORT (80) on every network.

Shows which services are up, the mic level, what was heard and answered;
tests the speaker and mic; sends test commands; pairs Bluetooth.
Set WEB_PASSWORD in the config to require a login (user name: jarvis).
"""
import base64
import os
import re
import subprocess

import numpy as np

from . import audio, stt, system
from .common import (APP_DIR, RUN_DIR, STATE_DIR, Api, get_logger, local_url, read_json, setting,
                     speak, try_json)

log = get_logger("web")
api = Api()
BT_FILE = os.path.join(STATE_DIR, "bt_device")
MAC = re.compile(r"^([0-9A-F]{2}:){5}[0-9A-F]{2}$")


def check_auth(req):
    pw = setting("WEB_PASSWORD")
    if not pw:
        return True
    want = "Basic " + base64.b64encode(f"jarvis:{pw}".encode()).decode()
    if req.headers.get("Authorization") == want:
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


@api.get("/api/car")
def car(req):
    """Live car data and trips for the dashboard (from jarvis-obd)."""
    st = try_json(local_url("OBD_PORT", "/state"), timeout=3) or {"status": "service down", "data": {}}
    st["trips"] = (try_json(local_url("OBD_PORT", "/trips?n=5"), timeout=3) or {}).get("trips", [])
    st["music"] = (try_json(local_url("BRAIN_PORT", "/state"), timeout=3) or {}).get("music")
    listen = read_json(os.path.join(RUN_DIR, "listen.json"), {})
    st["listening"] = listen.get("state") == "listening"
    st["heard"] = listen.get("partial") or listen.get("last_text")
    return st


@api.get("/api/car/dtc")
def car_dtc(req):
    out = try_json(local_url("OBD_PORT", "/dtc"), timeout=20)
    return out if out is not None else (503, {"error": "not connected to the car"})


@api.get("/api/status")
def status(req):
    return {
        "system": system.summary(),
        "services": system.services(),
        "network": system.network(),
        "listen": read_json(os.path.join(RUN_DIR, "listen.json"), {}),
        "output": try_json(local_url("OUTPUT_PORT", "/state"), timeout=3),
        "brain": try_json(local_url("BRAIN_PORT", "/state"), timeout=5),
        "tts": try_json(local_url("TTS_PORT", "/health"), timeout=3),
        "bluetooth": {"device": bt_device(), "connected": bt_connected(bt_device())},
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
    with open(BT_FILE, "w") as f:
        f.write(mac + "\n")
    try_json(local_url("OUTPUT_PORT", "/reselect"), {})
    return {"connected": bt_connected(mac), "log": steps}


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
    api.serve(port, host="0.0.0.0", before=check_auth)


if __name__ == "__main__":
    main()
