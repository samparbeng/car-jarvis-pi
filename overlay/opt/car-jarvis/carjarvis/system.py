"""Pi health and service status, for the web page and "system status"."""
import os
import re
import shutil
import subprocess
import time

from .common import online

SERVICES = [
    "jarvis-history", "jarvis-listen", "jarvis-stt", "jarvis-brain", "jarvis-tts", "jarvis-output", "jarvis-player",
    "jarvis-web", "jarvis-network", "jarvis-bluetooth", "jarvis-obd", "jarvis-nav", "jarvis-power", "gpsd", "jellyfin", "ollama", "bluetooth",
    "bluealsa", "avahi-daemon", "ssh", "smbd", "NetworkManager",
]
FRIENDLY = {"jarvis-history": "vehicle history",
    "jarvis-listen": "wake word", "jarvis-stt": "speech recognition", "jarvis-brain": "assistant",
    "jarvis-tts": "speech", "jarvis-output": "audio output", "jarvis-player": "music player",
    "jarvis-web": "status page", "jarvis-network": "Wi-Fi manager", "jarvis-bluetooth": "Bluetooth", "jarvis-obd": "car data", "jarvis-nav": "navigation",
    "jellyfin": "Jellyfin", "ollama": "local AI model",
}


def run(*cmd, timeout=10):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def services():
    out = run("systemctl", "is-active", *SERVICES).split()
    enabled = run("systemctl", "is-enabled", *SERVICES).split()
    return [{"name": n, "active": a, "enabled": e}
            for n, a, e in zip(SERVICES, out + ["unknown"] * len(SERVICES), enabled + ["?"] * len(SERVICES))]


def cpu_temp():
    try:
        return round(int(open("/sys/class/thermal/thermal_zone0/temp").read()) / 1000, 1)
    except (OSError, ValueError):
        return None


def memory():
    info = {}
    for line in open("/proc/meminfo"):
        k, v = line.split(":")
        info[k] = int(v.split()[0]) * 1024
    total, avail = info["MemTotal"], info["MemAvailable"]
    return {"total": total, "used": total - avail}


def throttled():
    """Under-voltage matters in a car: cheap 12 V adapters often can't power a Pi 5."""
    m = re.search(r"0x([0-9a-f]+)", run("vcgencmd", "get_throttled"))
    if not m:
        return None
    v = int(m.group(1), 16)
    return {"raw": hex(v), "undervoltage_now": bool(v & 0x1), "throttled_now": bool(v & 0x4),
            "undervoltage_since_boot": bool(v & 0x10000)}


def network():
    active = []
    for line in run("nmcli", "-t", "-f", "NAME,TYPE,DEVICE", "connection", "show", "--active").splitlines():
        parts = line.split(":")
        if len(parts) >= 3 and parts[2] != "lo":
            active.append({"name": parts[0], "type": parts[1], "device": parts[2]})
    for c in active:
        # Saved connections have IDs like "jarvis-wifi"; people know their network by its SSID.
        c["label"] = c["name"]
        if c["type"] == "802-11-wireless":
            ssid = run("nmcli", "-g", "802-11-wireless.ssid", "connection", "show", c["name"]).strip()
            c["label"] = ssid.replace("\\:", ":") or c["name"]
    if not shutil.which("nmcli"):
        # No NetworkManager (the AGL card uses connman): ask the Wi-Fi chip directly.
        m = re.search(r"^\s*SSID: (.+)$", run("iw", "dev", "wlan0", "link"), re.M)
        if m:
            active.append({"name": m.group(1), "type": "802-11-wireless", "device": "wlan0", "label": m.group(1)})
    ips = re.findall(r"^\d+:\s+(\S+)\s+inet\s+([\d.]+)", run("ip", "-4", "-o", "addr"), re.M)
    hotspot = any(c["name"] == "jarvis-hotspot" for c in active)
    return {"connections": active, "ips": [{"dev": d, "ip": ip} for d, ip in ips if d != "lo"],
            "hotspot": hotspot, "online": online()}


def clock_synced():
    return run("timedatectl", "show", "-p", "NTPSynchronized", "--value").strip() == "yes"


def summary():
    du = shutil.disk_usage("/")
    return {
        "hostname": os.uname().nodename,
        "uptime_s": int(float(open("/proc/uptime").read().split()[0])),
        "load": os.getloadavg(),
        "cpu_temp_c": cpu_temp(),
        "memory": memory(),
        "disk": {"total": du.total, "used": du.used},
        "throttled": throttled(),
        "clock_synced": clock_synced(),
        "time": time.strftime("%Y-%m-%d %H:%M:%S %Z"),
    }
