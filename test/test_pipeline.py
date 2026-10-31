"""Laptop test of the voice pipeline with the real models, no Pi or sound hardware.

Run with test/run-tests.sh (Docker). Piper speaks test sentences, which are
fed to the services as a fake microphone; replies are written as WAV files.
"""
import json
import os
import sys
import threading
import time
import urllib.request
import wave

import numpy as np

FAKE = os.environ["JARVIS_FAKE_AUDIO"]
sys.path.insert(0, os.environ["APP"])

from carjarvis import brain, common, listen, output, stt, tts, wake, web  # noqa: E402

results = []


def check(name, ok, detail=""):
    results.append(ok)
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}")


def say_16k(text, voice):
    pcm = b"".join(c.audio_int16_bytes for c in voice.synthesize(text))
    x = np.frombuffer(pcm, np.int16).astype(np.float32)
    rate = voice.config.sample_rate
    n = int(len(x) * 16000 / rate)
    y = np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x)
    return y.astype(np.int16)


def silence(sec):
    return (np.random.randn(int(16000 * sec)) * 30).astype(np.int16)  # faint room noise


def max_score(det, audio):
    det.reset()
    scores = [det.process(audio[i:i + 1280]) for i in range(0, len(audio) - 1279, 1280)]
    return max(scores)


def post(url, data):
    req = urllib.request.Request(url, json.dumps(data).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read())


def main():
    from piper import PiperVoice
    voice = PiperVoice.load(os.path.join(common.MODEL_DIR, "piper", "voice.onnx"))

    # 1. wake word
    det = wake.HeyJarvis(os.path.join(common.MODEL_DIR, "openwakeword"))
    pos = max_score(det, np.concatenate([silence(1), say_16k("Hey Jarvis.", voice), silence(1)]))
    neg = max(max_score(det, np.concatenate([silence(1), say_16k(t, voice), silence(1)]))
              for t in ["Hello there, how are you today?", "Play some music by Queen.", "Turn the volume up."])
    check("wake word fires on 'Hey Jarvis'", pos > 0.5, f"score {pos:.3f}")
    check("wake word ignores other speech", neg < 0.5, f"max score {neg:.3f}")
    t0 = time.perf_counter()
    for _ in range(100):
        det.process(silence(0.08))
    per = (time.perf_counter() - t0) / 100 * 1000
    check("wake word is fast enough", per < 40, f"{per:.1f} ms per 80 ms frame on this laptop")

    # 2. services: STT, TTS, brain, web
    for target in (stt.main, tts.main, brain.main, web.main, output.main):
        threading.Thread(target=target, daemon=True).start()
    for _ in range(60):
        if os.path.exists(stt.SOCK) and common.try_json(common.local_url("TTS_PORT", "/health")):
            break
        time.sleep(1)

    cmd = say_16k("What time is it?", voice)
    text = stt.transcribe(np.concatenate([silence(0.3), cmd, silence(1.5)]).tobytes())
    check("speech-to-text", "time" in text, repr(text))

    # 3. intents (text in, no speech out)
    cases = {"what time is it": "tell_time", "hey jarvis what's the date": "tell_date",
             "set volume to fifty": "set_volume", "volume up": "volume_up", "turn it down": "volume_down",
             "play bohemian rhapsody by queen": "play_query", "play some music": "play_random",
             "pause": "pause", "next song": "next_song", "what's playing": "now_playing",
             "set a timer for five minutes": "set_timer", "cancel the timer": "cancel_timer",
             "system status": "status", "what's my ip address": "network", "what's the weather": "weather",
             "shut down": "shutdown", "never mind": "cancel", "what can you do": "help_",
             "how hot are you": "temperature", "play the album abbey road": "play_query"}
    for said, want in cases.items():
        got = brain.handle(said, do_speak=False)
        check(f"intent '{said}'", got["intent"] == want, f"-> {got['intent']}: {got['reply']!r}")
    check("numbers", [brain.words_to_number(w) for w in ["twenty five", "a hundred", "40", "seven"]] == [25, 100, 40, 7])
    replies = [brain.handle(t, do_speak=False)["reply"] for t in ("set volume to fifty", "volume up", "mute")]
    st = common.http_json(common.local_url("OUTPUT_PORT", "/state"))
    check("volume control", replies[:2] == ["Volume 50.", "Volume 60."] and st["muted"] and st["volume"] == 60, f"{replies} {st}")

    # 4. full loop: fake mic -> wake -> STT -> brain -> TTS (reply written as WAV)
    mic = np.concatenate([silence(1.5), say_16k("Hey Jarvis.", voice), silence(0.4),
                          say_16k("What time is it?", voice), silence(3)])
    mic.tofile(os.path.join(FAKE, "mic.raw"))
    before = set(os.listdir(FAKE))
    listen.main()  # returns when the fake mic runs out
    time.sleep(8)
    status = common.read_json(listen.STATUS, {})
    check("full loop: heard the command", "time" in (status.get("last_text") or ""), repr(status.get("last_text")))
    new = sorted(set(os.listdir(FAKE)) - before)
    wavs = [f for f in new if f.endswith(".wav")]
    durations = []
    for f in wavs:
        with wave.open(os.path.join(FAKE, f)) as w:
            durations.append(round(w.getnframes() / w.getframerate(), 2))
    check("full loop: chime + spoken reply produced", len(wavs) >= 2 and max(durations) > 1, f"{wavs} {durations}")

    # 5. web API
    st = common.http_json("http://127.0.0.1:8080/api/status")
    check("web /api/status", "services" in st and "listen" in st, f"keys {sorted(st)[:6]}...")
    r = post("http://127.0.0.1:8080/api/command", {"text": "what time is it", "speak": False})
    check("web /api/command", r.get("intent") == "tell_time", repr(r))
    mic.tofile(os.path.join(FAKE, "mic.raw"))
    r = post("http://127.0.0.1:8080/api/mic-test", {"seconds": 4, "playback": False})
    check("web /api/mic-test", "time" in (r.get("text") or ""), repr(r))
    html = urllib.request.urlopen("http://127.0.0.1:8080/").read()
    check("web page served", b"Car Jarvis" in html, f"{len(html)} bytes")

    print(f"\n{sum(results)}/{len(results)} passed")
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
