"""jarvis-output: sends all of Car Jarvis's sound to the chosen speaker.

Everything that plays (music, speech, chimes) writes to "jarvis_out", which
mixes into an ALSA loopback card. This service copies the loopback to the
real output - a USB speaker / USB headphone adapter, or the car stereo over
Bluetooth - and applies the master volume. Because players never open the
real device, a Bluetooth drop-out or an unplugged speaker can't crash them,
and the output can switch while music plays.

API on 127.0.0.1:OUTPUT_PORT:
GET  /state
POST /volume {"level": 0-100} or {"delta": +-N}
POST /mute   {"on": true|false}
POST /reselect   re-detect the output now
"""
import glob
import os
import re
import subprocess
import threading
import time

import numpy as np

from .common import STATE_DIR, Api, get_logger, read_json, setting, write_json_atomic

RATE, CHANNELS = 48000, 2
CHUNK_BYTES = 2048 * CHANNELS * 2
OUTPUT_FILE = os.path.join(STATE_DIR, "audio-output.json")
OUTPUT_LOCK = threading.RLock()
VOLUME_FILE = os.path.join(STATE_DIR, "volume.json")
log = get_logger("output")
api = Api()


class State:
    def __init__(self):
        saved = read_json(VOLUME_FILE, {}) or {}
        self.volume = int(saved.get("volume", setting("VOLUME") or 70))
        self.muted = bool(saved.get("muted", False))
        self.target = None
        self.target_name = "none"
        self.selection = read_json(OUTPUT_FILE, {}) or {}
        self.reselect = threading.Event()

    def gain(self):
        # Squared curve: sounds more even to the ear than a straight line.
        return 0.0 if self.muted else (max(0, min(100, self.volume)) / 100.0) ** 2

    def save(self):
        try:
            write_json_atomic(VOLUME_FILE, {"volume": self.volume, "muted": self.muted})
        except OSError as e:
            log.warning("can't save volume: %s", e)


S = State()


def usb_cards(direction):
    """[(index, id, name)] of USB sound cards with playback ('p') or capture ('c')."""
    cards = []
    try:
        text = open("/proc/asound/cards").read()
    except OSError:
        return cards
    for m in re.finditer(r"^\s*(\d+)\s+\[(\S+)\s*\]:\s*(\S+)\s+-\s+(.*)$", text, re.M):
        idx, cid, driver, name = m.groups()
        if driver == "USB-Audio" and glob.glob(f"/proc/asound/card{idx}/pcm*{direction}"):
            cards.append((int(idx), cid, name.strip()))
    return cards


def mic_card():
    """The card id jarvis-audio-setup picked for the mic, from /etc/asound.conf."""
    try:
        m = re.search(r'pcm "hw:CARD=([^,"]+)', open("/etc/asound.conf").read())
    except OSError:
        return None
    return m.group(1) if m else None


def bt_connected(mac=""):
    """True when bluealsa has an A2DP output to a connected device (the car stereo)."""
    try:
        out = subprocess.run(["bluealsa-cli", "list-pcms"], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.TimeoutExpired):
        return False
    return any("a2dpsrc/sink" in line and (not mac or mac.replace(":", "_").lower() in line.lower() or mac.lower() in line.lower()) for line in out.splitlines())


def choose_target():
    """Returns (ALSA device, description) for the configured output, or (None, reason)."""
    mode = S.selection.get("mode") or setting("AUDIO_OUTPUT").strip().lower()
    if mode == "configured":
        mode = setting("AUDIO_OUTPUT").strip().lower()
    if mode.startswith("alsa:"):
        dev = setting("AUDIO_OUTPUT").strip()[5:]
        return dev, f"ALSA {dev}"
    try:
        with open(os.path.join(STATE_DIR, "bt_device")) as f:
            mac = f.read().strip().upper()
    except OSError:
        mac = setting("BT_DEVICE").strip().upper()
    if not re.fullmatch(r"(?:[0-9A-F]{2}:){5}[0-9A-F]{2}", mac):
        mac = ""
    if mode in ("bluetooth", "auto") and bt_connected(mac):
        return (f"bluealsa:DEV={mac},PROFILE=a2dp" if mac else "jarvis_bt"), "Bluetooth"
    if mode in ("usb", "auto"):
        selected = S.selection.get("usb_card", "")
        if selected:
            for idx, cid, name in usb_cards("p"):
                if cid == selected:
                    return f"plughw:CARD={cid},DEV=0", f"USB: {name}"
            # Chosen as "USB, this speaker": stay silent rather than play somewhere unexpected.
            # In Automatic it's only a preference, so a swapped speaker still plays.
            if mode == "usb":
                return None, "selected USB speaker is unplugged"
        want = setting("USB_SPEAKER").strip().lower()
        cards = usb_cards("p")
        # The named speaker if it's plugged in; otherwise any, so a swapped speaker still plays,
        # preferring one that isn't the mic's card (a USB mic often has a headphone jack too).
        named = [c for c in cards if want not in ("", "auto") and (want in c[1].lower() or want in c[2].lower())]
        mic = mic_card()
        for idx, cid, name in named or sorted(cards, key=lambda c: c[1] == mic):
            return f"plughw:CARD={cid},DEV=0", f"USB: {name}"
        return None, "no USB speaker found"
    return None, "Bluetooth not connected"


def max_hw_volume(device):
    """Turns the USB speaker's own volume to max; our volume control does the rest."""
    m = re.search(r"CARD=([^,]+)", device)
    if not m:
        return
    card = m.group(1)
    out = subprocess.run(["amixer", "-c", card, "scontrols"], capture_output=True, text=True).stdout
    for ctl in re.findall(r"'([^']+)',\d+", out):
        subprocess.run(["amixer", "-q", "-c", card, "sset", ctl, "100%", "unmute"],
                       capture_output=True)


def pump():
    """Copies loopback -> target until the target goes away or should change."""
    while True:
        target, name = choose_target()
        S.target, S.target_name = target, name
        if not target:
            S.reselect.wait(5)
            S.reselect.clear()
            continue
        log.info("output: %s (%s)", name, target)
        max_hw_volume(target)
        fmt = ["-f", "S16_LE", "-r", str(RATE), "-c", str(CHANNELS), "-t", "raw", "-q"]
        rec = subprocess.Popen(["arecord", "-D", "hw:Loopback,1,0", *fmt], stdout=subprocess.PIPE)
        play = subprocess.Popen(["aplay", "-D", target, "--buffer-time=200000", *fmt],
                                stdin=subprocess.PIPE)
        next_check = time.monotonic() + 3
        try:
            while True:
                data = rec.stdout.read(CHUNK_BYTES)
                if not data or play.poll() is not None:
                    break
                g = S.gain()
                if g != 1.0:
                    x = np.frombuffer(data, np.int16).astype(np.float32) * g
                    data = x.astype(np.int16).tobytes()
                play.stdin.write(data)
                if time.monotonic() > next_check:
                    next_check = time.monotonic() + 3
                    if S.reselect.is_set() or choose_target()[0] != target:
                        S.reselect.clear()
                        break
        except (BrokenPipeError, OSError):
            pass
        finally:
            for p in (rec, play):
                p.kill()
                p.wait()
        log.info("output %s stopped", name)
        time.sleep(1)


@api.get("/state")
def state(req):
    return {"volume": S.volume, "muted": S.muted, "output": S.target_name, "device": S.target,
            "mode": S.selection.get("mode") or setting("AUDIO_OUTPUT"), "selection": dict(S.selection)}


@api.get("/options")
def options(req):
    return {"selection": {"mode": S.selection.get("mode") or setting("AUDIO_OUTPUT"),
                          "usb_card": S.selection.get("usb_card", "")},
            "usb": [{"id": cid, "name": name} for _, cid, name in usb_cards("p")],
            "configured": setting("AUDIO_OUTPUT"), "state": state(req)}


@api.post("/select")
def select_output(req):
    mode = req.body.get("mode")
    if mode not in ("auto", "usb", "bluetooth", "configured"):
        return 400, {"error": "Choose automatic, USB, Bluetooth or configured output"}
    card = req.body.get("usb_card", "")
    if mode not in ("usb", "auto"):
        card = ""
    if not isinstance(card, str) or card and card not in [cid for _, cid, _ in usb_cards("p")]:
        return 400, {"error": "That USB speaker is no longer connected"}
    choice = {"mode": mode, "usb_card": card}
    with OUTPUT_LOCK:
        write_json_atomic(OUTPUT_FILE, choice)
        S.selection = choice
        S.reselect.set()
    return {"ok": True, "selection": choice, "state": state(req)}


@api.post("/volume")
def volume(req):
    if "level" in req.body:
        S.volume = int(req.body["level"])
    else:
        S.volume += int(req.body.get("delta", 0))
    S.volume = max(0, min(100, S.volume))
    S.muted = False
    S.save()
    return state(req)


@api.post("/mute")
def mute(req):
    S.muted = bool(req.body.get("on", True))
    S.save()
    return state(req)


@api.post("/reselect")
def reselect(req):
    S.reselect.set()
    return {"ok": True}


def main():
    threading.Thread(target=pump, daemon=True).start()
    api.serve(setting("OUTPUT_PORT"))


if __name__ == "__main__":
    main()
