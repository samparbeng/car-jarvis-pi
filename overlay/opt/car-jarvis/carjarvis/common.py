"""Settings, logging and the small HTTP helpers every Car Jarvis service shares."""
import json
import logging
import os
import re
import socket
import sys
import time
import threading
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CONF_FILE = os.environ.get("JARVIS_CONF", "/etc/car-jarvis/jarvis.conf")
RUN_DIR = os.environ.get("JARVIS_RUN", "/run/car-jarvis")
STATE_DIR = os.environ.get("JARVIS_STATE", "/var/lib/car-jarvis")
MODEL_DIR = os.environ.get("JARVIS_MODELS", "/opt/car-jarvis/models")
APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

DEFAULTS = {
    "ASSISTANT_NAME": "Jarvis",
    "WAKE_WORD": "hey_jarvis",          # hey_jarvis (openWakeWord) or jarvis (Vosk keyword)
    "WAKE_THRESHOLD": "0.5",
    "AUDIO_OUTPUT": "auto",             # auto, usb, bluetooth, or alsa:<pcm name>
    "USB_SPEAKER": "auto",              # auto, or part of the sound card's name
    "MIC_DEVICE": "auto",               # auto, or part of the sound card's name
    "BT_DEVICE": "",                    # car stereo's Bluetooth address, e.g. 00:11:22:33:44:55
    "VOLUME": "70",
    "LLM": "auto",                      # off, local, cloud, or auto (cloud when online, else local)
    "LOCAL_LLM_MODEL": "qwen2.5:3b",    # the offline model setup installs
    "SMART_LLM_MODEL": "qwen2.5:3b",    # Settings: "smarter" offline answers (when installed)
    "FAST_LLM_MODEL": "qwen2.5:1.5b",   # Settings: "faster" offline answers (when installed)
    "CLOUD_LLM_PROVIDER": "anthropic",  # anthropic or openai (any OpenAI-compatible API)
    "CLOUD_LLM_MODEL": "claude-haiku-5-5",
    "CLOUD_LLM_API_KEY": "",
    "CLOUD_LLM_URL": "",
    "WEATHER_LAT": "",
    "WEATHER_LON": "",
    "UNITS": "metric",
    "WEB_PASSWORD": "",
    "JELLYFIN_URL": "http://127.0.0.1:8096",
    "OBD": "auto",                      # auto (look for a Bluetooth OBD adapter) or off
    "OBD_ADDRESS": "",                  # adapter's Bluetooth address; empty = find it by name
    "OBD_OVERHEAT_C": "110",
    "OBD_LOW_CHARGING_V": "12.8",
    "OBD_LOW_BATTERY_V": "11.8",
    "LOW_FUEL_PCT": "15",               # below this, Jarvis warns once every half hour and finds a gas station
    "NTFY_TOPIC": "",                   # ntfy.sh topic for "car's running" phone notifications
    "NTFY_URL": "https://ntfy.sh",
    "KUKSA": "auto",                    # publish car data to a KUKSA databroker (AGL's vehicle data hub): auto, on, off
    "KUKSA_ADDRESS": "127.0.0.1:55555",
    "KUKSA_TLS_CA": "",                 # CA certificate for a TLS databroker (AGL: /etc/kuksa-val/CA.pem)
    "KUKSA_TLS_NAME": "localhost",
    "KUKSA_TOKEN": "",                  # file with a JWT token that may "provide" signals (AGL needs one)
    "CAR_MIC": "no",                    # yes: after the wake word, listen through the car's mic (Bluetooth HFP)
    "NAV_DATA": "/var/lib/car-jarvis/nav",  # offline map, roads and places (nav/build-nav-data.sh)
    "NAV_ONLINE": "auto",               # auto (also use online search and routing with internet) or off
    "NAV_PHOTON_URL": "https://photon.komoot.io/api/",
    "NAV_OSRM_URL": "https://router.project-osrm.org",
    "GPSD_ADDRESS": "127.0.0.1:2947",
    "YTDLP_DIR": "/opt/car-jarvis/ytdlp",  # yt-dlp and Deno for YouTube, in their own venv (updated weekly)
    "YT_RELAY_PORT": "8097",           # local relay the player streams YouTube audio from
    "NAV_PORT": "8095",
    "OBD_PORT": "8094",
    "BRAIN_PORT": "8091",
    "TTS_PORT": "8092",
    "OUTPUT_PORT": "8093",
    "WEB_PORT": "80",
}


def version():
    """The release (VERSION, kept in git) and the commit it was installed from (BUILD, written by
    update-pi.ps1 or build.ps1 when they copy the code)."""
    out = {"version": "", "commit": "", "date": "", "modified": False}
    try:
        out["version"] = open(os.path.join(APP_DIR, "VERSION"), encoding="utf-8").read().strip()
        for line in open(os.path.join(APP_DIR, "BUILD"), encoding="utf-8"):
            key, _, val = line.strip().partition("=")
            if key in ("commit", "date"):
                out[key] = val
            elif key == "modified":
                out["modified"] = val == "yes"
    except OSError:
        pass
    return out


def load_config(path=CONF_FILE):
    """Reads KEY=value lines literally (no shell parsing); quotes are optional."""
    cfg = dict(DEFAULTS)
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                m = re.match(r"\s*([A-Z0-9_]+)\s*=(.*)$", line.rstrip("\r\n"))
                if not m:
                    continue
                val = m.group(2).strip()
                if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
                    val = val[1:-1]
                cfg[m.group(1)] = val
    except FileNotFoundError:
        pass
    return cfg


CFG = load_config()


def setting(key):
    return CFG.get(key, DEFAULTS.get(key, ""))


def get_logger(name):
    # journald adds timestamps, so keep lines short.
    logging.basicConfig(level=logging.INFO, format="%(name)s: %(message)s", stream=sys.stdout)
    return logging.getLogger(name)


def local_url(port_key, path):
    return f"http://127.0.0.1:{setting(port_key)}{path}"


def http_json(url, data=None, timeout=10, headers=None, method=None):
    """GET (or POST when data is given) and decode a JSON reply."""
    body = None if data is None else json.dumps(data).encode()
    req = urllib.request.Request(url, data=body, method=method)
    req.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
    return json.loads(raw) if raw.strip() else {}


def try_json(url, data=None, timeout=10):
    """Like http_json but returns None instead of raising when a service is down."""
    try:
        return http_json(url, data, timeout)
    except (OSError, urllib.error.URLError, ValueError):
        return None


def speak(text, wait=False):
    """Asks the speech service to say something. Never raises."""
    return try_json(local_url("TTS_PORT", "/speak"), {"text": text, "wait": wait},
                    timeout=120 if wait else 5)


def write_json_atomic(path, obj):
    directory = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix="." + os.path.basename(path) + ".", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f)
        os.replace(tmp, path)
    finally:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


_online_cache = [0.0, False]


def online():
    """True when the internet is reachable (checked at most every 30 s)."""
    now = time.monotonic()
    if now - _online_cache[0] < 30:
        return _online_cache[1]
    ok = False
    for host in ("1.1.1.1", "8.8.8.8"):
        try:
            socket.create_connection((host, 53), timeout=1.5).close()
            ok = True
            break
        except OSError:
            pass
    _online_cache[:] = [now, ok]
    return ok


class Api:
    """Tiny JSON router: Api().get("/x")(fn) / .post("/x")(fn); fn(req) -> dict or (code, dict)."""

    def __init__(self):
        self.routes = {}
        self.prefixes = []

    def get(self, path):
        return self._add("GET", path)

    def post(self, path):
        return self._add("POST", path)

    def _add(self, method, path):
        def deco(fn):
            self.routes[(method, path)] = fn
            return fn
        return deco

    def files(self, prefix):
        """Handler for every GET under prefix, e.g. static files: fn(req, rest of the path)."""
        def deco(fn):
            self.prefixes.append((prefix, fn))
            return fn
        return deco

    def make_server(self, port, host="127.0.0.1", before=None, strict=False):
        api = self

        class Handler(BaseHTTPRequestHandler):
            def setup(self):
                super().setup()
                if strict:
                    self.connection.settimeout(15)

            def version_string(self):
                return "CarJarvis" if strict else super().version_string()

            def end_headers(self):
                if strict:
                    from .security import HEADERS
                    for key, value in HEADERS.items():
                        self.send_header(key, value)
                super().end_headers()

            def log_message(self, *args):
                pass

            @staticmethod
            def reject_constant(value):
                raise ValueError("Non-finite JSON number")

            @staticmethod
            def unique_object(pairs):
                result = {}
                for key, value in pairs:
                    if key in result:
                        raise ValueError("Duplicate JSON key")
                    result[key] = value
                return result

            def send(self, code, body, ctype="application/json", extra=None):
                if not isinstance(body, (bytes, bytearray)):
                    body = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                for k, v in (extra or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def handle_one(self, method):
                if strict:
                    if len(self.path) > 8192:
                        return self.send(414, {"error": "Request target is too long"})
                    lengths = self.headers.get_all("Content-Length", [])
                    if self.headers.get("Transfer-Encoding") or len(lengths) > 1:
                        return self.send(400, {"error": "Unsupported request framing"})
                    try:
                        if lengths and not re.fullmatch(r"[0-9]+", lengths[0]):
                            raise ValueError()
                        length = int(lengths[0]) if lengths else 0
                        if length < 0:
                            raise ValueError()
                    except ValueError:
                        return self.send(400, {"error": "Invalid Content-Length"})
                    if length > 65536:
                        return self.send(413, {"error": "JSON body exceeds 64 KiB"})
                    if method == "POST" and length and self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "application/json":
                        return self.send(415, {"error": "Use application/json"})
                path, _, query = self.path.partition("?")
                self.query = dict(urllib.parse.parse_qsl(query))
                if before and not before(self):
                    return
                fn = api.routes.get((method, path))
                if not fn and method == "GET":
                    for prefix, handler in api.prefixes:
                        if path.startswith(prefix):
                            return handler(self, urllib.parse.unquote(path[len(prefix):]))
                if not fn:
                    return self.send(404, {"error": "not found"})
                self.body = {}
                n = int(self.headers.get("Content-Length") or 0)
                if n:
                    try:
                        raw = self.rfile.read(n)
                        if strict and len(raw) != n:
                            return self.send(400, {"error": "Incomplete JSON body"})
                        self.body = json.loads(raw, parse_constant=self.reject_constant, object_pairs_hook=self.unique_object) if strict else json.loads(raw)
                    except (ValueError, UnicodeError, RecursionError):
                        return self.send(400, {"error": "bad JSON"})
                    except (TimeoutError, OSError):
                        return self.send(408, {"error": "Request body timed out"})
                if strict and not isinstance(self.body, dict):
                    return self.send(400, {"error": "JSON body must be an object"})
                try:
                    out = fn(self)
                except Exception as e:  # keep the service alive whatever a handler does
                    logging.getLogger("api").exception("handler failed")
                    return self.send(500, {"error": "Request failed; check the Pi service logs" if strict else str(e)})
                if out is None:
                    return  # handler already replied
                code, out = out if isinstance(out, tuple) else (200, out)
                self.send(code, out)

            def do_GET(self):
                self.handle_one("GET")

            def do_POST(self):
                self.handle_one("POST")

        class BoundedServer(ThreadingHTTPServer):
            daemon_threads = True
            def __init__(self, *args, **kwargs):
                self.slots = threading.BoundedSemaphore(32)
                super().__init__(*args, **kwargs)

            def process_request(self, request, address):
                if not self.slots.acquire(blocking=False):
                    self.shutdown_request(request)
                    return
                try:
                    super().process_request(request, address)
                except BaseException:
                    self.slots.release()
                    raise

            def process_request_thread(self, request, address):
                try:
                    super().process_request_thread(request, address)
                finally:
                    self.slots.release()

        server = (BoundedServer if strict else ThreadingHTTPServer)((host, int(port)), Handler)
        server.daemon_threads = True
        return server

    def serve(self, port, host="127.0.0.1", before=None, strict=False):
        self.make_server(port, host, before, strict).serve_forever()
