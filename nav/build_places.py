"""Turns an OpenStreetMap export (GeoJSON lines) into the offline place search database."""
import json
import re
import sqlite3
import sys

ABBREV = {"st": "street", "ave": "avenue", "av": "avenue", "rd": "road", "dr": "drive", "blvd": "boulevard", "ln": "lane",
          "ct": "court", "pl": "place", "hwy": "highway", "pkwy": "parkway", "tpke": "turnpike", "n": "north", "s": "south",
          "e": "east", "w": "west", "mt": "mount", "ft": "fort", "pa": "pennsylvania", "nj": "new jersey"}
PLACE_RANK = {"city": 90, "town": 70, "suburb": 50, "village": 50, "borough": 50, "neighbourhood": 35, "hamlet": 30, "locality": 15}
CELL = 0.1  # degrees: the grid for finding the nearest town


def norm(text):
    words = re.findall(r"[a-z0-9]+", text.lower().replace("'", ""))
    return " ".join(ABBREV.get(w, w) for w in words)


def centre(geom):
    t, c = geom["type"], geom["coordinates"]
    if t == "Point":
        return c
    if t == "LineString":
        return c[len(c) // 2]
    while isinstance(c[0][0], list):
        c = c[0]
    return [sum(p[0] for p in c) / len(c), sum(p[1] for p in c) / len(c)]


def features(src):
    for line in open(src, encoding="utf-8"):
        f = json.loads(line.lstrip("\x1e"))
        yield f.get("properties") or {}, f["geometry"]


def flush(db, rows):
    db.executemany("INSERT INTO places VALUES(?,?,?,?,?,?,?,?)", rows)
    db.executemany("INSERT INTO search(rowid, text) VALUES(?,?)", [(r[0], norm(f"{r[1]} {r[3]} {r[4]}")) for r in rows])
    db.commit()
    rows.clear()


def main(src, dst):
    db = sqlite3.connect(dst)
    db.executescript("""
        DROP TABLE IF EXISTS places; DROP TABLE IF EXISTS search;
        CREATE TABLE places(id INTEGER PRIMARY KEY, name TEXT, kind TEXT, area TEXT, state TEXT, lat REAL, lon REAL, rank INTEGER);
        CREATE VIRTUAL TABLE search USING fts5(text, content='', prefix='2 3 4', tokenize='unicode61');
    """)
    towns = {}
    for p, geom in features(src):
        if p.get("place") in PLACE_RANK and p.get("name"):
            lon, lat = centre(geom)
            towns.setdefault((int(lat / CELL), int(lon / CELL)), []).append((lat, lon, p["name"], PLACE_RANK[p["place"]]))

    def town_near(lat, lon):
        best, best_d = "", 1e9
        cy, cx = int(lat / CELL), int(lon / CELL)
        for y in range(cy - 2, cy + 3):
            for x in range(cx - 2, cx + 3):
                for tlat, tlon, name, rank in towns.get((y, x), ()):
                    d = ((tlat - lat) ** 2 + ((tlon - lon) * 0.77) ** 2) / (rank * rank)
                    if d < best_d:
                        best, best_d = name, d
        return best

    seen, rows, n = set(), [], 0
    for p, geom in features(src):
        lon, lat = centre(geom)
        area = p.get("addr:city") or ""
        state = p.get("addr:state") or ""
        if p.get("place") in PLACE_RANK and p.get("name"):
            name, kind, rank = p["name"], p["place"], PLACE_RANK[p["place"]]
        elif p.get("highway"):
            if not p.get("name"):
                continue
            # A long road is many pieces: keep one per few miles.
            key = (norm(p["name"]), round(lat, 1), round(lon, 1))
            if key in seen:
                continue
            seen.add(key)
            name, kind, rank = p["name"], "road", 10
        elif p.get("name"):
            kind = p.get("amenity") or p.get("shop") or p.get("tourism") or p.get("leisure") or p.get("office") or \
                p.get("healthcare") or p.get("historic") or p.get("aeroway") or p.get("railway") or "place"
            name, rank = p["name"], 25
            if p.get("addr:housenumber") and p.get("addr:street"):
                area = f'{p["addr:housenumber"]} {p["addr:street"]}, {area or town_near(lat, lon)}'
        elif p.get("addr:housenumber") and p.get("addr:street"):
            name, kind, rank = f'{p["addr:housenumber"]} {p["addr:street"]}', "address", 20
        else:
            continue
        area = area or (town_near(lat, lon) if kind not in PLACE_RANK else "")
        n += 1
        rows.append((n, name, kind, area, state, round(lat, 6), round(lon, 6), rank))
        if len(rows) >= 50000:
            flush(db, rows)
    flush(db, rows)
    db.execute("INSERT INTO search(search) VALUES('optimize')")
    db.commit()
    db.execute("VACUUM")
    db.close()
    print(f"{n} places")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
