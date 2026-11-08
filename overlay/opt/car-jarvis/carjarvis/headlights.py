"""Normalize a headlight reading from a verified OBD decoder; never infer it.

The current standard-PID reader has no verified Mazda headlight decoder, so its
reading is None. A future verified decoder may populate Car.headlights with a
strict boolean on value, verified=True, source='obd', and a Unix timestamp.
"""
import math
import time

MAX_AGE = 5.0

def snapshot(reading, connected, now=None):
    unknown = {"on": None, "verified": False, "source": "obd", "age_s": None,
               "reason": "No verified headlight signal from OBD"}
    if not isinstance(reading, dict) or reading.get("verified") is not True or reading.get("source") != "obd" or type(reading.get("on")) is not bool:
        return unknown
    timestamp = reading.get("timestamp")
    if type(timestamp) not in (int, float) or not math.isfinite(timestamp):
        return unknown
    age = (time.time() if now is None else now) - timestamp
    if not math.isfinite(age) or age < 0:
        return unknown
    valid = connected and age <= MAX_AGE
    return {"on": reading["on"] if valid else None, "verified": True, "source": "obd",
            "age_s": round(age, 3), "reason": "" if valid else "Headlight signal stale or OBD disconnected"}
