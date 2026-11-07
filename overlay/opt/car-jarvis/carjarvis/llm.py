"""Open questions: a cloud LLM when online and configured, else the local Ollama model."""
import datetime
import json
import re
import urllib.request

from . import memory, system
from .common import get_logger, http_json, online, setting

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


def cloud_ready():
    return bool(setting("CLOUD_LLM_API_KEY")) and online()


def ask_cloud(question):
    key, model = setting("CLOUD_LLM_API_KEY"), setting("CLOUD_LLM_MODEL")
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
    body = {"model": setting("LOCAL_LLM_MODEL"), "stream": True, "keep_alive": "30m",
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
