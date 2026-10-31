"""jarvis-stt: speech-to-text with Vosk, served on a Unix socket.

Protocol: the client sends one JSON line ({"rate": 16000}) and then raw 16-bit
mono PCM. The server answers with JSON lines: {"partial": "..."} while
listening and one {"text": "...", "final": true} when the speaker stops
(Vosk's own end-of-utterance detection), after NO_SPEECH_SEC of silence, after
MAX_SEC, or when the client closes its sending side.
"""
import json
import os
import socket
import threading

from vosk import KaldiRecognizer, Model, SetLogLevel

from .common import MODEL_DIR, RUN_DIR, get_logger

SOCK = os.path.join(RUN_DIR, "stt.sock")
NO_SPEECH_SEC = 5
MAX_SEC = 10
log = get_logger("stt")


def handle(conn, model):
    reader = conn.makefile("rb")
    send = lambda obj: conn.sendall((json.dumps(obj) + "\n").encode())  # noqa: E731
    try:
        rate = int(json.loads(reader.readline() or b"{}").get("rate", 16000))
        rec = KaldiRecognizer(model, rate)
        total, last_partial = 0, ""
        while True:
            data = reader.read1(8000)
            if not data:
                text = json.loads(rec.FinalResult()).get("text", "")
                break
            total += len(data)
            seconds = total / (rate * 2)
            if rec.AcceptWaveform(data):
                text = json.loads(rec.Result()).get("text", "")
                if text or seconds > NO_SPEECH_SEC:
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
        send({"text": text, "final": True})
    except (OSError, ValueError) as e:
        log.warning("client error: %s", e)
    finally:
        conn.close()


def main():
    SetLogLevel(-1)
    path = os.path.join(MODEL_DIR, "vosk")
    log.info("loading %s", path)
    model = Model(path)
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
        self.done = threading.Event()
        self.on_partial = on_partial
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        try:
            for line in self.sock.makefile("rb"):
                msg = json.loads(line)
                if msg.get("final"):
                    self.text = msg.get("text", "")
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

    def finish(self, timeout=5):
        try:
            self.sock.shutdown(socket.SHUT_WR)
        except OSError:
            pass
        self.done.wait(timeout)
        self.sock.close()
        return self.text or ""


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
