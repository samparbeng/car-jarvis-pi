"""jarvis-tts: text-to-speech with Piper, on 127.0.0.1:TTS_PORT.

POST /speak {"text": "...", "wait": false}   queue a sentence (wait=true blocks until spoken)
POST /chime {"kind": "wake|done|error|timer|test"}
POST /stop                                   stop talking and drop the queue
GET  /health

The voice and speed come from Settings on the dashboard (STATE_DIR/dash.json: "voice", "pace");
VOICES lists the ones setup installs. A change is picked up before the next sentence.
"""
import os
import queue
import threading

from piper import PiperVoice
from piper.config import SynthesisConfig

from . import audio
from .common import MODEL_DIR, STATE_DIR, Api, get_logger, read_json, setting

PREFS_FILE = os.path.join(STATE_DIR, "dash.json")
VOICES = {"alan": "en_GB-alan-medium", "northern": "en_GB-northern_english_male-medium", "ryan": "en_US-ryan-high",
          "lessac": "en_US-lessac-high", "cori": "en_GB-cori-high"}
PACE = {"normal": 1.0, "faster": 0.88}

log = get_logger("tts")
api = Api()
jobs = queue.Queue()
current = [None]  # the running aplay, so /stop can cut it off
voice = None
voice_name = None


def choose_voice():
    """Loads the voice chosen in Settings when it changed (falls back to the installed default)."""
    global voice, voice_name
    prefs = read_json(PREFS_FILE, {}) or {}
    want = VOICES.get(prefs.get("voice"), "")
    path = os.path.join(MODEL_DIR, "piper", want + ".onnx") if want else voice_path()
    if not os.path.exists(path):
        path = voice_path()
    if path != voice_name:
        log.info("voice: %s", os.path.basename(path))
        voice, voice_name = PiperVoice.load(path), path
    return SynthesisConfig(length_scale=PACE.get(prefs.get("pace"), 1.0))


def chunks(text, cfg):
    for chunk in voice.synthesize(text, syn_config=cfg):
        yield chunk.audio_int16_bytes


def synth(text):
    cfg = choose_voice()
    return b"".join(chunks(text, cfg)), voice.config.sample_rate


def worker():
    while True:
        kind, payload, done = jobs.get()
        audio.set_speaking(True)
        try:
            if kind == "speak":
                cfg = choose_voice()
                log.info("say: %s", payload)
                audio.play_stream(chunks(payload, cfg), voice.config.sample_rate, proc_holder=current)
            else:
                audio.play_pcm(audio.chime(payload), 22050, proc_holder=current)
        except Exception:
            log.exception("speaking failed")
        finally:
            current[0] = None
            if jobs.empty():
                audio.set_speaking(False)
            if done:
                done.set()


def enqueue(kind, payload, wait):
    done = threading.Event() if wait else None
    jobs.put((kind, payload, done))
    if done:
        done.wait(120)


@api.post("/speak")
def speak(req):
    text = str(req.body.get("text", "")).strip()
    if not text:
        return 400, {"error": "no text"}
    enqueue("speak", text, bool(req.body.get("wait")))
    return {"ok": True}


@api.post("/chime")
def chime(req):
    enqueue("chime", str(req.body.get("kind", "wake")), bool(req.body.get("wait")))
    return {"ok": True}


@api.post("/stop")
def stop(req):
    while not jobs.empty():
        try:
            jobs.get_nowait()
        except queue.Empty:
            break
    if current[0]:
        current[0].kill()
    return {"ok": True}


@api.get("/health")
def health(req):
    return {"ok": True, "voice": os.path.basename(voice_name or voice_path()), "queued": jobs.qsize(),
            "voices": [k for k, v in VOICES.items() if os.path.exists(os.path.join(MODEL_DIR, "piper", v + ".onnx"))]}


def voice_path():
    return os.path.join(MODEL_DIR, "piper", "voice.onnx")


def main():
    global voice
    synth("Ready.")  # loads the chosen voice and warms it up, so the first real reply is quick
    threading.Thread(target=worker, daemon=True).start()
    log.info("ready")
    api.serve(setting("TTS_PORT"))


if __name__ == "__main__":
    main()
