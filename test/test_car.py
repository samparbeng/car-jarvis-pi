"""Laptop test of the car (OBD-II) side against the built-in simulated car.

Run with test/run-tests.sh (Docker). No adapter, car or Pi needed.
"""
import json
import os
import sys
import threading
import time
import urllib.request

sys.path.insert(0, os.environ["APP"])
os.environ["OBD_SIM"] = "1"

from carjarvis import brain, common, elm327, kuksa, obd, web  # noqa: E402

results = []


def check(name, ok, detail=""):
    results.append(ok)
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}")


def main():
    # 1. protocol parsing
    check("RPM decode", elm327.decode("0C", ["410C1AF8"]) == 1726, elm327.decode("0C", ["410C1AF8"]))
    check("coolant decode", elm327.decode("05", ["SEARCHING...", "41057B"]) == 83)
    check("unsupported PID", elm327.decode("0C", ["NO DATA"]) is None)
    check("voltage (ATRV)", elm327.parse_voltage(["12.6V"]) == 12.6)
    check("CAN detection", elm327.protocol_is_can(["A6"]) and not elm327.protocol_is_can(["A3"]))
    single = elm327.parse_dtcs(["43020133 0244"], can=True)
    check("DTCs, single frame (CAN)", single == ["P0133", "P0244"], single)
    multi = elm327.parse_dtcs(["00A", "0: 43 04 01 33 02 44", "1: 04 20 C1 00 00 00"], can=True)
    check("DTCs, multi frame (CAN)", multi == ["P0133", "P0244", "P0420", "U0100"], multi)
    legacy = elm327.parse_dtcs(["43 01 71 04 20 00 00"], can=False)
    check("DTCs, non-CAN", legacy == ["P0171", "P0420"], legacy)
    check("no DTCs", elm327.parse_dtcs(["NO DATA"], can=True) == [])
    sup = elm327.supported({0x00: ["4100BE1FA813"]})
    check("supported PIDs bitmap", {"04", "05", "0C", "0D", "10"} <= sup, sorted(sup)[:8])
    check("code meanings", "gas cap" in elm327.describe("P0456") and "manufacturer" in elm327.describe("P1234"))
    m = obd.mpg(100 * 1.609344, 4 * 3.785411784)  # 100 miles on 4 gallons
    check("MPG maths", m == 25.0, m)
    check("fuel rate from MAF", round(obd.fuel_rate_lph(10), 2) == 3.29, round(obd.fuel_rate_lph(10), 2))
    vss = kuksa.to_vss({"speed_kmh": 60, "rpm": 2200, "coolant_c": 90, "fuel_pct": 70.4, "maf_gs": 12.0})
    check("VSS mapping", vss.get("Vehicle.Speed") == 60.0 and vss.get("Vehicle.Powertrain.FuelSystem.RelativeLevel") == 70
          and vss.get("Vehicle.Powertrain.CombustionEngine.IsRunning") is True
          and "Vehicle.Powertrain.FuelSystem.InstantConsumption" in vss, vss)

    # 2. the OBD service against the simulated car, plus the assistant and web page
    for target in (obd.main, brain.main, web.main):
        threading.Thread(target=target, daemon=True).start()
    st = {}
    for _ in range(40):
        time.sleep(0.5)
        st = common.try_json(common.local_url("OBD_PORT", "/state")) or {}
        if st.get("status") == "connected" and "coolant_c" in st.get("data", {}):
            break
    d = st.get("data", {})
    check("OBD service connects and polls", st.get("status") == "connected" and d.get("rpm") == 800,
          json.dumps(d)[:160])
    check("battery voltage read", d.get("battery_v") == 12.6)
    time.sleep(5)  # the simulated car starts "driving"
    st = common.try_json(common.local_url("OBD_PORT", "/state")) or {}
    check("trip is logged while driving", st.get("trip") and st["trip"]["distance_km"] > 0, st.get("trip"))

    # the same data, read back from the KUKSA databroker the way AGL's home screen reads it
    from kuksa_client.grpc import VSSClient
    paths = ["Vehicle.Speed", "Vehicle.Powertrain.CombustionEngine.Speed",
             "Vehicle.Powertrain.CombustionEngine.EngineCoolant.Temperature",
             "Vehicle.Powertrain.FuelSystem.RelativeLevel", "Vehicle.LowVoltageBattery.CurrentVoltage"]
    got = {}
    with VSSClient("127.0.0.1", 55555) as client:
        for _ in range(20):
            got = {k: (v.value if v else None) for k, v in client.get_current_values(paths).items()}
            if got.get("Vehicle.Speed") == 60.0:
                break
            time.sleep(0.5)
    check("car data published to KUKSA (VSS)", got.get("Vehicle.Speed") == 60.0
          and got.get("Vehicle.Powertrain.CombustionEngine.Speed") == 2200.0
          and got.get("Vehicle.Powertrain.CombustionEngine.EngineCoolant.Temperature") == 90.0
          and got.get("Vehicle.Powertrain.FuelSystem.RelativeLevel") == 70
          and round(got.get("Vehicle.LowVoltageBattery.CurrentVoltage") or 0, 2) == 12.6, got)
    check("KUKSA status in /state", st.get("kuksa") == "connected", st.get("kuksa"))

    cases = {
        "what's my coolant temperature": ("coolant", "90 degrees"),
        "how much gas is left": ("fuel", "70 percent"),
        "check the battery": ("battery", "12.6 volts"),
        "how fast am i going": ("speed", "60"),
        "check engine codes": ("read_codes", "P 0 4 2 0"),
        "how's the car": ("car_status", "engine at"),
        "clear the check engine light": ("clear_codes", "confirm"),
        "confirm clear codes": ("confirm_clear", "cleared"),
        "what's wrong with my car": ("read_codes", "No trouble codes"),
        "how's my fuel economy": ("trip", "This trip"),
    }
    for said, (intent, expect) in cases.items():
        got = brain.handle(said, do_speak=False)
        check(f"intent '{said}'", got["intent"] == intent and expect in got["reply"], f"-> {got['intent']}: {got['reply']!r}")

    car = common.http_json("http://127.0.0.1:8080/api/car")
    check("dashboard API", car.get("status") == "connected" and "trips" in car, sorted(car)[:8])
    html = urllib.request.urlopen("http://127.0.0.1:8080/dash").read()
    check("dashboard page served", b"Jarvis Dash" in html, f"{len(html)} bytes")

    print(f"\n{sum(results)}/{len(results)} passed")
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
