"""Drives the real navigation service with a simulated GPS, on the real offline data.

Run from the project folder (after nav/build-nav-data.sh):
  docker run --rm -v "$PWD:/p:ro" -v "$PWD/work/nav-data:/data:ro" python:3.13-slim \
      bash -c "pip -q install pyvalhalla==3.9.1 && python /p/test/test_nav.py"
"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

APP = os.environ.get("APP_DIR", "/p/overlay/opt/car-jarvis")
GPSD, TTS, NAV = 12947, 18092, 18095
PHILLY = (39.9526, -75.1652)
PRINCETON = (40.3573, -74.6672)
spoken = []
fails = 0


def check(name, ok, detail=""):
    global fails
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""))
    fails += 0 if ok else 1


class Gpsd:
    """Speaks just enough of the gpsd protocol."""
    clients = []

    @classmethod
    def serve(cls):
        srv = socket.create_server(("127.0.0.1", GPSD))
        while True:
            c, _ = srv.accept()
            c.sendall(b'{"class":"VERSION","release":"3.25"}\n{"class":"DEVICES","devices":[{"path":"/dev/ttyACM0"}]}\n')
            cls.clients.append(c)

    @classmethod
    def fix(cls, lat, lon, speed=15.0, track=None):
        msg = {"class": "TPV", "mode": 3, "lat": lat, "lon": lon, "speed": speed}
        if track is not None:
            msg["track"] = track
        for c in list(cls.clients):
            try:
                c.sendall((json.dumps(msg) + "\n").encode())
            except OSError:
                cls.clients.remove(c)


class Tts(BaseHTTPRequestHandler):
    def do_POST(self):
        spoken.append(json.loads(self.rfile.read(int(self.headers["Content-Length"])))["text"])
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *a):
        pass


def api(path, data=None):
    req = urllib.request.Request(f"http://127.0.0.1:{NAV}{path}", json.dumps(data).encode() if data is not None else None,
                                 {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, json.load(e)


def search(q):
    return api("/search?q=" + urllib.parse.quote(q))[1]["results"]


def wait_fix():
    for _ in range(50):
        if api("/state")[1]["gps"]["fix"]:
            return True
        time.sleep(0.1)
    return False


def main():
    threading.Thread(target=Gpsd.serve, daemon=True).start()
    threading.Thread(target=ThreadingHTTPServer(("127.0.0.1", TTS), Tts).serve_forever, daemon=True).start()
    state = tempfile.mkdtemp()
    conf = os.path.join(state, "jarvis.conf")
    with open(conf, "w") as f:
        f.write(f"NAV_DATA={os.environ.get('NAV_DATA', '/data')}\nGPSD_ADDRESS=127.0.0.1:{GPSD}\nNAV_PORT={NAV}\nTTS_PORT={TTS}\nUNITS=imperial\nNAV_ONLINE=off\n")
    env = dict(os.environ, JARVIS_CONF=conf, JARVIS_STATE=state, JARVIS_RUN=state, PYTHONPATH=APP, PYTHONUNBUFFERED="1", PYTHONDONTWRITEBYTECODE="1")
    proc = subprocess.Popen([sys.executable, "-m", "carjarvis.nav"], env=env)
    try:
        for _ in range(100):
            try:
                api("/state")
                break
            except OSError:
                time.sleep(0.2)

        st = api("/state")[1]
        check("offline data found", st["data"]["offline"] and st["data"]["map"], str(st["data"]))
        check("no position before a fix", api("/preview", {"lat": PRINCETON[0], "lon": PRINCETON[1]})[0] == 409)

        Gpsd.fix(*PHILLY)
        check("GPS fix read from gpsd", wait_fix())

        t = time.time(); r = search("Princeton"); took = time.time() - t
        check("finds a town", any("Princeton" in x["name"] for x in r), f"{r[0]['name'] if r else None}, {took:.2f}s")
        r = search("Independence Hall")
        check("finds a landmark", any("Independence Hall" in x["name"] for x in r), r[0]["name"] if r else "none")
        r = search("market st philadelphia")
        check("understands 'st' and a town", any("Market Street" in x["name"] for x in r), r[0]["name"] if r else "none")
        r = search("philadelphia pa")
        check("ignores the state name", any(x["name"] == "Philadelphia" for x in r), r[0]["name"] if r else "none")
        check("nothing for nonsense", search("zzqqxxnotaplace") == [])

        code, pv = api("/preview", {"lat": PRINCETON[0], "lon": PRINCETON[1], "name": "Princeton"})
        miles = pv.get("distance_m", 0) / 1609.344
        check("plans a route across states", code == 200 and 35 < miles < 70, f"{miles:.0f} mi, {pv.get('duration_s', 0) / 60:.0f} min, {len(pv.get('steps', []))} steps")

        code, _ = api("/preview", {"lat": 34.05, "lon": -118.24})
        check("explains a route outside the map when offline", code == 502)

        # A short trip, driven point by point.
        dest = (39.9496, -75.1503)
        code, out = api("/start", {"lat": dest[0], "lon": dest[1], "name": "Independence Hall"})
        check("starts a trip", code == 200 and out["live"], str({k: out.get(k) for k in ("distance", "duration")}))
        shape = api("/route")[1]["shape"]
        spoken.clear()
        # Wander far off the road first: it should find a new route.
        far = (shape[5][0] + 0.004, shape[5][1] + 0.004)
        for _ in range(6):
            Gpsd.fix(*far, speed=8)
            time.sleep(0.25)
        time.sleep(4)
        check("reroutes when off the route", any("new route" in s for s in spoken), "; ".join(spoken)[:120])
        trip = api("/state")[1]["trip"]
        check("still on a trip after rerouting", bool(trip))
        shape = api("/route")[1]["shape"]
        spoken.clear()
        step_seen = None
        for lat, lon in shape:
            Gpsd.fix(lat, lon, speed=8)
            time.sleep(0.03)
            step_seen = step_seen or (api("/state")[1]["trip"] or {}).get("step")
        time.sleep(0.5)
        check("says turns along the way", len(spoken) >= 2, " | ".join(spoken)[:200])
        check("reports the next step", bool(step_seen and step_seen.get("text")), str(step_seen))
        check("announces arrival", any("arrived at Independence Hall" in s for s in spoken))
        check("trip ends on arrival", api("/state")[1]["trip"] is None)

        api("/start", {"lat": PRINCETON[0], "lon": PRINCETON[1], "name": "Princeton"})
        check("trip running", bool(api("/state")[1]["trip"]))
        api("/stop", {})
        check("trip can be cancelled", api("/state")[1]["trip"] is None)
    finally:
        proc.terminate()
    print(f"\n{fails} failed")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
