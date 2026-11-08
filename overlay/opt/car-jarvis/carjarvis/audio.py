"""Recording and playback through ALSA (arecord/aplay), plus generated chimes.

Every sound goes to the "jarvis_out" ALSA device and every recording comes from
"jarvis_in"; /usr/local/sbin/jarvis-audio-setup defines both at boot.
Set JARVIS_FAKE_AUDIO=<folder> to test without sound hardware: playback is
written to WAV files there and recordings are read from <folder>/mic.wav.
"""
import os
import subprocess
import time
import wave

import numpy as np

from .common import RUN_DIR

IN_DEV = os.environ.get("JARVIS_IN_DEV", "jarvis_in")
OUT_DEV = os.environ.get("JARVIS_OUT_DEV", "jarvis_out")
FAKE = os.environ.get("JARVIS_FAKE_AUDIO", "")
SPEAKING_FLAG = os.path.join(RUN_DIR, "speaking")


def arecord(rate=16000, seconds=None, device=None):
    """Starts arecord streaming raw 16-bit mono PCM on stdout."""
    if FAKE:
        return subprocess.Popen(["cat", os.path.join(FAKE, "mic.raw")], stdout=subprocess.PIPE)
    cmd = ["arecord", "-q", "-D", device or IN_DEV, "-f", "S16_LE", "-r", str(rate), "-c", "1", "-t", "raw"]
    if seconds:
        cmd += ["-d", str(int(seconds))]
    return subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def record(seconds, rate=16000):
    p = arecord(rate, seconds)
    data, err = p.communicate(timeout=seconds + 10)
    if p.returncode not in (0, None) and not data:
        raise RuntimeError((err or b"").decode(errors="replace").strip() or "recording failed")
    return data


def play_pcm(pcm, rate, channels=1, proc_holder=None):
    """Plays raw S16_LE audio; blocks until done. proc_holder[0] gets the aplay process."""
    if FAKE:
        path = os.path.join(FAKE, f"out-{time.time():.3f}.wav")
        write_wav(path, pcm, rate, channels)
        return True
    p = subprocess.Popen(["aplay", "-q", "-D", OUT_DEV, "-f", "S16_LE", "-r", str(rate),
                          "-c", str(channels), "-t", "raw"],
                         stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    if proc_holder is not None:
        proc_holder[0] = p
    try:
        p.stdin.write(pcm)
        p.stdin.close()
    except BrokenPipeError:
        pass
    p.wait()
    return p.returncode == 0


def play_stream(chunks, rate, proc_holder=None):
    """Like play_pcm, but plays each piece of audio as soon as it's made (a sentence at a time),
    so a slow voice starts talking before the whole reply is ready."""
    if FAKE:
        return play_pcm(b"".join(chunks), rate)
    p = subprocess.Popen(["aplay", "-q", "-D", OUT_DEV, "-f", "S16_LE", "-r", str(rate), "-c", "1", "-t", "raw"],
                         stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    if proc_holder is not None:
        proc_holder[0] = p
    try:
        for pcm in chunks:
            if p.poll() is not None:
                break     # stopped (/stop)
            p.stdin.write(pcm)
            p.stdin.flush()
        p.stdin.close()
    except BrokenPipeError:
        pass
    p.wait()
    return p.returncode == 0


def write_wav(path, pcm, rate, channels=1):
    with wave.open(path, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)


def tone(freqs, ms, rate=22050, vol=0.35):
    """A short soft-edged tone (or chord) as int16 samples."""
    t = np.arange(int(rate * ms / 1000)) / rate
    wave_ = sum(np.sin(2 * np.pi * f * t) for f in freqs) / len(freqs)
    fade = min(len(t) // 4, int(rate * 0.015))
    env = np.ones_like(t)
    env[:fade] = np.linspace(0, 1, fade)
    env[-fade:] = np.linspace(1, 0, fade)
    return (wave_ * env * vol * 32767).astype(np.int16)


def chime(kind="wake", rate=22050):
    """Returns raw PCM for a named chime."""
    gap = np.zeros(int(rate * 0.03), np.int16)
    if kind == "wake":
        parts = [tone([880], 90, rate), gap, tone([1318.5], 120, rate)]
    elif kind == "done":
        parts = [tone([1318.5], 90, rate), gap, tone([880], 120, rate)]
    elif kind == "error":
        parts = [tone([330], 150, rate), gap, tone([262], 220, rate)]
    elif kind == "timer":
        parts = [tone([1046.5, 1318.5], 180, rate), gap] * 3
    else:  # test
        parts = [tone([523.3], 150, rate), tone([659.3], 150, rate), tone([784], 250, rate)]
    return np.concatenate(parts).tobytes()


def level_db(samples):
    """RMS and peak of int16 samples in dBFS."""
    if len(samples) == 0:
        return -90.0, -90.0
    x = samples.astype(np.float32) / 32768.0
    rms = float(np.sqrt(np.mean(x * x)))
    peak = float(np.max(np.abs(x)))
    to_db = lambda v: round(20 * np.log10(max(v, 1e-6)), 1)  # noqa: E731
    return to_db(rms), to_db(peak)


def speaking():
    """True while the speech service is talking (plus a short tail for room echo)."""
    if os.path.exists(SPEAKING_FLAG + ".on"):
        return True
    try:
        return time.time() - os.path.getmtime(SPEAKING_FLAG) < 0.6
    except OSError:
        return False


def set_speaking(on):
    """Called by the speech service around each utterance."""
    try:
        if on:
            open(SPEAKING_FLAG + ".on", "w").close()
        else:
            open(SPEAKING_FLAG, "w").close()  # refreshes the mtime for the echo tail
            os.unlink(SPEAKING_FLAG + ".on")
    except OSError:
        pass
