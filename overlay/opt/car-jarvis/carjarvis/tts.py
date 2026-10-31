"""jarvis-tts: text-to-speech with Piper, on 127.0.0.1:TTS_PORT.

POST /speak {"text": "...", "wait": false}   queue a sentence (wait=true blocks until spoken)
POST /chime {"kind": "wake|done|error|timer|test"}
POST /stop                                   stop talking and drop the queue
GET  /health
"""
import os
import queue
import threading

from piper import PiperVoice

from . import audio
from .common import MODEL_DIR, Api, get_logger, setting

log = get_logger("tts")
api = Api()
jobs = queue.Queue()
current = [None]  # the running aplay, so /stop can cut it off
voice = None


def synth(text):
    pcm = b"".join(chunk.audio_int16_bytes for chunk in voice.synthesize(text))
    return pcm, voice.config.sample_rate


def worker():
    while True:
        kind, payload, done = jobs.get()
        audio.set_speaking(True)
        try:
            if kind == "speak":
                pcm, rate = synth(payload)
                log.info("say: %s", payload)
            else:
                pcm, rate = audio.chime(payload), 22050
            audio.play_pcm(pcm, rate, proc_holder=current)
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
    return {"ok": True, "voice": os.path.basename(voice_path()), "queued": jobs.qsize()}


def voice_path():
    return os.path.join(MODEL_DIR, "piper", "voice.onnx")


def main():
    global voice
    log.info("loading %s", voice_path())
    voice = PiperVoice.load(voice_path())
    synth("Ready.")  # warm up so the first real reply is quick
    threading.Thread(target=worker, daemon=True).start()
    log.info("ready")
    api.serve(setting("TTS_PORT"))


if __name__ == "__main__":
    main()
