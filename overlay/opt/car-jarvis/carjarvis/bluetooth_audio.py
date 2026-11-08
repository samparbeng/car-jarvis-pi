"""Dashboard-owned BlueZ audio pairing, including PIN/passkey confirmation.

Uses the already installed dbus-fast dependency. The agent is registered only
for a requested job; it does not become the system default or touch BLE OBD.
"""
import asyncio
import re
import threading
import uuid
import time

MAC = re.compile(r"^(?:[0-9A-F]{2}:){5}[0-9A-F]{2}$")
AUDIO_SINK = "0000110b-0000-1000-8000-00805f9b34fb"
_live_lock = threading.Lock()
_live_cache = (0, {"available": False, "devices": []})


def live_devices():
    """Read current BlueZ state, never cached scan-time connection flags."""
    global _live_cache
    with _live_lock:
        if time.monotonic() - _live_cache[0] < 2:
            return _live_cache[1]
        try:
            value = asyncio.run(_read_devices())
        except Exception:
            value = {"available": False, "devices": []}
        _live_cache = (time.monotonic(), value)
        return value


async def _read_devices():
    from dbus_fast.aio import MessageBus
    from dbus_fast.constants import BusType
    bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
    try:
        node = await bus.introspect("org.bluez", "/")
        objects = bus.get_proxy_object("org.bluez", "/", node).get_interface("org.freedesktop.DBus.ObjectManager")
        devices = []
        for path, interfaces in (await objects.call_get_managed_objects()).items():
            d = interfaces.get("org.bluez.Device1", {})
            get = lambda k, default=None: d[k].value if k in d else default
            if get("Address"):
                devices.append({"mac": get("Address").upper(), "name": get("Alias", get("Name", get("Address"))),
                                "connected": get("Connected", False), "paired": get("Paired", False),
                                "audio": AUDIO_SINK in [u.lower() for u in get("UUIDs", [])]})
        return {"available": True, "devices": devices}
    finally:
        bus.disconnect()


def identity(snapshot, saved_mac, output_device=""):
    """Keep link connectivity separate from the device currently carrying sound."""
    devices = [dict(d) for d in snapshot.get("devices", []) if d.get("audio") or d["mac"] == saved_mac]
    target = re.search(r"DEV=((?:[0-9A-F]{2}:){5}[0-9A-F]{2})", output_device or "", re.I)
    active_mac = target.group(1).upper() if target and "bluealsa" in output_device.lower() else saved_mac if output_device == "jarvis_bt" else ""
    selected = next((d for d in devices if d["mac"] == saved_mac), None)
    for d in devices:
        d["active_output"] = d["mac"] == active_mac and bool(d.get("connected"))
    active = next((d for d in devices if d["active_output"]), None)
    return {"available": snapshot.get("available", False), "device": saved_mac,
            "name": selected["name"] if selected else saved_mac,
            "connected": bool(selected and selected.get("connected")),
            "active": active, "devices": devices}


class Pairing:
    def __init__(self, on_connected):
        self.lock = threading.RLock()
        self.job = {"id": "", "status": "idle", "devices": []}
        self.pending = None
        self.loop = None
        self.task = None
        self.running = False
        self.on_connected = on_connected

    def state(self):
        with self.lock:
            return {**self.job, "devices": [dict(d) for d in self.job.get("devices", [])],
                    "prompt": dict(self.job["prompt"]) if self.job.get("prompt") else None}

    def update(self, **values):
        with self.lock:
            self.job.update(values)

    def start(self, action, mac=""):
        if action not in ("scan", "connect"):
            raise ValueError("Unknown Bluetooth action")
        mac = str(mac).upper()
        if action == "connect" and not MAC.fullmatch(mac):
            raise ValueError("Invalid Bluetooth address")
        with self.lock:
            if self.running or self.job["status"] in ("scanning", "pairing", "confirm", "connecting"):
                raise RuntimeError("A Bluetooth operation is already running")
            self.job = {"id": uuid.uuid4().hex, "status": "scanning" if action == "scan" else "pairing",
                        "mac": mac, "devices": self.job.get("devices", []), "prompt": None, "error": ""}
            self.running = True
            threading.Thread(target=self._worker, args=(action, mac), daemon=True).start()
            return self.state()

    def answer(self, job_id, accept, value=""):
        with self.lock:
            if job_id != self.job["id"]:
                raise ValueError("This pairing prompt has expired")
            if not accept and self.pending is None and self.task is not None:
                self.loop.call_soon_threadsafe(self.task.cancel)
                return
            if self.pending is None or self.pending.done():
                raise ValueError("This pairing prompt has expired")
            prompt = self.job.get("prompt") or {}
            if accept and prompt.get("kind") == "pin" and not 1 <= len(value) <= 16:
                raise ValueError("Enter the 1–16 character PIN shown by the car")
            if accept and prompt.get("kind") == "passkey" and not re.fullmatch(r"\d{1,6}", value):
                raise ValueError("Enter a numeric passkey with up to 6 digits")
            future, loop = self.pending, self.loop
            def resolve():
                if not future.done():
                    future.set_result((accept, value))
            loop.call_soon_threadsafe(resolve)

    def _worker(self, action, mac):
        try:
            asyncio.run(self._run(action, mac))
        except asyncio.CancelledError:
            self.update(status="cancelled", error="Pairing cancelled", prompt=None)
        except Exception as e:
            self.update(status="error", error=str(e)[:300] or "Bluetooth operation timed out. Try again with Add New Device open on the car.", prompt=None)
        finally:
            with self.lock:
                self.pending = None
                self.loop = None
                self.task = None
                self.running = False

    async def _run(self, action, mac):
        from dbus_fast.aio import MessageBus
        from dbus_fast.constants import BusType
        from dbus_fast import Variant, DBusError
        from dbus_fast.service import ServiceInterface, method

        self.loop = asyncio.get_running_loop()
        self.task = asyncio.current_task()
        bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
        agent_path = "/com/carjarvis/AudioPairing"
        registered, discovering, adapter = False, False, None

        async def interface(path, name):
            node = await bus.introspect("org.bluez", path)
            return bus.get_proxy_object("org.bluez", path, node).get_interface(name)

        async def properties(path):
            return await interface(path, "org.freedesktop.DBus.Properties")

        async def prompt(device, kind, code=""):
            if device != device_path:
                raise DBusError("org.bluez.Error.Rejected", "Not the selected audio device")
            future = self.loop.create_future()
            with self.lock:
                self.pending = future
                self.job.update(status="confirm", prompt={"kind": kind, "code": code})
            try:
                try:
                    accepted, value = await asyncio.wait_for(future, 60)
                except asyncio.TimeoutError:
                    raise DBusError("org.bluez.Error.Rejected", "Pairing confirmation timed out")
                if not accepted:
                    raise DBusError("org.bluez.Error.Rejected", "Pairing declined")
                return value
            finally:
                self.pending = None
                self.update(status="pairing", prompt=None)

        class Agent(ServiceInterface):
            def __init__(agent):
                super().__init__("org.bluez.Agent1")

            @method()
            def Release(agent):
                pass

            @method()
            async def RequestPinCode(agent, device: 'o') -> 's':
                return await prompt(device, "pin")

            @method()
            async def RequestPasskey(agent, device: 'o') -> 'u':
                return int(await prompt(device, "passkey"))

            @method()
            async def RequestConfirmation(agent, device: 'o', passkey: 'u'):
                await prompt(device, "confirm", f"{passkey:06d}")

            @method()
            async def RequestAuthorization(agent, device: 'o'):
                await prompt(device, "authorize")

            @method()
            def DisplayPinCode(agent, device: 'o', pincode: 's'):
                if device == device_path:
                    self.update(prompt={"kind": "display", "code": pincode})

            @method()
            def DisplayPasskey(agent, device: 'o', passkey: 'u', entered: 'q'):
                if device == device_path:
                    self.update(prompt={"kind": "display", "code": f"{passkey:06d}"})

            @method()
            def AuthorizeService(agent, device: 'o', service: 's'):
                if device != device_path or service.lower() != AUDIO_SINK:
                    raise DBusError("org.bluez.Error.Rejected", "Audio pairing only")

            @method()
            def Cancel(agent):
                if self.pending and not self.pending.done():
                    self.pending.set_result((False, ""))
                self.update(prompt=None)

        device_path = ""
        try:
            objects = await interface("/", "org.freedesktop.DBus.ObjectManager")
            managed = await objects.call_get_managed_objects()
            adapters = [p for p, ifaces in managed.items() if "org.bluez.Adapter1" in ifaces]
            if not adapters:
                raise RuntimeError("No Bluetooth adapter found on the Pi")
            adapter_path = adapters[0]
            if action == "connect":
                for p, ifaces in managed.items():
                    dev = ifaces.get("org.bluez.Device1", {})
                    if dev.get("Address") and dev["Address"].value.upper() == mac:
                        device_path = p
                        adapter_path = p.rsplit("/dev_", 1)[0]
                        break
                if not device_path:
                    raise RuntimeError("Device is no longer visible. Scan with the car's Add New Device screen open.")
            props = await properties(adapter_path)
            await props.call_set("org.bluez.Adapter1", "Powered", Variant('b', True))
            adapter = await interface(adapter_path, "org.bluez.Adapter1")
            if action == "scan":
                # BlueZ owns discovery per D-Bus client; stopping ours leaves the OBD client alone.
                await adapter.call_start_discovery()
                discovering = True
                await asyncio.sleep(12)
                managed = await objects.call_get_managed_objects()
                devices = []
                for p, ifaces in managed.items():
                    d = ifaces.get("org.bluez.Device1", {})
                    if not d.get("Address"):
                        continue
                    get = lambda k, default=None: d[k].value if k in d else default
                    uuids = [u.lower() for u in get("UUIDs", [])]
                    # Known non-audio devices (including Vgate) are never audio choices.
                    if uuids and AUDIO_SINK not in uuids:
                        continue
                    devices.append({"mac": get("Address"), "name": get("Alias", get("Name", get("Address"))),
                                    "paired": get("Paired", False), "connected": get("Connected", False),
                                    "audio": AUDIO_SINK in uuids})
                self.update(status="done", devices=sorted(devices, key=lambda d: (not d["paired"], d["name"].lower())))
                return

            dev = await interface(device_path, "org.bluez.Device1")
            devprops = await properties(device_path)
            values = await devprops.call_get_all("org.bluez.Device1")
            uuids = [u.lower() for u in values.get("UUIDs", Variant('as', [])).value]
            if uuids and AUDIO_SINK not in uuids:
                raise RuntimeError("This device does not advertise Bluetooth audio playback")
            manager = await interface("/org/bluez", "org.bluez.AgentManager1")
            bus.export(agent_path, Agent())
            await manager.call_register_agent(agent_path, "KeyboardDisplay")
            registered = True
            # Never re-pair an existing bond: newer bluetoothctl versions can delete it.
            if not values.get("Paired", Variant('b', False)).value:
                try:
                    await asyncio.wait_for(dev.call_pair(), 100)
                except BaseException:
                    try:
                        await dev.call_cancel_pairing()
                    except Exception:
                        pass
                    raise
            self.update(status="connecting", prompt=None)
            try:
                await asyncio.wait_for(dev.call_connect_profile(AUDIO_SINK), 25)
            except DBusError as e:
                if e.type != "org.bluez.Error.AlreadyConnected":
                    raise
            # Remember/reconnect only after a successful audio connection.
            await devprops.call_set("org.bluez.Device1", "Trusted", Variant('b', True))
            self.on_connected(mac)
            self.update(status="connected", prompt=None)
        finally:
            if discovering and adapter:
                try:
                    await adapter.call_stop_discovery()
                except Exception:
                    pass
            if registered:
                try:
                    await manager.call_unregister_agent(agent_path)
                except Exception:
                    pass
            bus.disconnect()
