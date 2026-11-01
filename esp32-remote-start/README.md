# Remote-start bridge (Phase 2)

Starts the Mazda from your phone at home by pressing a spare key fob's **lock**
button in the sequence the Start-X remote starter listens for (by default: lock
three times). Remote start powers up the car, the Pi boots with it, reads the
engine through OBD and sends your phone "Car's running. Engine at X°F" (set
`NTFY_TOPIC` in `car-jarvis.conf`, and install the ntfy app subscribed to the same topic).

## Parts
- ESP32 dev board (any with the Arduino core), USB power supply near the car
- Spare Mazda key fob programmed to the car
- A 3.3 V relay module, or better an optocoupler (PC817) plus a 1 kΩ resistor
- Hook-up wire

## Wiring
1. Open the fob and find the two pads of the **lock** button.
2. Solder a wire to each side of the lock button and connect them to the relay's
   COM and NO contacts (or the optocoupler's collector and emitter, polarity
   matters: check with a multimeter which side of the button is ground).
3. Relay / optocoupler input: ESP32 GPIO 25 (via 1 kΩ for an optocoupler) and GND.
4. Replace the coin cell: ESP32 3.3 V to the fob's battery + contact, GND to −.
5. **Do not wire the unlock button.** The bridge can only ever lock.

## Flashing
1. Install the Arduino IDE and the "esp32 by Espressif" board package.
2. Copy `secrets.example.h` to `secrets.h`; set your Wi-Fi and a long random `ACCESS_TOKEN`.
3. Open `esp32-remote-start.ino`, choose **ESP32 Dev Module** and the right port, and Upload.
4. Open the Serial Monitor (115200): it prints the address. `http://car-start.local/` usually works too.

## Use
Open `http://car-start.local/` on your phone (on home Wi-Fi), enter the token
once (the page remembers it), and tap **Start the car**. It refuses a second start
within a minute. From a script: `curl -X POST "http://car-start.local/start?token=…"`.

## Notes
- Range is the fob's range from wherever the ESP32 sits; put it near a window facing the car.
- If Start-X needs a different sequence (e.g. lock, lock, then hold), change
  `START_PRESSES`, `PRESS_MS` and `GAP_MS` in `secrets.h`.
- Not tested with real hardware yet.
