"""What Jarvis remembers, kept on the Pi in STATE_DIR/memory.db.

  facts     things the driver asked it to remember ("remember that ...")
  places    named spots saved from the GPS ("remember this place as the gym")
  trips     every navigation started, to learn the usual trips by day and hour
  talk      recent questions and answers, so a conversation can carry on later
  kv        the driver's name and other single values

The brain uses it for intents, the LLM context and the greeting; nav records
trips; the web page lists and deletes entries. "memory": "off" in the
dashboard settings stops new talk and trips being kept.
"""
import datetime
import os
import re
import sqlite3
import threading
import time

from .common import STATE_DIR, read_json

DB_FILE = os.path.join(STATE_DIR, "memory.db")
PREFS_FILE = os.path.join(STATE_DIR, "dash.json")
TALK_KEEP = 200          # exchanges kept
CARRY_ON_S = 3 * 86400   # older talk isn't fed back to the LLM
_local = threading.local()


def db():
    if getattr(_local, "db", None) is None:
        con = sqlite3.connect(DB_FILE, timeout=10)
        con.row_factory = sqlite3.Row
        con.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS facts(id INTEGER PRIMARY KEY, text TEXT NOT NULL, created REAL);
            CREATE TABLE IF NOT EXISTS places(id INTEGER PRIMARY KEY, name TEXT UNIQUE, lat REAL, lon REAL, created REAL);
            CREATE TABLE IF NOT EXISTS trips(id INTEGER PRIMARY KEY, time REAL, weekday INTEGER, hour INTEGER,
                                             name TEXT, lat REAL, lon REAL);
            CREATE TABLE IF NOT EXISTS talk(id INTEGER PRIMARY KEY, time REAL, said TEXT, reply TEXT);
            CREATE TABLE IF NOT EXISTS kv(key TEXT PRIMARY KEY, value TEXT);
        """)
        _local.db = con
    return _local.db


def pref(key):
    return (read_json(PREFS_FILE, {}) or {}).get(key, "on") != "off"


def enabled():
    return pref("memory")


# ---------------------------------------------------------------- name
def get(key, default=""):
    row = db().execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def put(key, value):
    with db() as con:
        con.execute("INSERT OR REPLACE INTO kv VALUES(?,?)", (key, value))


def name():
    return get("name")


def set_name(value):
    value = " ".join(w.capitalize() for w in value.split()[:3])
    put("name", value)
    return value


# ---------------------------------------------------------------- facts
def second_person(text):
    """'my wife's birthday is May 3' -> 'your wife's birthday is May 3', for saying it back."""
    swaps = {"i": "you", "i'm": "you're", "my": "your", "me": "you", "mine": "yours", "myself": "yourself",
             "am": "are", "i've": "you've", "i'll": "you'll", "i'd": "you'd"}
    return " ".join(swaps.get(w.lower(), w) for w in text.split())


PROPER = {w.lower(): w for w in "I January February March April June July August September October November December "
           "Monday Tuesday Wednesday Thursday Friday Saturday Sunday".split()}


def remember(text):
    # Speech arrives in lower case: put back the capitals that matter when it's shown or read.
    text = " ".join(PROPER.get(w, w) for w in text.strip().rstrip(".").split())
    with db() as con:
        cur = con.execute("INSERT INTO facts(text, created) VALUES(?,?)", (text, time.time()))
    return cur.lastrowid


def facts(limit=50):
    return [dict(r) for r in db().execute("SELECT id, text, created FROM facts ORDER BY id DESC LIMIT ?", (limit,))]


def forget_matching(words):
    """Deletes the facts that contain every given word; returns what was removed."""
    words = [w for w in re.findall(r"[a-z0-9']+", words.lower()) if w not in ("the", "a", "an", "about", "that", "my")]
    if not words:
        return []
    gone = [f for f in facts(500) if all(w in f["text"].lower() for w in words)]
    with db() as con:
        con.executemany("DELETE FROM facts WHERE id=?", [(f["id"],) for f in gone])
    return gone


def forget_last():
    row = db().execute("SELECT id, text FROM facts ORDER BY id DESC LIMIT 1").fetchone()
    if row:
        with db() as con:
            con.execute("DELETE FROM facts WHERE id=?", (row["id"],))
    return dict(row) if row else None


def forget(kind, item_id):
    table = {"fact": "facts", "place": "places", "trips": "trips", "talk": "talk"}.get(kind)
    if not table or (item_id is None and kind in ("fact", "place")):   # trips and talk are only cleared whole
        return False
    with db() as con:
        if item_id is None:
            con.execute(f"DELETE FROM {table}")
        else:
            con.execute(f"DELETE FROM {table} WHERE id=?", (int(item_id),))
    return True


def forget_everything():
    with db() as con:
        for table in ("facts", "places", "trips", "talk", "kv"):
            con.execute(f"DELETE FROM {table}")


# ---------------------------------------------------------------- places
def clean_place(text):
    return re.sub(r"^(?:the|my) ", "", text.strip().lower()).strip()


def save_place(label, lat, lon):
    label = clean_place(label)
    with db() as con:
        con.execute("INSERT OR REPLACE INTO places(name, lat, lon, created) VALUES(?,?,?,?)", (label, lat, lon, time.time()))
    return label


def place(label):
    row = db().execute("SELECT * FROM places WHERE name=?", (clean_place(label),)).fetchone()
    return dict(row) if row else None


def places():
    return [dict(r) for r in db().execute("SELECT id, name, lat, lon FROM places ORDER BY name")]


# ---------------------------------------------------------------- trips
def record_trip(dest_name, lat, lon, when=None):
    if not enabled():
        return
    t = datetime.datetime.fromtimestamp(when or time.time())
    with db() as con:
        con.execute("INSERT INTO trips(time, weekday, hour, name, lat, lon) VALUES(?,?,?,?,?,?)",
                    (t.timestamp(), t.weekday(), t.hour, dest_name, lat, lon))


def usual_trip(when=None, here=None):
    """The place usually driven to at this time on this kind of day (weekday or weekend):
    at least twice, within an hour, in the last 60 days. None if there's no habit yet."""
    t = datetime.datetime.fromtimestamp(when or time.time())
    weekend = t.weekday() >= 5
    since = t.timestamp() - 60 * 86400
    counts = {}
    for r in db().execute("SELECT * FROM trips WHERE time > ?", (since,)):
        if (r["weekday"] >= 5) != weekend or min(abs(r["hour"] - t.hour), 24 - abs(r["hour"] - t.hour)) > 1:
            continue
        key = (round(r["lat"], 3), round(r["lon"], 3))
        c = counts.setdefault(key, {"name": r["name"], "lat": r["lat"], "lon": r["lon"], "n": 0})
        c["n"] += 1
    best = max(counts.values(), key=lambda c: c["n"], default=None)
    if not best or best["n"] < 2:
        return None
    if here and abs(here["lat"] - best["lat"]) < 0.003 and abs(here["lon"] - best["lon"]) < 0.004:
        return None   # already there
    return best


def trip_summary(limit=6):
    rows = db().execute("SELECT name, lat, lon, COUNT(*) AS n, MAX(time) AS last FROM trips "
                        "GROUP BY round(lat, 3), round(lon, 3) ORDER BY n DESC, last DESC LIMIT ?", (limit,))
    return [dict(r) for r in rows]


# ---------------------------------------------------------------- talk
def log_talk(said, reply):
    if not enabled() or not said or not reply:
        return
    with db() as con:
        con.execute("INSERT INTO talk(time, said, reply) VALUES(?,?,?)", (time.time(), said, reply))
        con.execute("DELETE FROM talk WHERE id <= (SELECT MAX(id) FROM talk) - ?", (TALK_KEEP,))


def recent_talk(n=4, within_s=CARRY_ON_S):
    rows = db().execute("SELECT time, said, reply FROM talk WHERE time > ? ORDER BY id DESC LIMIT ?",
                        (time.time() - within_s, n)).fetchall()
    return [dict(r) for r in reversed(rows)]


def last_talk_before(t):
    row = db().execute("SELECT time, said, reply FROM talk WHERE time < ? ORDER BY id DESC LIMIT 1", (t,)).fetchone()
    return dict(row) if row else None


# ---------------------------------------------------------------- for the LLM
def context():
    """(extra system text, earlier messages) to give the LLM."""
    if not enabled():
        return "", []
    lines = []
    if name():
        lines.append(f"The driver's name is {name()}.")
    fs = facts(15)
    if fs:
        lines.append("Things the driver asked you to remember (in their words): " + "; ".join(f["text"] for f in reversed(fs)) + ".")
    ps = places()
    if ps:
        lines.append("Saved places: " + ", ".join(p["name"] for p in ps) + ".")
    usual = trip_summary(3)
    if usual:
        lines.append("Places they often drive to: " + ", ".join(t["name"] for t in usual if t["name"]) + ".")
    messages = []
    for t in recent_talk():
        messages += [{"role": "user", "content": t["said"]}, {"role": "assistant", "content": t["reply"]}]
    return " ".join(lines), messages


def summary():
    return {"name": name(), "facts": facts(), "places": places(), "trips": trip_summary(),
            "talk": recent_talk(20, 30 * 86400), "enabled": enabled(), "greeting": pref("greeting")}
