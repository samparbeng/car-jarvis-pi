"""ELM327 OBD-II protocol: commands, response parsing and PID decoding.

Kept apart from the Bluetooth connection (see obd.py) so it can be tested
against a simulated car. Works with any ELM327-compatible adapter, such as
the Vgate iCar Pro.
"""
import re

# Mode 01 PIDs we read: pid -> (name, unit, decode(bytes) -> value)
PIDS = {
    "04": ("load", "%", lambda b: round(b[0] * 100 / 255)),
    "05": ("coolant_c", "°C", lambda b: b[0] - 40),
    "0C": ("rpm", "rpm", lambda b: round((b[0] * 256 + b[1]) / 4)),
    "0D": ("speed_kmh", "km/h", lambda b: b[0]),
    "0F": ("intake_c", "°C", lambda b: b[0] - 40),
    "10": ("maf_gs", "g/s", lambda b: (b[0] * 256 + b[1]) / 100),
    "11": ("throttle", "%", lambda b: round(b[0] * 100 / 255)),
    "2F": ("fuel_pct", "%", lambda b: round(b[0] * 100 / 255)),
    "42": ("module_v", "V", lambda b: (b[0] * 256 + b[1]) / 1000),
    "46": ("ambient_c", "°C", lambda b: b[0] - 40),
}
FAST = ["0C", "0D", "10"]                        # every poll (about once a second)
SLOW = ["05", "04", "0F", "11", "2F", "46"]      # every few seconds

INIT = ["ATZ", "ATE0", "ATL0", "ATS0", "ATH0", "ATAT1", "ATSP0"]


def clean(lines):
    """Response lines without echoes, prompts and status words."""
    out = []
    for ln in lines:
        ln = ln.strip().replace(" ", "")
        if not ln or ln in (">",) or ln.upper().startswith("SEARCHING"):
            continue
        out.append(ln.upper())
    return out


def is_error(lines):
    text = " ".join(lines).upper()
    return any(w in text for w in ("NODATA", "UNABLETOCONNECT", "CANERROR", "BUSINIT", "STOPPED", "ERROR", "?"))


def frames_to_hex(lines):
    """Joins single or multi-frame (ISO 15765 '0:', '1:' ...) answers into one hex string."""
    lines = clean(lines)
    multi = [ln for ln in lines if re.match(r"^[0-9A-F]:", ln)]
    if multi:
        return "".join(ln.split(":", 1)[1] for ln in multi)
    return "".join(ln for ln in lines if re.fullmatch(r"[0-9A-F]+", ln))


def mode01_bytes(lines, pid):
    """Data bytes of a mode 01 answer for this PID, or None."""
    for ln in clean(lines):
        if ln.startswith("41" + pid) and re.fullmatch(r"[0-9A-F]+", ln):
            data = ln[4:]
            return bytes.fromhex(data[: len(data) // 2 * 2])
    return None


def decode(pid, lines):
    b = mode01_bytes(lines, pid)
    if b is None:
        return None
    try:
        return PIDS[pid][2](b)
    except (IndexError, KeyError):
        return None


def supported(lines_by_range):
    """PIDs the car supports, from the 0100/0120/0140 bitmaps: {range_start: lines}."""
    pids = set()
    for start, lines in lines_by_range.items():
        b = mode01_bytes(lines, f"{start:02X}")
        if not b or len(b) < 4:
            continue
        bits = int.from_bytes(b[:4], "big")
        for i in range(32):
            if bits & (1 << (31 - i)):
                pids.add(f"{start + i + 1:02X}")
    return pids


def dtc_name(two_bytes):
    a, b = two_bytes
    system = "PCBU"[a >> 6]
    return f"{system}{(a >> 4) & 0x3}{a & 0xF:X}{b:02X}"


def parse_dtcs(lines, can):
    """Trouble codes from a mode 03 answer."""
    lines = clean(lines)
    if is_error(lines):
        return []
    codes = []
    if can:
        hexs = frames_to_hex(lines)
        i = hexs.find("43")
        if i < 0:
            return []
        data = bytes.fromhex(hexs[i + 2: (len(hexs) - i - 2) // 2 * 2 + i + 2])
        if not data:
            return []
        count, data = data[0], data[1:]
        pairs = [data[j:j + 2] for j in range(0, min(len(data), count * 2), 2)]
    else:
        pairs = []
        for ln in lines:
            if ln.startswith("43"):
                d = bytes.fromhex(ln[2:][: (len(ln) - 2) // 2 * 2])
                pairs += [d[j:j + 2] for j in range(0, len(d) - 1, 2)]
    for p in pairs:
        if len(p) == 2 and p != b"\x00\x00":
            code = dtc_name(p)
            if code not in codes:
                codes.append(code)
    return codes


def parse_voltage(lines):
    """Battery voltage from ATRV ('12.6V')."""
    m = re.search(r"(\d+\.\d)V", "".join(clean(lines)))
    return float(m.group(1)) if m else None


def protocol_is_can(dpn_lines):
    """ATDPN answers e.g. 'A6' (auto, ISO 15765-4 CAN 11 bit 500k); 6-9 and A-C are CAN."""
    text = "".join(clean(dpn_lines)).lstrip("A")
    return bool(text) and text[0] in "6789ABC"


# Plain-English meanings of common codes; anything else is explained by the AI or by category.
COMMON_DTCS = {
    "P0010": "camshaft timing actuator circuit (bank 1)",
    "P0011": "camshaft timing over-advanced (bank 1); often low or dirty oil",
    "P0101": "mass airflow sensor reading out of range; often a dirty MAF sensor or an air leak",
    "P0113": "intake air temperature sensor reading too high",
    "P0118": "engine coolant temperature sensor reading too high",
    "P0125": "engine taking too long to warm up; often a stuck-open thermostat",
    "P0128": "coolant below thermostat temperature; usually a thermostat stuck open",
    "P0130": "upstream oxygen sensor circuit (bank 1)",
    "P0133": "upstream oxygen sensor slow to respond (bank 1)",
    "P0135": "upstream oxygen sensor heater circuit (bank 1)",
    "P0141": "downstream oxygen sensor heater circuit (bank 1)",
    "P0171": "engine running lean (bank 1); often a vacuum leak or dirty MAF sensor",
    "P0172": "engine running rich (bank 1)",
    "P0299": "turbo underboost",
    "P0300": "random or multiple cylinder misfire",
    "P0301": "misfire in cylinder 1", "P0302": "misfire in cylinder 2",
    "P0303": "misfire in cylinder 3", "P0304": "misfire in cylinder 4",
    "P0335": "crankshaft position sensor circuit",
    "P0340": "camshaft position sensor circuit",
    "P0401": "not enough exhaust gas recirculation flow",
    "P0420": "catalytic converter efficiency below threshold (bank 1)",
    "P0430": "catalytic converter efficiency below threshold (bank 2)",
    "P0440": "evaporative emission system malfunction",
    "P0441": "evaporative emission system incorrect purge flow",
    "P0442": "small leak in the evaporative emission system; often a loose gas cap",
    "P0455": "large leak in the evaporative emission system; check the gas cap",
    "P0456": "very small leak in the evaporative emission system; often the gas cap",
    "P0457": "evaporative emission leak; the gas cap is loose or off",
    "P0496": "evaporative emission purge flow when it shouldn't be",
    "P0500": "vehicle speed sensor",
    "P0505": "idle air control system",
    "P0562": "system voltage low; check the battery and alternator",
    "P0563": "system voltage high",
    "P0700": "transmission control system fault; the transmission computer has its own code",
    "P0715": "transmission input speed sensor",
    "P2187": "engine running lean at idle (bank 1)",
}
SYSTEMS = {"P": "engine or transmission", "C": "chassis", "B": "body", "U": "network communication"}


def describe(code):
    if code in COMMON_DTCS:
        return COMMON_DTCS[code]
    kind = "manufacturer-specific" if code[1] in "13" else "generic"
    return f"a {kind} {SYSTEMS.get(code[0], '')} code"
