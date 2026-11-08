"""jarvis-obd: reads the car through a Bluetooth (BLE) ELM327 OBD-II adapter
such as the Vgate iCar Pro, and logs trips.

- finds the adapter by OBD_ADDRESS, or by name, and keeps reconnecting (the
  adapter sleeps when the car is off)
- polls RPM, speed and airflow about once a second, and coolant, load, intake
  air, throttle, fuel level, ambient air and battery voltage every few seconds
- warns out loud about overheating and low voltage
- logs trips (distance, fuel, MPG) to /var/lib/car-jarvis/trips.db
- right after a remote start, sends "car's running" to your phone (ntfy)
- publishes the data to KUKSA as standard VSS signals (see kuksa.py), so AGL's
  home screen and dashboards show it

API on 127.0.0.1:OBD_PORT:
GET  /state          live data, connection status, current and last trip
GET  /dtc            read trouble codes (mode 03)
POST /clear          clear trouble codes (mode 04): {"confirm": true}
GET  /trips          recent trips
GET  /total          distance driven while Car Jarvis was listening (all trips plus this one)

Set OBD_SIM=1 to run against a built-in simulated car (for testing).
"""
import asyncio
import os
import sqlite3
import threading
import time
import urllib.request

from . import elm327, kuksa, headlights
from .common import STATE_DIR, Api, get_logger, local_url, online, setting, speak, try_json

log = get_logger("obd")
api = Api()
DB = os.path.join(STATE_DIR, "trips.db")
NAME_HINTS = ("vgate", "icar", "vlink", "v-link", "obd", "elm", "ios-vlink", "android-vlink")
# Known UART-style GATT layouts of ELM327 BLE adapters: (service, notify char, write char)
KNOWN_UUIDS = [
    ("0000fff0-0000-1000-8000-00805f9b34fb", "0000fff1-0000-1000-8000-00805f9b34fb", "0000fff2-0000-1000-8000-00805f9b34fb"),
    ("0000ffe0-0000-1000-8000-00805f9b34fb", "0000ffe1-0000-1000-8000-00805f9b34fb", "0000ffe1-0000-1000-8000-00805f9b34fb"),
    ("e7810a71-73ae-499d-8c15-faa9aef0c3f2", "bef8d6c9-9c21-4c9e-b632-bd58c1009f9f", "bef8d6c9-9c21-4c9e-b632-bd58c1009f9f"),
]


# ---------------------------------------------------------------- transports
class Transport:
    """One command at a time: the poller and API requests share the adapter."""
    _lock = None

    async def command(self, cmd, timeout=6.0):
        if self._lock is None:
            self._lock = asyncio.Lock()
        async with self._lock:
            return await self._command(cmd, timeout)


class BleTransport(Transport):
    """ELM327 over a BLE serial-style characteristic pair."""

    def __init__(self):
        self.client = None
        self.buf = ""
        self.prompt = asyncio.Event()
        self.write_char = None
        self.name = None

    async def connect(self):
        from bleak import BleakClient, BleakScanner
        address = setting("OBD_ADDRESS").strip()
        if not address:
            found = await BleakScanner.discover(timeout=8.0, return_adv=True)
            for dev, adv in found.values():
                name = (adv.local_name or dev.name or "").lower()
                if any(h in name for h in NAME_HINTS):
                    address, self.name = dev.address, adv.local_name or dev.name
                    break
            if not address:
                raise ConnectionError("no OBD adapter found (is the car on?)")
        self.client = BleakClient(address, timeout=20)
        await self.client.connect()
        notify = None
        for svc, n, w in KNOWN_UUIDS:
            if self.client.services.get_service(svc):
                notify, self.write_char = n, w
                break
        if not notify:  # unknown layout: first notify + first writable characteristic
            for svc in self.client.services:
                for ch in svc.characteristics:
                    if not notify and "notify" in ch.properties:
                        notify = ch.uuid
                    if not self.write_char and ({"write", "write-without-response"} & set(ch.properties)):
                        self.write_char = ch.uuid
        if not notify or not self.write_char:
            raise ConnectionError("the adapter has no serial characteristic")
        await self.client.start_notify(notify, self._on_data)
        self.name = self.name or address
        log.info("connected to %s", self.name)

    def _on_data(self, _char, data):
        self.buf += data.decode("ascii", errors="ignore")
        if ">" in self.buf:
            self.prompt.set()

    async def _command(self, cmd, timeout):
        self.buf = ""
        self.prompt.clear()
        payload = (cmd + "\r").encode()
        for i in range(0, len(payload), 20):  # BLE packets are small
            await self.client.write_gatt_char(self.write_char, payload[i:i + 20], response=False)
        try:
            await asyncio.wait_for(self.prompt.wait(), timeout)
        except asyncio.TimeoutError:
            raise ConnectionError(f"no answer to {cmd}")
        return [ln for ln in self.buf.replace(">", "").replace("\n", "\r").split("\r") if ln.strip()]

    @property
    def connected(self):
        return bool(self.client and self.client.is_connected)

    async def close(self):
        if self.client:
            try:
                await self.client.disconnect()
            except Exception:
                pass


class SimTransport(Transport):
    """A pretend car for tests: engine idling, then driving; two trouble codes."""

    def __init__(self):
        self.t0 = time.monotonic()
        self.codes = ["P0420", "P0456"]
        self.name = "simulated car"
        self.connected = True
        self.coolant = int(os.environ.get("OBD_SIM_COOLANT", "90"))

    async def connect(self):
        pass

    async def close(self):
        pass

    async def _command(self, cmd, timeout):
        t = time.monotonic() - self.t0
        speed = 0 if t < 3 else 60
        rpm = 800 if speed == 0 else 2200
        values = {"0C": f"{rpm * 4:04X}", "0D": f"{speed:02X}", "05": f"{self.coolant + 40:02X}",
                  "04": "4D", "0F": "41", "10": f"{(1200 if speed else 300):04X}", "11": "33",
                  "2F": "B3", "42": "3700", "46": "3C",
                  "00": "BE1FA813", "20": "90078015", "40": "FED08000"}
        if cmd.startswith("AT"):
            return ["12.6V"] if cmd == "ATRV" else (["A6"] if cmd == "ATDPN" else ["OK"])
        if cmd.startswith("01"):
            pid = cmd[2:4]
            return [f"41{pid}{values[pid]}"] if pid in values else ["NO DATA"]
        if cmd == "03":
            if not self.codes:
                return ["NO DATA"]
            data = "43" + f"{len(self.codes):02X}" + "".join(_code_hex(c) for c in self.codes)
            return ["00A", f"0:{data[:12]}", f"1:{data[12:]}"]
        if cmd == "04":
            self.codes = []
            return ["44"]
        return ["?"]


def _code_hex(code):
    first = "PCBU".index(code[0]) << 6 | int(code[1]) << 4 | int(code[2], 16)
    return f"{first:02X}{code[3:]}"


# ---------------------------------------------------------------- state
class Car:
    def __init__(self):
        self.lock = threading.Lock()
        self.data = {}
        self.headlights = None  # No verified Mazda decoder configured; never inferred from RPM, time or voltage.
        self.status = "starting"
        self.adapter = None
        self.supported = set()
        self.can = True
        self.last_update = 0.0
        self.warned = {}
        self.start_notified = False
        self.trip = None

    def snapshot(self):
        with self.lock:
            return {"status": self.status, "adapter": self.adapter, "data": dict(self.data),
                    "age_s": round(time.time() - self.last_update, 1) if self.last_update else None,
                    "trip": trip_summary(self.trip) if self.trip else None, "units": units(),
                    "kuksa": kuksa.PUBLISHER.status, "supported_pids": sorted(self.supported),
                    "headlights": headlights.snapshot(self.headlights, self.status == "connected")}


CAR = Car()
LOOP = None
TRANSPORT = None


def units():
    return "imperial" if setting("UNITS").lower() == "imperial" else "metric"


def db():
    con = sqlite3.connect(DB)
    con.execute("""CREATE TABLE IF NOT EXISTS trips (id INTEGER PRIMARY KEY, start REAL, end REAL,
        distance_km REAL, fuel_l REAL, max_coolant_c REAL, max_rpm INTEGER, max_speed_kmh INTEGER)""")
    return con


# ---------------------------------------------------------------- trips and MPG
GASOLINE_G_PER_L = 745.0
STOICH_AFR = 14.7


def fuel_rate_lph(maf_gs):
    """Fuel used per hour from mass airflow, for a gasoline engine."""
    return maf_gs * 3600 / (STOICH_AFR * GASOLINE_G_PER_L)


def mpg(distance_km, fuel_l):
    if fuel_l <= 0.001:
        return None
    return round((distance_km / 1.609344) / (fuel_l / 3.785411784), 1)


def l_per_100km(distance_km, fuel_l):
    if distance_km <= 0.01:
        return None
    return round(fuel_l / distance_km * 100, 1)


def trip_summary(trip):
    dur = (trip.get("end") or time.time()) - trip["start"]
    return {"start": trip["start"], "minutes": round(dur / 60, 1), "distance_km": round(trip["distance_km"], 2),
            "distance_mi": round(trip["distance_km"] / 1.609344, 2), "fuel_l": round(trip["fuel_l"], 3),
            "mpg": mpg(trip["distance_km"], trip["fuel_l"]), "l_per_100km": l_per_100km(trip["distance_km"], trip["fuel_l"]),
            "max_coolant_c": trip["max_coolant_c"], "max_rpm": trip["max_rpm"], "max_speed_kmh": trip["max_speed_kmh"]}


def update_trip(d, dt):
    rpm = d.get("rpm") or 0
    if rpm > 0 and not CAR.trip:
        CAR.trip = {"start": time.time(), "end": None, "distance_km": 0.0, "fuel_l": 0.0,
                    "max_coolant_c": None, "max_rpm": 0, "max_speed_kmh": 0, "last_running": time.time()}
        log.info("trip started")
    t = CAR.trip
    if not t:
        return
    if rpm > 0:
        t["last_running"] = time.time()
        t["distance_km"] += (d.get("speed_kmh") or 0) * dt / 3600
        if d.get("maf_gs") is not None:
            t["fuel_l"] += fuel_rate_lph(d["maf_gs"]) * dt / 3600
        t["max_rpm"] = max(t["max_rpm"], rpm)
        t["max_speed_kmh"] = max(t["max_speed_kmh"], d.get("speed_kmh") or 0)
        if d.get("coolant_c") is not None:
            t["max_coolant_c"] = max(t["max_coolant_c"] or -99, d["coolant_c"])
    elif time.time() - t["last_running"] > 60:
        end_trip()


def end_trip():
    t, CAR.trip = CAR.trip, None
    if not t:
        return
    t["end"] = t["last_running"]
    if t["distance_km"] < 0.05 and t["end"] - t["start"] < 60:
        return  # just a quick start, not a trip
    con = db()
    with con:
        con.execute("INSERT INTO trips (start, end, distance_km, fuel_l, max_coolant_c, max_rpm, max_speed_kmh) "
                    "VALUES (?,?,?,?,?,?,?)", (t["start"], t["end"], t["distance_km"], t["fuel_l"],
                                               t["max_coolant_c"], t["max_rpm"], t["max_speed_kmh"]))
    con.close()
    log.info("trip saved: %.1f km, %.2f L", t["distance_km"], t["fuel_l"])


def recent_trips(n=10):
    con = db()
    rows = con.execute("SELECT start, end, distance_km, fuel_l, max_coolant_c, max_rpm, max_speed_kmh "
                       "FROM trips ORDER BY start DESC LIMIT ?", (n,)).fetchall()
    con.close()
    keys = ["start", "end", "distance_km", "fuel_l", "max_coolant_c", "max_rpm", "max_speed_kmh"]
    return [trip_summary(dict(zip(keys, r))) for r in rows]


# ---------------------------------------------------------------- warnings and the start notification
def temp_words(c):
    return f"{round(c * 9 / 5 + 32)} degrees Fahrenheit" if units() == "imperial" else f"{c} degrees Celsius"


def warn(key, text, every=600):
    now = time.time()
    if now - CAR.warned.get(key, 0) > every:
        CAR.warned[key] = now
        log.warning("%s", text)
        speak(text)


def check_warnings(d):
    hot = float(setting("OBD_OVERHEAT_C") or 110)
    c, v, rpm = d.get("coolant_c"), d.get("battery_v"), d.get("rpm") or 0
    if c is not None and c >= hot:
        warn("hot", f"Warning: the engine is at {temp_words(c)}. Pull over safely and let it cool down.", every=120)
    f = d.get("fuel_pct")
    if f is not None and rpm > 0 and f < float(setting("LOW_FUEL_PCT") or 15) and time.time() - CAR.warned.get("fuel", 0) > 1800:
        # The brain says it, with the nearest gas station when it knows where the car is.
        CAR.warned["fuel"] = time.time()
        try_json(local_url("BRAIN_PORT", "/announce/fuel"), {"pct": round(f)}, timeout=30)
    if v is not None:
        if rpm > 400 and v < float(setting("OBD_LOW_CHARGING_V") or 12.8):
            warn("charge", f"Warning: battery voltage is {v} volts with the engine running. The charging system may be failing.")
        elif rpm == 0 and v < float(setting("OBD_LOW_BATTERY_V") or 11.8):
            warn("battery", f"Warning: the battery is low, {v} volts.")


def notify_phone(text):
    topic = setting("NTFY_TOPIC").strip()
    if not topic or not online():
        return False
    url = (setting("NTFY_URL") or "https://ntfy.sh").rstrip("/") + "/" + topic
    try:
        req = urllib.request.Request(url, data=text.encode(), headers={"Title": "Car Jarvis"})
        urllib.request.urlopen(req, timeout=10).read()
        return True
    except OSError as e:
        log.warning("phone notification failed: %s", e)
        return False


def check_remote_start(d):
    """Shortly after the Pi boots with the engine running and the car parked, it was
    probably a remote start: tell the phone."""
    if CAR.start_notified or (d.get("rpm") or 0) < 300 or d.get("speed_kmh") not in (0, None) or d.get("coolant_c") is None:
        return
    uptime = float(open("/proc/uptime").read().split()[0]) if os.path.exists("/proc/uptime") else 0
    if uptime > 600 and not os.environ.get("OBD_SIM"):
        CAR.start_notified = True  # booted long ago: not a remote start
        return
    CAR.start_notified = True
    msg = f"Car's running. Engine at {temp_words(d['coolant_c'])}."
    if d.get("battery_v"):
        msg += f" Battery {d['battery_v']} volts."
    if notify_phone(msg):
        log.info("sent start notification")


# ---------------------------------------------------------------- polling
async def setup_adapter(tr):
    for cmd in elm327.INIT:
        await tr.command(cmd, timeout=8 if cmd == "ATZ" else 4)
    await tr.command("0100", timeout=15)  # lets the adapter find the car's protocol
    CAR.can = elm327.protocol_is_can(await tr.command("ATDPN"))
    ranges = {}
    for start in (0x00, 0x20, 0x40):
        ranges[start] = await tr.command(f"01{start:02X}")
    CAR.supported = elm327.supported(ranges) or set(elm327.PIDS)
    log.info("protocol %s, %d PIDs supported", "CAN" if CAR.can else "non-CAN", len(CAR.supported))


async def poll(tr):
    tick, last = 0, time.monotonic()
    while tr.connected:
        pids = elm327.FAST + (elm327.SLOW if tick % 4 == 0 else [])
        d = {}
        for pid in pids:
            if pid in CAR.supported:
                v = elm327.decode(pid, await tr.command("01" + pid))
                if v is not None:
                    d[elm327.PIDS[pid][0]] = v
        if tick % 4 == 0:
            d["battery_v"] = elm327.parse_voltage(await tr.command("ATRV"))
        now = time.monotonic()
        dt, last = now - last, now
        with CAR.lock:
            CAR.data.update({k: v for k, v in d.items() if v is not None})
            CAR.last_update = time.time()
            CAR.status = "connected"
            snapshot = dict(CAR.data)
        update_trip(snapshot, dt)
        kuksa.PUBLISHER.publish(kuksa.to_vss(snapshot, trip_summary(CAR.trip) if CAR.trip else None))
        check_warnings(snapshot)
        check_remote_start(snapshot)
        tick += 1
        await asyncio.sleep(max(0.0, 1.0 - (time.monotonic() - now)))


async def run():
    global TRANSPORT
    while True:
        tr = SimTransport() if os.environ.get("OBD_SIM") else BleTransport()
        try:
            CAR.status = "searching"
            await tr.connect()
            CAR.adapter = tr.name
            CAR.status = "starting"
            await setup_adapter(tr)
            TRANSPORT = tr
            await poll(tr)
        except Exception as e:
            log.info("not connected: %s", e)
        finally:
            TRANSPORT = None
            await tr.close()
            with CAR.lock:
                CAR.status = "not connected"
        if CAR.trip and time.time() - CAR.trip["last_running"] > 60:
            end_trip()
        await asyncio.sleep(15)


def call(coro, timeout=30):
    return asyncio.run_coroutine_threadsafe(coro, LOOP).result(timeout)


# ---------------------------------------------------------------- API
@api.get("/state")
def state(req):
    return CAR.snapshot()


@api.get("/dtc")
def dtc(req):
    if not TRANSPORT:
        return 503, {"error": "not connected to the car"}
    codes = elm327.parse_dtcs(call(TRANSPORT.command("03", timeout=10)), CAR.can)
    kuksa.PUBLISHER.publish({kuksa.DTC_LIST: codes, kuksa.DTC_COUNT: len(codes)})
    return {"codes": [{"code": c, "meaning": elm327.describe(c)} for c in codes]}


@api.post("/clear")
def clear(req):
    if not req.body.get("confirm"):
        return 400, {"error": "send {\"confirm\": true} to clear codes"}
    if not TRANSPORT:
        return 503, {"error": "not connected to the car"}
    lines = call(TRANSPORT.command("04", timeout=10))
    cleared = any(ln.strip().startswith("44") for ln in lines)
    if cleared:
        kuksa.PUBLISHER.publish({kuksa.DTC_LIST: [], kuksa.DTC_COUNT: 0})
    return {"cleared": cleared}


@api.get("/trips")
def trips(req):
    return {"trips": recent_trips(int(req.query.get("n", 10)))}


@api.get("/total")
def total(req):
    con = db()
    km = con.execute("SELECT COALESCE(SUM(distance_km), 0) FROM trips").fetchone()[0]
    con.close()
    return {"km": round(km + (CAR.trip["distance_km"] if CAR.trip else 0), 2)}


def main():
    global LOOP
    db().close()
    LOOP = asyncio.new_event_loop()
    kuksa.PUBLISHER.start()
    threading.Thread(target=LOOP.run_forever, daemon=True).start()
    if setting("OBD").lower() == "off":
        log.info("OBD=off: not looking for an adapter")
        CAR.status = "off"
    else:
        asyncio.run_coroutine_threadsafe(run(), LOOP)
    api.serve(setting("OBD_PORT"))


if __name__ == "__main__":
    main()
