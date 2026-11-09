"""Bounded local vehicle history. Pure stdlib; existing trip/memory databases are read-only."""
import json
import math
import sqlite3
import time
from contextlib import contextmanager, closing
from pathlib import Path

FIELDS = ("speed_kmh", "rpm", "coolant_c", "battery_v", "fuel_pct", "maf_gs", "lat", "lon")
RETENTION_DAYS = 90
MAX_SAMPLES = 100000
_SCHEMA_READY = set()  # database paths already set up in this process


def number(value):
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else None


class Store:
    def __init__(self, root):
        self.root = Path(root)
        self.path = self.root / "vehicle-history.db"

    def enabled(self):
        try:
            return json.loads((self.root / "dash.json").read_text()).get("history", "on") != "off"
        except (OSError, ValueError, AttributeError):
            return True

    @contextmanager
    def connect(self):
        self.root.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(self.path, timeout=5)
        con.row_factory = sqlite3.Row
        if str(self.path) not in _SCHEMA_READY:
            self.path.chmod(0o600)
            con.executescript("""PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS samples(id INTEGER PRIMARY KEY, time REAL NOT NULL,
                speed_kmh REAL,rpm REAL,coolant_c REAL,battery_v REAL,fuel_pct REAL,maf_gs REAL,lat REAL,lon REAL);
            CREATE INDEX IF NOT EXISTS sample_time ON samples(time);
            CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY,time REAL NOT NULL,kind TEXT NOT NULL,
                title TEXT NOT NULL,detail TEXT NOT NULL,unique_key TEXT UNIQUE);
            CREATE INDEX IF NOT EXISTS event_time ON events(time);""")
            _SCHEMA_READY.add(str(self.path))
        try:
            with con:
                yield con
        finally:
            con.close()

    def sample(self, data, gps=None, now=None):
        if not self.enabled():
            return False
        now = time.time() if now is None else now
        vals = {k: number(data.get(k)) for k in FIELDS}
        vals.update(lat=None, lon=None)
        gps = gps or {}
        if number(gps.get("time")) is not None and -2 <= now-gps["time"] < 15:
            lat, lon = number(gps.get("lat")), number(gps.get("lon"))
            if lat is not None and lon is not None and -90 <= lat <= 90 and -180 <= lon <= 180:
                vals.update(lat=lat, lon=lon)
        with self.connect() as con:
            con.execute("INSERT INTO samples(time," + ",".join(FIELDS) + ") VALUES(" + ",".join("?" for _ in range(9)) + ")", (now, *(vals[k] for k in FIELDS)))
        return True

    def event(self, kind, title, detail=None, unique_key=None, now=None):
        if not self.enabled():
            return False
        with self.connect() as con:
            con.execute("INSERT OR IGNORE INTO events(time,kind,title,detail,unique_key) VALUES(?,?,?,?,?)",
                        (time.time() if now is None else now, str(kind)[:40], str(title)[:160], json.dumps(detail or {}, allow_nan=False), unique_key))
        return True

    def prune(self, now=None):
        cutoff = (time.time() if now is None else now) - RETENTION_DAYS * 86400
        with self.connect() as con:
            con.execute("DELETE FROM samples WHERE time<?", (cutoff,))
            con.execute("DELETE FROM events WHERE time<?", (cutoff,))
            con.execute("DELETE FROM samples WHERE id NOT IN (SELECT id FROM samples ORDER BY id DESC LIMIT ?)", (MAX_SAMPLES,))
            con.execute("DELETE FROM events WHERE id NOT IN (SELECT id FROM events ORDER BY id DESC LIMIT 5000)")

    def trips(self):
        db = self.root / "trips.db"
        if not db.exists():
            return []
        try:
            with closing(sqlite3.connect(db.as_uri()+"?mode=ro", uri=True)) as con:
                con.row_factory = sqlite3.Row
                return [dict(r) for r in con.execute("SELECT * FROM trips ORDER BY start DESC LIMIT 30")]
        except sqlite3.Error:
            return []

    def points(self, start, end, limit=600):
        with self.connect() as con:
            rows = [dict(r) for r in con.execute("SELECT time,"+",".join(FIELDS)+" FROM samples WHERE time BETWEEN ? AND ? ORDER BY time,id", (start, end))]
        if len(rows) <= limit:
            return rows
        indexes = sorted({round(i*(len(rows)-1)/(limit-1)) for i in range(limit)})
        return [rows[i] for i in indexes]

    def overview(self, trip_id=None):
        now = time.time()
        trips = self.trips()
        trip = next((t for t in trips if t["id"] == trip_id), None) if trip_id is not None else None
        if trip_id is not None and trip is None:
            raise KeyError("Trip not found")
        start, end = (trip["start"], trip["end"] or now) if trip else (now-86400, now)
        points = self.points(start, end)
        with self.connect() as con:
            rows = con.execute("SELECT id,time,kind,title,detail FROM events ORDER BY time DESC,id DESC LIMIT 80").fetchall()
            count = con.execute("SELECT COUNT(*) FROM samples").fetchone()[0]
        events = [{**dict(r), "detail": json.loads(r["detail"])} for r in rows]
        return {"enabled": self.enabled(), "retention_days": RETENTION_DAYS, "sample_count": count,
                "trips": trips, "trip": trip, "points": points, "events": events,
                "arrival": next((e for e in events if e["kind"] == "arrival"), None),
                "fuel_note": "Fuel and economy are estimates from mass airflow, not measured fuel delivery."}

    def service_events(self):
        db = self.root / "memory.db"
        if not db.exists() or not self.enabled():
            return
        try:
            with closing(sqlite3.connect(db.as_uri()+"?mode=ro", uri=True)) as con:
                row = con.execute("SELECT value FROM kv WHERE key='service'").fetchone()
            done = json.loads(row[0] if row else "{}").get("done", {})
            for name, item in done.items():
                stamp = number(item.get("time"))
                if stamp and stamp > time.time()-RETENTION_DAYS*86400:
                    self.event("service", name + " recorded", {"odometer_km": number(item.get("km"))}, "service:"+name+":"+str(stamp), stamp)
        except (sqlite3.Error, ValueError, AttributeError, TypeError):
            return
