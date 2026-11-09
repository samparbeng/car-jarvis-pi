"""Quiet, local-only sampling of already available OBD/GPS data. Never polls fault codes or speaks."""
import time
from .common import STATE_DIR, get_logger, local_url, setting, try_json
from .history_store import Store, number

log = get_logger("history")


class Recorder:
    def __init__(self, store):
        self.store, self.last_event = store, {}
        self.last_sample = 0

    def process(self, car, nav, now=None):
        now = time.time() if now is None else now
        age = number(car.get("age_s"))
        if not self.store.enabled() or car.get("status") != "connected" or age is None or not 0 <= age < 5:
            return False
        data = car.get("data") or {}
        rpm = number(data.get("rpm"))
        if rpm is None or rpm <= 0:
            return False
        if now-self.last_sample >= 10:
            self.store.sample(data, (nav.get("gps") or {}).get("fix"), now)
            self.last_sample = now
        coolant, voltage = number(data.get("coolant_c")), number(data.get("battery_v"))
        limits = [("coolant", coolant is not None and coolant >= float(setting("OBD_OVERHEAT_C") or 110), "Coolant above configured threshold", {"coolant_c":coolant}),
                  ("voltage", voltage is not None and rpm > 400 and voltage < float(setting("OBD_LOW_CHARGING_V") or 12.8), "Running voltage below configured threshold", {"battery_v":voltage})]
        for key, active, title, detail in limits:
            if active and now-self.last_event.get(key, 0) > 600:
                self.store.event(key, title, detail, now=now)
                self.last_event[key] = now
        return True


def main():
    store = Store(STATE_DIR)
    recorder = Recorder(store)
    last_prune = last_services = 0
    log.info("local health history ready; 90-day retention; 10-second samples while engine runs")
    while True:
        try:
            if store.enabled():
                car = try_json(local_url("OBD_PORT", "/state"), timeout=3) or {}
                nav = try_json(local_url("NAV_PORT", "/state"), timeout=3) or {}
                recorder.process(car, nav)
                # Service records change a few times a year; checking memory.db every 5 seconds
                # only wore the SD card.
                if time.time()-last_services > 60:
                    store.service_events()
                    last_services = time.time()
                if time.time()-last_prune > 3600:
                    store.prune()
                    last_prune = time.time()
        except Exception:
            log.exception("history sample skipped")
        time.sleep(5)


if __name__ == "__main__":
    main()
