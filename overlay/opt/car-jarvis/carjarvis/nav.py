"""jarvis-nav: place search, routes and turn-by-turn from the USB GPS.

Everything works offline from the data in NAV_DATA (built by nav/build-nav-data.sh).
With internet, search also asks Photon, and a route the offline roads can't
make (outside the built region) goes to the public OSRM server.
"""
import json
import math
import os
import re
import socket
import sqlite3
import threading
import time
import urllib.parse

from . import memory, history_store
from .common import STATE_DIR, Api, get_logger, http_json, online, setting, speak, write_json_atomic, read_json

log = get_logger("nav")
api = Api()
POS_FILE = os.path.join(STATE_DIR, "last_position.json")
STALE_S = 10
OFF_ROUTE_M = 60
OFF_ROUTE_FIXES = 4
ARRIVED_M = 40
FAR_M = 400000
ABBREV = {"st": "street", "ave": "avenue", "av": "avenue", "rd": "road", "dr": "drive", "blvd": "boulevard", "ln": "lane",
          "ct": "court", "pl": "place", "hwy": "highway", "pkwy": "parkway", "tpke": "turnpike", "n": "north", "s": "south",
          "e": "east", "w": "west", "mt": "mount", "ft": "fort"}


def data_path(name):
    return os.path.join(setting("NAV_DATA"), name)


def may_go_online():
    """The dashboard's "Internet for maps" switch, and NAV_ONLINE in the config."""
    allowed = (read_json(os.path.join(STATE_DIR, "dash.json"), {}) or {}).get("online") != "off" and setting("NAV_ONLINE") != "off"
    return allowed and online()


def imperial():
    return setting("UNITS") == "imperial"


def distance_m(lat1, lon1, lat2, lon2):
    """Close enough for road distances, and fast."""
    x = math.radians(lon2 - lon1) * math.cos(math.radians((lat1 + lat2) / 2))
    y = math.radians(lat2 - lat1)
    return math.hypot(x, y) * 6371000


def say_distance(m):
    if imperial():
        ft = m * 3.28084
        if ft < 900:
            return f"{int(round(ft, -2)) or 100} feet"
        mi = m / 1609.344
        if mi < 0.4:
            return "a quarter mile"
        if mi < 0.7:
            return "half a mile"
        return f"{round(mi)} mile" + ("" if round(mi) == 1 else "s")
    return f"{int(round(m, -2)) or 100} meters" if m < 950 else f"{round(m / 1000)} kilometers"


def say_duration(s):
    mins = max(1, round(s / 60))
    if mins < 60:
        return f"{mins} minute" + ("" if mins == 1 else "s")
    h, m = divmod(mins, 60)
    return f"{h} hour" + ("" if h == 1 else "s") + (f" {m} minutes" if m else "")


def usual_location():
    try:
        return {"lat": float(setting("WEATHER_LAT")), "lon": float(setting("WEATHER_LON"))}
    except ValueError:
        return None


def search_centre():
    """Where results should be near: our position, else the middle of the offline map."""
    pos = Gps.position()
    if pos:
        return pos
    box = coverage()
    return {"lat": (box[1] + box[3]) / 2, "lon": (box[0] + box[2]) / 2} if box else None


# ---------------------------------------------------------------- GPS
class Gps:
    fix = None          # {"lat", "lon", "speed", "track", "time"}
    last = None         # the last place we had a fix, kept across restarts
    device = False      # gpsd sees a receiver
    saved_at = 0

    @classmethod
    def current(cls):
        return cls.fix if cls.fix and time.time() - cls.fix["time"] < STALE_S else None

    @classmethod
    def position(cls):
        """Where to route from: the live fix, the last known place, or the usual location in the settings."""
        return cls.current() or cls.last or usual_location()

    @classmethod
    def on_tpv(cls, tpv):
        if tpv.get("mode", 0) < 2 or "lat" not in tpv:
            return
        cls.fix = {"lat": tpv["lat"], "lon": tpv["lon"], "speed": tpv.get("speed") or 0.0,
                   "speed_valid": isinstance(tpv.get("speed"), (int, float)),
                   "track": tpv.get("track"), "time": time.time()}
        cls.last = cls.fix
        if time.time() - cls.saved_at > 60:
            cls.saved_at = time.time()
            write_json_atomic(POS_FILE, {"lat": tpv["lat"], "lon": tpv["lon"], "time": time.time()})
        Trip.on_fix(cls.fix)

    @classmethod
    def run(cls):
        host, _, port = setting("GPSD_ADDRESS").partition(":")
        while True:
            try:
                with socket.create_connection((host, int(port or 2947)), timeout=5) as s:
                    s.sendall(b'?WATCH={"enable":true,"json":true}\n')
                    s.settimeout(30)
                    for line in s.makefile(encoding="utf-8", errors="replace"):
                        try:
                            msg = json.loads(line)
                        except ValueError:
                            continue
                        if msg.get("class") == "TPV":
                            cls.device = True
                            cls.on_tpv(msg)
                        elif msg.get("class") == "DEVICES":
                            cls.device = bool(msg.get("devices"))
            except OSError as e:
                log.debug("gpsd: %s", e)
            cls.device = False
            time.sleep(5)


# ---------------------------------------------------------------- search
class Places:
    local = threading.local()

    @classmethod
    def db(cls):
        if not getattr(cls.local, "db", None):
            cls.local.db = sqlite3.connect(f"file:{data_path('places.db')}?mode=ro", uri=True)
        return cls.local.db

    @classmethod
    def search(cls, query, near, limit=10):
        words = [ABBREV.get(w, w) for w in re.findall(r"[a-z0-9]+", query.lower().replace("'", ""))]
        text = " ".join(words)
        # Everything in the database is in these states, and few places spell it out.
        text = re.sub(r"\b(?:pennsylvania|pa|new jersey|nj|usa)\b", " ", text).split() or words
        if not text:
            return []
        match = " ".join(f'"{w}"*' for w in text)
        try:
            ids = [r[0] for r in cls.db().execute("SELECT rowid FROM search WHERE search MATCH ? LIMIT 3000", (match,))]
            if not ids:
                return []
            rows = []
            for i in range(0, len(ids), 500):
                marks = ",".join("?" * len(ids[i:i + 500]))
                rows += cls.db().execute(f"SELECT name, kind, area, lat, lon, rank FROM places WHERE id IN ({marks})", ids[i:i + 500]).fetchall()
        except sqlite3.Error as e:
            log.warning("place search failed: %s", e)
            return []

        def score(r):
            s = r[5]
            if " ".join(ABBREV.get(w, w) for w in re.findall(r"[a-z0-9]+", r[0].lower())) == " ".join(text):
                s += 40
            if near:
                s -= 9 * math.log1p(distance_m(near["lat"], near["lon"], r[3], r[4]) / 1000)
            return -s
        return [place(r[0], r[1], r[2], r[3], r[4], "offline") for r in sorted(rows, key=score)[:limit]]


    @classmethod
    def nearby(cls, lat, lon, kinds=None, radius_m=15000, limit=5):
        """Named places closest to a point (optionally only these kinds), nearest first."""
        dlat = radius_m / 111000
        dlon = dlat / max(0.2, math.cos(math.radians(lat)))
        sql = "SELECT name, kind, area, lat, lon FROM places WHERE lat BETWEEN ? AND ? AND lon BETWEEN ? AND ?"
        args = [lat - dlat, lat + dlat, lon - dlon, lon + dlon]
        if kinds:
            sql += f" AND kind IN ({','.join('?' * len(kinds))})"
            args += list(kinds)
        else:
            sql += " AND kind NOT IN ('road', 'address')"
        try:
            rows = cls.db().execute(sql, args).fetchall()
        except sqlite3.Error as e:
            log.warning("nearby search failed: %s", e)
            return []
        rows.sort(key=lambda r: distance_m(lat, lon, r[3], r[4]))
        out = []
        for r in rows[:limit]:
            p = place(r[0], r[1], r[2], r[3], r[4], "offline")
            p["distance_m"] = round(distance_m(lat, lon, r[3], r[4]))
            out.append(p)
        return out


def place(name, kind, area, lat, lon, source):
    return {"name": name, "kind": kind.replace("_", " "), "area": area, "lat": lat, "lon": lon, "source": source}


def photon(query, near, limit=6):
    q = {"q": query, "limit": limit, "lang": "en"}
    if near:
        q.update(lat=near["lat"], lon=near["lon"])
    url = setting("NAV_PHOTON_URL") + "?" + urllib.parse.urlencode(q)
    out = []
    for f in http_json(url, timeout=3).get("features", []):
        p, (lon, lat) = f["properties"], f["geometry"]["coordinates"]
        name = p.get("name") or " ".join(x for x in (p.get("housenumber"), p.get("street")) if x)
        area = ", ".join(x for x in (p.get("city"), p.get("state")) if x)
        if name:
            out.append(place(name, p.get("osm_value") or "place", area, lat, lon, "online"))
    return out


def search(query, limit=10):
    near = search_centre()
    found = []
    if may_go_online():
        try:
            found = photon(query, near)
        except Exception as e:  # any failure just means we use the offline data
            log.info("online search unavailable: %s", e)
    seen = {(r["name"].lower(), round(r["lat"], 2), round(r["lon"], 2)) for r in found}
    local = [r for r in Places.search(query, near, limit) if (r["name"].lower(), round(r["lat"], 2), round(r["lon"], 2)) not in seen]
    if near:
        for r in found + local:
            r["distance_m"] = round(distance_m(near["lat"], near["lon"], r["lat"], r["lon"]))
        # Nobody searching near here wants the Wawa in Nigeria, unless nothing closer exists.
        close = [r for r in found if r["distance_m"] < FAR_M]
        found = close if close or local else found
    results = found + local
    if near:
        results.sort(key=lambda r: r["distance_m"] > FAR_M)
    return results[:limit]


# ---------------------------------------------------------------- routing
def decode_polyline(s, precision=6):
    coords, lat, lon, i, f = [], 0, 0, 0, 10 ** precision
    while i < len(s):
        for which in (0, 1):
            shift = result = 0
            while True:
                b = ord(s[i]) - 63
                i += 1
                result |= (b & 0x1f) << shift
                shift += 5
                if b < 0x20:
                    break
            delta = ~(result >> 1) if result & 1 else result >> 1
            if which == 0:
                lat += delta
            else:
                lon += delta
        coords.append((lat / f, lon / f))
    return coords


class Router:
    actor = None
    lock = threading.Lock()

    @classmethod
    def valhalla(cls, start, end, heading=None):
        with cls.lock:
            if cls.actor is None:
                import valhalla
                cls.actor = valhalla.Actor(valhalla.get_config(tile_extract=data_path("valhalla_tiles.tar"), tile_dir="", verbose=False))
        begin = {"lat": start["lat"], "lon": start["lon"]}
        if heading is not None:
            begin.update(heading=heading, heading_tolerance=60)
        out = cls.actor.route({"locations": [begin, {"lat": end["lat"], "lon": end["lon"]}], "costing": "auto",
                               "units": "kilometers", "directions_options": {"units": "kilometers"}})
        if isinstance(out, str):
            out = json.loads(out)
        shape, steps, offset = [], [], 0
        for leg in out["trip"]["legs"]:
            pts = decode_polyline(leg["shape"])
            for m in leg["maneuvers"]:
                steps.append({"text": m["instruction"], "verbal": m.get("verbal_pre_transition_instruction") or m["instruction"],
                              "type": m["type"], "at": offset + m["begin_shape_index"],
                              "street": (m.get("street_names") or [""])[0]})
            shape += pts
            offset += len(pts)
        s = out["trip"]["summary"]
        return {"shape": shape, "steps": steps, "distance_m": s["length"] * 1000, "duration_s": s["time"], "source": "offline"}

    @staticmethod
    def osrm(start, end):
        url = (f"{setting('NAV_OSRM_URL')}/route/v1/driving/{start['lon']},{start['lat']};{end['lon']},{end['lat']}"
               "?overview=full&geometries=polyline6&steps=true")
        r = http_json(url, timeout=10)["routes"][0]
        shape = decode_polyline(r["geometry"])
        steps = []
        for step in r["legs"][0]["steps"]:
            man, name = step["maneuver"], step.get("name") or ""
            kind, mod = man.get("type", ""), man.get("modifier", "")
            if kind == "arrive":
                text = "You have arrived at your destination."
            elif kind == "depart":
                text = f"Head out on {name}." if name else "Head out."
            else:
                text = " ".join(x for x in ({"continue": "Continue", "merge": "Merge", "roundabout": "Take the roundabout",
                                             "off ramp": "Take the exit", "on ramp": "Take the ramp", "fork": "Keep"}.get(kind, "Turn"), mod) if x)
                text += f" onto {name}." if name else "."
            lat, lon = man["location"][1], man["location"][0]
            at = min(range(len(shape)), key=lambda i: abs(shape[i][0] - lat) + abs(shape[i][1] - lon))
            steps.append({"text": text, "verbal": text, "type": 4 if kind == "arrive" else 0, "at": at, "street": name})
        return {"shape": shape, "steps": steps, "distance_m": r["distance"], "duration_s": r["duration"], "source": "online"}


def route(start, end, heading=None):
    """Offline roads first; online when they can't reach (outside the built region)."""
    try:
        return Router.valhalla(start, end, heading)
    except Exception as e:
        log.info("offline route failed: %s", e)
    if may_go_online():
        return Router.osrm(start, end)
    raise RuntimeError("no route: that's outside the offline map and there's no internet")


def preview(r):
    return {"shape": r["shape"], "steps": [{"text": s["text"]} for s in r["steps"]], "distance_m": r["distance_m"],
            "duration_s": r["duration_s"], "source": r["source"]}


# ---------------------------------------------------------------- following a route
class Trip:
    route = None
    dest = None
    index = 0           # our place along the shape
    cumulative = []     # metres from the start at each shape point
    step = 1            # the upcoming step
    said = set()
    off_count = 0
    rerouting = False
    last_reroute = 0
    to_step_m = None
    remaining_m = None
    lock = threading.RLock()

    @classmethod
    def begin(cls, r, dest):
        with cls.lock:
            cls.route, cls.dest = r, dest
            cls.index, cls.step, cls.off_count = 0, 1, 0
            cls.said = set()
            total, cls.cumulative = 0.0, [0.0]
            pts = r["shape"]
            for a, b in zip(pts, pts[1:]):
                total += distance_m(a[0], a[1], b[0], b[1])
                cls.cumulative.append(total)
            cls.remaining_m = total
            cls.to_step_m = cls.cumulative[r["steps"][1]["at"]] if len(r["steps"]) > 1 else total

    @classmethod
    def stop(cls):
        with cls.lock:
            cls.route = cls.dest = None

    @classmethod
    def on_fix(cls, fix):
        with cls.lock:
            r = cls.route
            if not r:
                return
            pts = r["shape"]
            # Look a little behind and well ahead of where we were.
            lo, hi = max(0, cls.index - 5), min(len(pts) - 1, cls.index + 300)
            best, best_d = cls.index, 1e12
            for i in range(lo, hi + 1):
                d = distance_m(fix["lat"], fix["lon"], pts[i][0], pts[i][1])
                if d < best_d:
                    best, best_d = i, d
            cls.index = best
            total = cls.cumulative[-1]
            cls.remaining_m = max(0.0, total - cls.cumulative[best])
            if distance_m(fix["lat"], fix["lon"], pts[-1][0], pts[-1][1]) < ARRIVED_M:
                name = cls.dest.get("name") or "your destination"
                try:
                    history_store.Store(STATE_DIR).event("arrival", name, {"lat": fix["lat"], "lon": fix["lon"]})
                except Exception:
                    log.warning("could not record arrival", exc_info=True)
                cls.stop()
                speak(f"You have arrived at {name}.")
                return
            # A long gap between shape points can read as off-route: measure to the segment's points only past a margin.
            if best_d > OFF_ROUTE_M + 40:
                cls.off_count += 1
            else:
                cls.off_count = 0
            if cls.off_count >= OFF_ROUTE_FIXES and not cls.rerouting and time.time() - cls.last_reroute > 15:
                cls.rerouting = True
                threading.Thread(target=cls.reroute, args=(fix,), daemon=True).start()
                return
            steps = r["steps"]
            while cls.step < len(steps) - 1 and steps[cls.step]["at"] <= best:
                cls.step += 1
                cls.said = set()
            if cls.step >= len(steps):
                return
            cls.to_step_m = max(0.0, cls.cumulative[min(steps[cls.step]["at"], len(pts) - 1)] - cls.cumulative[best])
            cls.prompt(steps[cls.step], fix)

    @classmethod
    def prompt(cls, step, fix):
        """Says each turn a few times as it gets closer: early on fast roads, then near, then now."""
        d, fast = cls.to_step_m, fix["speed"] > 20
        marks = [("far", 3200 if fast else 800), ("near", 800 if fast else 300), ("now", 250 if fast else 80)]
        for name, at in marks:
            if d <= at and name not in cls.said:
                # Skip the earlier prompts when we're already past them (a turn right after the last one).
                for other, _ in marks:
                    cls.said.add(other)
                    if other == name:
                        break
                speak(step["verbal"] if name == "now" else f"In {say_distance(d)}, {lower_first(step['verbal'])}")
                break

    @classmethod
    def reroute(cls, fix):
        try:
            dest = cls.dest
            if not dest:
                return
            speak("Finding a new route.")
            r = route(fix, dest, fix.get("track"))
            if cls.dest is dest:
                cls.begin(r, dest)
        except Exception as e:
            log.warning("reroute failed: %s", e)
        finally:
            cls.rerouting = False
            cls.last_reroute = time.time()

    @classmethod
    def state(cls):
        with cls.lock:
            r = cls.route
            if not r:
                return None
            total, rem = cls.cumulative[-1], cls.remaining_m
            left = r["duration_s"] * (rem / total) if total else 0
            step = r["steps"][cls.step] if cls.step < len(r["steps"]) else r["steps"][-1]
            return {"dest": cls.dest, "step": {"text": step["text"], "street": step.get("street"), "type": step.get("type")},
                    "to_step_m": cls.to_step_m, "remaining_m": rem, "remaining_s": left, "eta": time.time() + left,
                    "source": r["source"], "rerouting": cls.rerouting, "index": cls.index}


def lower_first(s):
    return s[:1].lower() + s[1:] if s[:1].isupper() and not s[:2].isupper() else s


# ---------------------------------------------------------------- API
def coverage():
    """The offline map's west, south, east and north edges, from its manifest."""
    try:
        for line in open(data_path("manifest.txt"), encoding="utf-8"):
            if line.startswith("bbox:"):
                return [float(x) for x in line.split(":", 1)[1].split(",")]
    except (OSError, ValueError):
        pass
    return None


def state():
    fix = Gps.current()
    return {"gps": {"device": Gps.device, "fix": fix, "last": Gps.last}, "trip": Trip.state(),
            "data": {"offline": os.path.exists(data_path("places.db")) and os.path.exists(data_path("valhalla_tiles.tar")),
                     "map": os.path.exists(data_path("map.pmtiles")), "bbox": coverage()},
            "online": may_go_online(), "imperial": imperial()}


@api.get("/state")
def get_state(req):
    return state()


@api.get("/nearby")
def get_nearby(req):
    """?lat=&lon= (default: where the car is or was last) &kinds=fuel,cafe &limit=5"""
    try:
        pos = {"lat": float(req.query["lat"]), "lon": float(req.query["lon"])} if "lat" in req.query else (Gps.current() or Gps.last)
    except ValueError:
        return 400, {"error": "bad position"}
    if not pos:
        return 409, {"error": "no position yet: the GPS hasn't had a fix"}
    kinds = [k for k in req.query.get("kinds", "").split(",") if k]
    return {"near": {"lat": pos["lat"], "lon": pos["lon"]},
            "results": Places.nearby(pos["lat"], pos["lon"], kinds, int(req.query.get("radius", 15000)), int(req.query.get("limit", 5)))}


@api.get("/route")
def get_route(req):
    """The route line for drawing, separate from /state because it's big."""
    with Trip.lock:
        return {"shape": Trip.route["shape"] if Trip.route else None}


@api.get("/search")
def get_search(req):
    q = req.query.get("q", "").strip()
    return {"results": search(q) if q else []}


def destination(body):
    try:
        return {"lat": float(body["lat"]), "lon": float(body["lon"]), "name": str(body.get("name") or "")}
    except (KeyError, TypeError, ValueError):
        return None


@api.post("/preview")
def post_preview(req):
    dest, start = destination(req.body), Gps.position()
    if not dest:
        return 400, {"error": "a destination is needed"}
    if not start:
        return 409, {"error": "no position yet: the GPS hasn't had a fix"}
    try:
        return preview(route(start, dest, (Gps.current() or {}).get("track")))
    except Exception as e:
        return 502, {"error": str(e)}


@api.post("/start")
def post_start(req):
    dest, fix = destination(req.body), Gps.current()
    if not dest:
        return 400, {"error": "a destination is needed"}
    start = fix or Gps.last
    if not start:
        return 409, {"error": "no position yet: the GPS hasn't had a fix"}
    try:
        r = route(start, dest, (fix or {}).get("track"))
    except Exception as e:
        return 502, {"error": str(e)}
    Trip.begin(r, dest)
    try:
        memory.record_trip(dest["name"] or "there", dest["lat"], dest["lon"])   # to learn the usual trips
    except Exception as e:
        log.warning("couldn't record the trip: %s", e)
    first = r["steps"][0]["verbal"] if r["steps"] else ""
    return {"ok": True, "live": bool(fix), "distance": say_distance(r["distance_m"]), "duration": say_duration(r["duration_s"]), "first": first,
            "trip": Trip.state()}


@api.post("/stop")
def post_stop(req):
    Trip.stop()
    return {"ok": True}


def main():
    Gps.last = read_json(POS_FILE, None)
    threading.Thread(target=Gps.run, daemon=True).start()
    log.info("ready")
    api.serve(setting("NAV_PORT"))


if __name__ == "__main__":
    main()
