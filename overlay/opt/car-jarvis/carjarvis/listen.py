"""jarvis-listen: reads the mic all the time, waits for the wake word, then
streams what follows to jarvis-stt and hands the text to jarvis-brain.

It writes a small status file (mic level, last wake, last words heard) that
the web page shows.
"""
import os
import subprocess
import threading
import time

import numpy as np

from . import audio, stt, wake
from .common import (MODEL_DIR, RUN_DIR, get_logger, local_url, setting, try_json,
                     write_json_atomic)

STATUS = os.path.join(RUN_DIR, "listen.json")
COMMAND_MAX_SEC = 9
log = get_logger("listen")


class Status:
    def __init__(self):
        self.d = {"mic": "starting", "level_db": -90.0, "peak_db": -90.0, "state": "idle",
                  "wake_word": setting("WAKE_WORD"), "last_wake": None, "last_text": None,
                  "partial": "", "score": 0.0}
        self.last_write = 0

    def update(self, force=False, **kw):
        self.d.update(kw)
        now = time.time()
        if force or now - self.last_write > 0.5:
            self.last_write = now
            self.d["updated"] = now
            try:
                write_json_atomic(STATUS, self.d)
            except OSError:
                pass


def make_detector():
    if setting("WAKE_WORD").lower() == "jarvis":
        from vosk import Model, SetLogLevel
        SetLogLevel(-1)
        log.info("wake word: 'jarvis' (Vosk keyword)")
        return wake.VoskKeyword(Model(os.path.join(MODEL_DIR, "vosk"))), 0.5
    log.info("wake word: 'hey jarvis' (openWakeWord)")
    return wake.HeyJarvis(os.path.join(MODEL_DIR, "openwakeword")), float(setting("WAKE_THRESHOLD"))


followup = threading.Event()   # Jarvis asked something back: listen once more without the wake word


def send_command(text, alternatives, status):
    reply = try_json(local_url("BRAIN_PORT", "/command"),
                     {"text": text, "alternatives": alternatives, "source": "voice"}, timeout=180)
    if reply is None:
        audio.play_pcm(audio.chime("error"), 22050)
    status.update(force=True, last_reply=(reply or {}).get("reply"))
    if reply and reply.get("followup"):
        followup.set()


def car_mic():
    """With CAR_MIC=yes and the car connected as a hands-free unit (HFP), records the
    command through the car's own microphone: opening it starts a short Bluetooth
    "call", so the car turns the radio down and its mic on."""
    if setting("CAR_MIC").lower() != "yes" or audio.FAKE:
        return None
    try:
        pcms = subprocess.run(["bluealsa-cli", "list-pcms"], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    if "hfpag/source" not in pcms and "hspag/source" not in pcms:
        return None
    log.info("listening through the car's microphone")
    return audio.arecord(device="jarvis_carmic")


def listen_for_command(mic, first_chunk, status, is_followup=False):
    """Streams mic audio to the STT service until it hears the end of a sentence."""
    car = car_mic()
    source = car or mic
    status.update(force=True, state="listening", partial="", last_wake=time.time())
    try:
        session = stt.Session(on_partial=lambda p: status.update(partial=p))
    except OSError:
        log.error("speech-to-text service isn't running")
        try_json(local_url("BRAIN_PORT", "/cancel"), {})
        audio.play_pcm(audio.chime("error"), 22050)
        return
    if not car and first_chunk is not None:
        session.feed(first_chunk.tobytes())
    start = time.monotonic()
    while not session.done.is_set() and time.monotonic() - start < COMMAND_MAX_SEC:
        data = source.stdout.read(wake.CHUNK * 2)
        if not data:
            break
        session.feed(data)
    if car:
        car.kill()  # ends the "call"; the car's radio comes back
    text = session.finish().strip()
    alternatives = [session.text] if session.text and session.text != text else []
    status.update(force=True, state="idle", partial="", last_text=text)
    if text:
        log.info("command: %r%s", text, f" (or {alternatives[0]!r})" if alternatives else "")
        threading.Thread(target=send_command, args=(text, alternatives, status), daemon=True).start()
    else:
        if is_followup:
            log.info("no answer to the follow-up")
        try_json(local_url("BRAIN_PORT", "/cancel"), {})


def run(detector, threshold, status):
    mic = audio.arecord()
    status.update(force=True, mic="ok")
    cooldown_until = 0.0
    try:
        while True:
            data = mic.stdout.read(wake.CHUNK * 2)
            if len(data) < wake.CHUNK * 2:
                err = mic.stderr.read().decode(errors="replace").strip() if mic.stderr else ""
                raise RuntimeError(err or "microphone stopped")
            chunk = np.frombuffer(data, np.int16)
            rms, peak = audio.level_db(chunk)
            score = detector.process(chunk)
            status.update(level_db=rms, peak_db=peak, score=round(score, 3))
            if followup.is_set() and not audio.speaking():
                # Jarvis just asked something: listen for the answer once, no wake word needed.
                followup.clear()
                log.info("listening for an answer")
                threading.Thread(target=try_json, args=(local_url("BRAIN_PORT", "/wake"), {}),
                                 kwargs={"timeout": 5}, daemon=True).start()
                listen_for_command(mic, None, status, is_followup=True)
                detector.reset()
                cooldown_until = time.monotonic() + 1.0
                continue
            if score < threshold or time.monotonic() < cooldown_until or audio.speaking():
                continue
            log.info("wake word (score %.2f)", score)
            # Tell the brain first: it pauses music and plays the chime.
            threading.Thread(target=try_json, args=(local_url("BRAIN_PORT", "/wake"), {}),
                             kwargs={"timeout": 5}, daemon=True).start()
            listen_for_command(mic, chunk, status)
            detector.reset()
            cooldown_until = time.monotonic() + 1.0
    finally:
        mic.kill()


def main():
    status = Status()
    detector, threshold = make_detector()
    log.info("listening (threshold %.2f)", threshold)
    while True:
        try:
            run(detector, threshold, status)
        except Exception as e:  # mic unplugged or not there yet: retry
            log.warning("mic problem: %s (retrying in 5 s)", e)
            status.update(force=True, mic=f"error: {e}", level_db=-90.0, peak_db=-90.0)
            time.sleep(5)
            if audio.FAKE:
                return


if __name__ == "__main__":
    main()
