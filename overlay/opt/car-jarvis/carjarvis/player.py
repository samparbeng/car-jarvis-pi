"""Controls the jarvis-player service (mpv in idle mode) over its JSON IPC socket."""
import json
import os
import socket

from .common import RUN_DIR

SOCK = os.path.join(RUN_DIR, "mpv.sock")


class PlayerError(Exception):
    pass


def command(*args, timeout=3):
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(timeout)
        s.connect(SOCK)
        s.sendall((json.dumps({"command": list(args), "request_id": 1}) + "\n").encode())
        for line in s.makefile("rb"):
            msg = json.loads(line)
            if msg.get("request_id") == 1:  # skip event messages
                s.close()
                if msg.get("error") not in ("success", "property unavailable"):
                    raise PlayerError(msg.get("error"))
                return msg.get("data")
    except (OSError, ValueError):
        raise PlayerError("the music player isn't running")
    raise PlayerError("the music player didn't answer")


def get(prop):
    return command("get_property", prop)


def set_(prop, value):
    return command("set_property", prop, value)


def play(urls, headers=None):
    """Replaces the queue with these URLs and starts playing.
    headers: extra HTTP headers mpv sends when fetching them (e.g. Jellyfin's key)."""
    if headers:
        set_("http-header-fields", [f"{k}: {v}" for k, v in headers.items()])
    path = os.path.join(RUN_DIR, "queue.m3u")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(urls) + "\n")
    command("loadlist", path, "replace")
    set_("pause", False)


def is_playing():
    try:
        return get("idle-active") is False and get("pause") is False
    except PlayerError:
        return False


def current_path():
    try:
        return get("path")
    except PlayerError:
        return None
