"""jarvis-stt: speech-to-text with Vosk and Whisper, served on a Unix socket.

Protocol: the client sends one JSON line ({"rate": 16000}) and then raw 16-bit
mono PCM. The server answers with JSON lines: {"partial": "..."} while
listening and one {"text": "...", "whisper": "...", "final": true} when the
speaker stops, after NO_SPEECH_SEC of silence, after MAX_SEC, or when the
client closes its sending side.

Vosk streams (partial words while you talk, and when the sentence ends). Then
Whisper (faster-whisper, tiny.en, MODEL_DIR/whisper) transcribes the whole
recording, which is much more accurate; the brain uses whichever of the two
matches a command. Without the Whisper model, it's Vosk alone.
"""
import json
import os
import socket
import threading
import time

import numpy as np
from vosk import KaldiRecognizer, Model, SetLogLevel

from .common import MODEL_DIR, RUN_DIR, get_logger

SOCK = os.path.join(RUN_DIR, "stt.sock")
NO_SPEECH_SEC = 5
MAX_SEC = 10
SPEECH_DB = -42        # louder than this (RMS, dBFS) counts as someone talking
# Words Whisper should expect in the car; it spells them right more often when primed.
PROMPT = ("Hey Jarvis. Play Bob Marley on YouTube. Navigate to Independence Hall. What's my coolant temperature? "
          "Open settings, Jellyfin, podcast, subscriptions, playlist, theme.")
log = get_logger("stt")
whisper = None
whisper_lock = threading.Lock()


def load_whisper():
    global whisper
    path = os.path.join(MODEL_DIR, "whisper")
    if not os.path.exists(os.path.join(path, "model.bin")):
        log.info("no Whisper model in %s: Vosk only", path)
        return
    try:
        from faster_whisper import WhisperModel
        whisper = WhisperModel(path, device="cpu", compute_type="int8", cpu_threads=4)
        log.info("Whisper ready")
    except Exception as e:
        log.warning("Whisper unavailable: %s", e)


def whisper_text(pcm, rate):
    if whisper is None or len(pcm) < rate * 2 * 0.4:
        return ""
    audio = np.frombuffer(pcm, np.int16).astype(np.float32) / 32768
    if rate != 16000:
        audio = np.interp(np.arange(0, len(audio), rate / 16000), np.arange(len(audio)), audio).astype(np.float32)
    t = time.time()
    with whisper_lock:   # one at a time: the Pi has four cores and they all go to it
        segs, _ = whisper.transcribe(audio, language="en", beam_size=1, initial_prompt=PROMPT, without_timestamps=True,
                                     condition_on_previous_text=False, vad_filter=False)
        text = " ".join(s.text for s in segs).strip()
    log.info("whisper (%.1fs): %r", time.time() - t, text)
    # Whisper makes up words in silence ("Thank you.", "you"); a single short word on its own isn't a command.
    return "" if text.lower().strip(" .!?") in ("", "you", "thank you", "thanks for watching", "bye") else text


def handle(conn, model):
    reader = conn.makefile("rb")
    send = lambda obj: conn.sendall((json.dumps(obj) + "\n").encode())  # noqa: E731
    try:
        rate = int(json.loads(reader.readline() or b"{}").get("rate", 16000))
        rec = KaldiRecognizer(model, rate)
        total, last_partial, pcm, loud = 0, "", bytearray(), 0.0
        while True:
            data = reader.read1(8000)
            if not data:
                text = json.loads(rec.FinalResult()).get("text", "")
                break
            pcm += data
            total += len(data)
            seconds = total / (rate * 2)
            chunk = np.frombuffer(data[:len(data) // 2 * 2], np.int16).astype(np.float32)
            if chunk.size and 20 * np.log10(np.sqrt(np.mean(chunk ** 2)) / 32768 + 1e-9) > SPEECH_DB:
                loud += chunk.size / rate
            if rec.AcceptWaveform(data):
                text = json.loads(rec.Result()).get("text", "")
                # The sentence ended: stop if there were words, or someone talked that Vosk couldn't make out
                # (Whisper will), or nobody has said anything for a while.
                if text or (loud > 0.3 and seconds > 1.0) or seconds > NO_SPEECH_SEC:
                    break
            else:
                partial = json.loads(rec.PartialResult()).get("partial", "")
                if partial != last_partial:
                    last_partial = partial
                    send({"partial": partial})
            if seconds > MAX_SEC:
                text = json.loads(rec.FinalResult()).get("text", "")
                break
        log.info("heard: %r", text)
        wtext = whisper_text(bytes(pcm), rate) if (text or loud > 0.3) else ""
        send({"text": text, "whisper": wtext, "final": True})
    except (OSError, ValueError) as e:
        log.warning("client error: %s", e)
    finally:
        conn.close()


def main():
    SetLogLevel(-1)
    path = os.path.join(MODEL_DIR, "vosk")
    log.info("loading %s", path)
    model = Model(path)
    load_whisper()
    if os.path.exists(SOCK):
        os.unlink(SOCK)
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(SOCK)
    os.chmod(SOCK, 0o660)
    srv.listen(4)
    log.info("ready on %s", SOCK)
    while True:
        conn, _ = srv.accept()
        threading.Thread(target=handle, args=(conn, model), daemon=True).start()


class Session:
    """Client side: stream audio in, read results out."""

    def __init__(self, rate=16000, on_partial=None):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.connect(SOCK)
        self.sock.sendall((json.dumps({"rate": rate}) + "\n").encode())
        self.text = None
        self.whisper = ""
        self.done = threading.Event()
        self.on_partial = on_partial
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        try:
            for line in self.sock.makefile("rb"):
                msg = json.loads(line)
                if msg.get("final"):
                    self.text = msg.get("text", "")
                    self.whisper = msg.get("whisper") or ""
                    break
                if self.on_partial:
                    self.on_partial(msg.get("partial", ""))
        except (OSError, ValueError):
            pass
        self.done.set()

    def feed(self, pcm):
        if not self.done.is_set():
            try:
                self.sock.sendall(pcm)
            except OSError:
                self.done.set()

    def finish(self, timeout=8):
        """What was said: Whisper's version when there is one, else Vosk's. Vosk's is in .text."""
        try:
            self.sock.shutdown(socket.SHUT_WR)
        except OSError:
            pass
        self.done.wait(timeout)
        self.sock.close()
        return self.whisper or self.text or ""


def transcribe(pcm, rate=16000):
    """Transcribes a finished recording (used by the mic test)."""
    s = Session(rate)
    for i in range(0, len(pcm), 8000):
        s.feed(pcm[i:i + 8000])
        if s.done.is_set():
            break
    return s.finish(timeout=15)


if __name__ == "__main__":
    main()
