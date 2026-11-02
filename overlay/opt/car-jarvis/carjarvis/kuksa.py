"""Publishes the car data to a KUKSA databroker as standard VSS signals.

KUKSA is the vehicle data hub Automotive Grade Linux (AGL) uses: its home
screen and dashboards read Vehicle.Speed, Vehicle.Powertrain.CombustionEngine.Speed
and so on from it. jarvis-obd feeds it from the OBD adapter, so on AGL the
car's own gauges light up; on Raspberry Pi OS it is optional (KUKSA=on runs a
local databroker).

KUKSA=auto publishes when a databroker answers at KUKSA_ADDRESS, on: always try,
off: never. TLS and a token are only needed for a secured databroker (AGL's).
"""
import threading
import time

from .common import get_logger, setting

log = get_logger("kuksa")

# jarvis-obd value -> (VSS 6.0 signal, convert)
SIGNALS = {
    "speed_kmh": ("Vehicle.Speed", float),
    "rpm": ("Vehicle.Powertrain.CombustionEngine.Speed", float),
    "coolant_c": ("Vehicle.Powertrain.CombustionEngine.EngineCoolant.Temperature", float),
    "maf_gs": ("Vehicle.Powertrain.CombustionEngine.MAF", lambda v: max(0, min(65535, round(v)))),
    "throttle": ("Vehicle.Powertrain.CombustionEngine.TPS", lambda v: max(0, min(100, round(v)))),
    "fuel_pct": ("Vehicle.Powertrain.FuelSystem.RelativeLevel", lambda v: max(0, min(100, round(v)))),
    "battery_v": ("Vehicle.LowVoltageBattery.CurrentVoltage", float),
    "ambient_c": ("Vehicle.Exterior.AirTemperature", float),
}
RUNNING = "Vehicle.Powertrain.CombustionEngine.IsRunning"
INSTANT = "Vehicle.Powertrain.FuelSystem.InstantConsumption"   # l/100km
AVERAGE = "Vehicle.Powertrain.FuelSystem.AverageConsumption"   # l/100km, this trip
DTC_LIST = "Vehicle.Diagnostics.DTCList"
DTC_COUNT = "Vehicle.Diagnostics.DTCCount"


def to_vss(data, trip=None):
    """The signals to send for one jarvis-obd snapshot."""
    out = {}
    for key, (path, conv) in SIGNALS.items():
        if data.get(key) is not None:
            out[path] = conv(data[key])
    if data.get("rpm") is not None:
        out[RUNNING] = data["rpm"] > 300
    speed, maf = data.get("speed_kmh"), data.get("maf_gs")
    if speed and speed > 3 and maf is not None:
        from .obd import fuel_rate_lph
        out[INSTANT] = round(fuel_rate_lph(maf) / speed * 100, 1)
    if trip and trip.get("l_per_100km") is not None:
        out[AVERAGE] = float(trip["l_per_100km"])
    return out


class Publisher:
    """Sends the latest values from a background thread, so a slow or missing
    databroker never holds up reading the car."""

    def __init__(self):
        self.pending = {}
        self.cond = threading.Condition()
        self.client = None
        self.status = "off"
        self.retry_at = 0.0

    def start(self):
        if setting("KUKSA").lower() == "off":
            return
        self.status = "connecting"
        threading.Thread(target=self._run, daemon=True).start()

    def publish(self, values):
        if self.status == "off" or not values:
            return
        with self.cond:
            self.pending.update(values)
            self.cond.notify()

    def _connect(self):
        from kuksa_client.grpc import VSSClient
        host, _, port = (setting("KUKSA_ADDRESS") or "127.0.0.1:55555").rpartition(":")
        kw = {}
        ca = setting("KUKSA_TLS_CA").strip()
        if ca:
            from pathlib import Path
            kw["root_certificates"] = Path(ca)
            kw["tls_server_name"] = setting("KUKSA_TLS_NAME") or "localhost"
        token_file = setting("KUKSA_TOKEN").strip()
        if token_file:
            kw["token"] = open(token_file).read().strip()
        client = VSSClient(host or "127.0.0.1", int(port or 55555), **kw)
        client.connect()
        self.client = client
        self.status = "connected"
        log.info("publishing car data to KUKSA at %s", setting("KUKSA_ADDRESS"))

    def _send(self, values):
        from kuksa_client.grpc import Datapoint
        self.client.set_current_values({k: Datapoint(v) for k, v in values.items()})

    def _run(self):
        while True:
            with self.cond:
                while not self.pending:
                    self.cond.wait()
                values, self.pending = self.pending, {}
            if not self.client:
                if time.time() < self.retry_at:
                    continue  # drop until the next retry; the car keeps sending fresh values
                try:
                    self._connect()
                except ImportError:
                    log.warning("kuksa-client isn't installed: not publishing to KUKSA")
                    self.status = "off"
                    return
                except Exception as e:
                    self.status = "not connected"
                    self.retry_at = time.time() + 30
                    if setting("KUKSA").lower() == "on":
                        log.info("KUKSA databroker not reachable: %s", e)
                    continue
            try:
                self._send(values)
            except Exception as e:
                # One bad signal (e.g. missing from this databroker's VSS tree) fails the
                # whole call: retry one by one and stop sending the ones that fail.
                if "not found" in str(e).lower() or "NOT_FOUND" in str(e):
                    for k, v in values.items():
                        try:
                            self._send({k: v})
                        except Exception:
                            log.info("KUKSA doesn't know %s: skipping it", k)
                            self._skip(k)
                    continue
                log.info("KUKSA connection lost: %s", e)
                self._close()

    def _skip(self, path):
        for key, (p, _) in list(SIGNALS.items()):
            if p == path:
                del SIGNALS[key]

    def _close(self):
        try:
            self.client.disconnect()
        except Exception:
            pass
        self.client = None
        self.status = "not connected"
        self.retry_at = time.time() + 10


PUBLISHER = Publisher()
