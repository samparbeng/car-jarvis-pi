"""Open questions: a cloud LLM when online and configured, else the local Ollama model.

The cloud key comes from CLOUD_LLM_API_KEY in the config, or from Settings on the dashboard
(STATE_DIR/cloud-llm.key). Settings also picks the local model: "smart" (SMART_LLM_MODEL, 3B) or "fast" (FAST_LLM_MODEL,
1.5B), when that model is installed in Ollama; otherwise LOCAL_LLM_MODEL (what setup installs).
"""
import datetime
import json
import os
import re
import threading
import time
import urllib.request

from . import memory, system
from .common import STATE_DIR, get_logger, http_json, online, read_json, setting

KEY_FILE = os.path.join(STATE_DIR, "cloud-llm.key")
PREFS_FILE = os.path.join(STATE_DIR, "dash.json")
_models = [0.0, []]

SYSTEM = ("You are {name}, a voice assistant in a car. Your answers are spoken aloud to the driver, "
          "so reply in one to three short sentences of plain speech: no lists, markdown, emoji or URLs. "
          "If you don't know, say so briefly.")
log = get_logger("llm")


def system_prompt(extra=""):
    # Small models make up the time and date when asked, so tell them (when the clock is right).
    now = ""
    if system.clock_synced():
        t = datetime.datetime.now()
        now = f" It is {t.strftime('%I:%M %p').lstrip('0')} on {t.strftime('%A, %B')} {t.day}, {t.year}."
    return SYSTEM.format(name=setting("ASSISTANT_NAME")) + now + (" " + extra if extra else "")


def conversation(question):
    """(system prompt, messages): what Jarvis remembers, the recent conversation, then the question."""
    try:
        extra, earlier = memory.context()
    except Exception as e:
        log.warning("memory unavailable: %s", e)
        extra, earlier = "", []
    return system_prompt(extra), earlier + [{"role": "user", "content": question}]


def mode():
    m = setting("LLM").lower()
    return m if m in ("off", "local", "cloud", "auto") else "auto"


def cloud_key():
    if setting("CLOUD_LLM_API_KEY"):
        return setting("CLOUD_LLM_API_KEY")
    try:
        return open(KEY_FILE).read().strip()
    except OSError:
        return ""


def save_cloud_key(key):
    if not key:
        if os.path.exists(KEY_FILE):
            os.remove(KEY_FILE)
        return
    fd = os.open(KEY_FILE + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(key.strip() + "\n")
    os.replace(KEY_FILE + ".tmp", KEY_FILE)


def cloud_ready():
    return bool(cloud_key()) and online()


def installed_models():
    """The models Ollama has (checked at most once a minute)."""
    if time.time() - _models[0] > 60:
        try:
            tags = http_json("http://127.0.0.1:11434/api/tags", timeout=3)
            _models[1] = [m["name"] for m in tags.get("models", [])]
        except Exception:
            pass
        _models[0] = time.time()
    return _models[1]


def local_model():
    choice = (read_json(PREFS_FILE, {}) or {}).get("ai", "smart")
    want = setting("FAST_LLM_MODEL") if choice == "fast" else setting("SMART_LLM_MODEL")
    have = installed_models()
    if want in have:
        return want
    return setting("LOCAL_LLM_MODEL")


def warm_up():
    """Loads the local model in the background, so the first question isn't the slow one."""
    if mode() in ("off", "cloud"):
        return
    def go():
        for _ in range(12):   # Ollama may still be starting at boot
            try:
                _models[0] = 0
                http_json("http://127.0.0.1:11434/api/generate", {"model": local_model(), "prompt": "", "keep_alive": "30m"}, timeout=180)
                log.info("local model %s loaded", local_model())
                return
            except Exception as e:
                log.info("couldn't load the local model yet: %s", e)
                time.sleep(20)
    threading.Thread(target=go, daemon=True).start()


def ask_cloud(question):
    key, model = cloud_key(), setting("CLOUD_LLM_MODEL")
    system, messages = conversation(question)
    if setting("CLOUD_LLM_PROVIDER").lower() == "openai":
        url = (setting("CLOUD_LLM_URL") or "https://api.openai.com/v1").rstrip("/") + "/chat/completions"
        out = http_json(url, {"model": model, "max_tokens": 200, "messages": [{"role": "system", "content": system}] + messages},
                        headers={"Authorization": f"Bearer {key}"}, timeout=20)
        return out["choices"][0]["message"]["content"].strip()
    url = (setting("CLOUD_LLM_URL") or "https://api.anthropic.com").rstrip("/") + "/v1/messages"
    out = http_json(url, {"model": model, "max_tokens": 200, "system": system, "messages": messages},
                    headers={"x-api-key": key, "anthropic-version": "2023-06-01"}, timeout=20)
    return "".join(b.get("text", "") for b in out.get("content", [])).strip()


def ask_local(question, on_sentence=None):
    """Streams the answer from Ollama, handing each finished sentence to on_sentence
    so speech can start before the whole answer is ready."""
    system, messages = conversation(question)
    body = {"model": local_model(), "stream": True, "keep_alive": "30m",
            "options": {"num_predict": 160, "num_ctx": 2048, "temperature": 0.6},
            "messages": [{"role": "system", "content": system}] + messages}
    req = urllib.request.Request("http://127.0.0.1:11434/api/chat", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    full, pending = "", ""
    with urllib.request.urlopen(req, timeout=120) as r:
        for line in r:
            msg = json.loads(line)
            piece = msg.get("message", {}).get("content", "")
            full += piece
            pending += piece
            while on_sentence:
                m = re.search(r"^(.+?[.!?])\s+", pending, re.S)
                if not m:
                    break
                on_sentence(clean(m.group(1)))
                pending = pending[m.end():]
            if msg.get("done"):
                break
    if on_sentence and pending.strip():
        on_sentence(clean(pending))
    return clean(full)


def clean(text):
    text = re.sub(r"[*_#`>]+", "", text)
    return re.sub(r"\s+", " ", text).strip()


def answer(question, on_sentence=None):
    """Returns (text, spoken_already) or (None, False) when no LLM is available."""
    m = mode()
    if m == "off":
        return None, False
    if m in ("cloud", "auto") and cloud_ready():
        try:
            return clean(ask_cloud(question)), False
        except Exception as e:
            log.warning("cloud LLM failed, trying local: %s", e)
    if m in ("local", "auto"):
        try:
            return ask_local(question, on_sentence), on_sentence is not None
        except Exception as e:
            log.warning("local LLM failed: %s", e)
    return None, False
