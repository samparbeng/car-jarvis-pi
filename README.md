# Car Jarvis

An offline-first voice assistant for the car, on a Raspberry Pi 5 (4 GB) with no screen, keyboard or HDMI, ever.
Say **"Hey Jarvis"**, then a command: play music from your own Jellyfin library or YouTube, navigate on offline maps, ask about the car (OBD), have it remember things, set a timer, or ask a question. A tablet or phone shows the dashboard.
Everything basic works with no signal. Weather, YouTube, online search and the cloud AI are used only when there's internet.

There are two ways to install it. Both end with the same Pi, where every service starts at boot with nobody logged in.

- **Build a ready-to-flash image (recommended, fully automated).** `.\build.ps1` on your PC builds `output\car-jarvis.img`: Raspberry Pi OS **with the full desktop**, your Wi-Fi, login, SSH, **VNC remote desktop** and all of Car Jarvis already installed. Flash it, power the Pi, and after a few minutes you can see its desktop from your PC or phone over VNC, and it says "Car Jarvis is set up and ready" through the speaker.
- **Install over SSH.** Flash plain Raspberry Pi OS Lite with Raspberry Pi Imager, copy this folder to the Pi and run `setup.sh`. The image builder runs this same script inside the image.

- [What you need](#what-you-need)
- [1. Fill in the settings](#1-fill-in-the-settings)
- [2. Build the image](#2-build-the-image)
- [3. Flash it and start the Pi](#3-flash-it-and-start-the-pi)
- [Alternative: install over SSH](#alternative-install-over-ssh)
- [Test the mic and speaker](#test-the-mic-and-speaker)
- [Voice commands](#voice-commands)
- [Addresses](#addresses)
- [Adding music](#adding-music)
- [Bluetooth to the car stereo](#bluetooth-to-the-car-stereo)
- [In the car](#in-the-car): OBD car data, tablet dashboard, car audio, power, remote start
- [Navigation and search](#navigation-and-search): offline maps, routes, USB GPS
- [Dashboard themes and settings](#dashboard-themes-and-settings): themes, CX-5 Glass, Drive and Park layouts, trip history
- [YouTube](#youtube): search, channels, podcasts, your subscriptions; video only when parked
- [Hearing, answers and voice](#hearing-answers-and-voice): Whisper, follow-ups, Claude, voices
- [Car smarts](#car-smarts): service reminders, where you parked, gas and places nearby
- [Jarvis remembers](#jarvis-remembers): your name, notes, places, usual trips, a greeting
- [Voice and connection diagnostics](#voice-and-connection-diagnostics)
- [Second SD card: Automotive Grade Linux](#second-sd-card-automotive-grade-linux)
- [Changing settings later](#changing-settings-later)
- [Versions and updates](#versions-and-updates): which release the Pi runs, safe updates and rollback
- [Headless checklist](#headless-checklist)
- [Troubleshooting](#troubleshooting)
- [How it works and why these models](#how-it-works-and-why-these-models)
- [What has and hasn't been tested](#what-has-and-hasnt-been-tested)

## What you need

- Raspberry Pi 5 (4 GB) and a microSD card: **32 GB recommended** (16 GB is the minimum; A2 class is faster).
- A **USB microphone** (a USB conference mic or USB webcam mic works well in a car).
- Sound out, one of:
  - a **USB speaker**,
  - a **USB-to-3.5 mm adapter** (a USB sound card) into the car's AUX input. The Pi 5 has **no 3.5 mm headphone jack**, so "AUX" always needs one of these,
  - the car stereo over **Bluetooth**.
- Power: the Pi 5 wants **5 V / 5 A over USB-C** (the official 27 W supply, or a car adapter rated for the Pi 5). Weak car chargers cause under-voltage, which the status page and "Hey Jarvis, system status" report.
- Windows PC with [Raspberry Pi Imager](https://www.raspberrypi.com/software/). Windows 10/11 already includes `ssh` and `scp`.
- For the image: **Docker Desktop** (running) and about 25 GB free disk on the PC. The PC downloads about 3.5 GB once (cached in `work\` for later builds).
- For the SSH route instead: internet on the Pi during setup (about 3 GB). After that, nothing needs internet.

## 1. Fill in the settings

In this folder, copy `car-jarvis.conf.example` to `car-jarvis.conf` and fill it in. The file explains each setting. For an image you need at least:

| Setting | What |
|---|---|
| `PI_USER`, `PI_PASSWORD` | your SSH login (password 8+ characters; also used for `sudo`) |
| `SSH_PUBLIC_KEY` | optional: your public key, to log in without the password |
| `WIFI_SSID`, `WIFI_PASSWORD` | the Wi-Fi the Pi joins (home Wi-Fi or your phone's hotspot) |
| `WIFI_COUNTRY`, `TIMEZONE` | e.g. `GB` and `Europe/London` |
| `HOTSPOT_PASSWORD` | 8+ characters, for the Pi's own Wi-Fi when it can't find yours |
| `JELLYFIN_PASSWORD` | for the Jellyfin music server account |

`car-jarvis.conf` holds passwords and is git-ignored. So is `output\`, because **the built image contains these passwords too**: keep the `.img` file private.

## 2. Build the image

In PowerShell, in this folder (with Docker Desktop running):

```bash
.\build.ps1
```

It takes **30–60 minutes** the first time; later builds reuse the downloads in `work\`. It:

1. downloads Raspberry Pi OS with Desktop (64-bit, current release; set `BASE_IMAGE=lite` for no desktop) and every model and program, checking each checksum,
2. sets up your login, SSH key, Wi-Fi (switched on, which a fresh card isn't), hotspot, hostname, time zone, locale and keyboard (what Imager's customisation would do), plus the desktop with automatic login, a virtual screen for when no monitor is plugged in, and VNC,
3. runs `setup.sh` inside the image under ARM emulation, installing Jellyfin, the voice assistant, Ollama with the local AI model, and all the services,
4. checks the result (services enabled at boot, Python voice libraries load, the wake-word model runs, Ollama sees the AI model) and writes `output\car-jarvis-build-report.txt`,
5. shrinks the image to about 9 GB (about 5.6 GB with `BASE_IMAGE=lite`): `output\car-jarvis.img`, with `car-jarvis.img.sha256` and the full log `output\build.log`.

Only one build can run at a time. If it stops, run it again; downloads are kept. To build with another settings file: `.\build.ps1 -Config other.conf`.

## 3. Flash it and start the Pi

1. Open Raspberry Pi Imager. **Device:** Raspberry Pi 5. **Operating system:** scroll down to **Use custom** and pick `output\car-jarvis.img`. **Storage:** your SD card.
2. When Imager asks about **OS customisation, choose No**: everything is already in the image (and the image doesn't read Imager's settings, so they'd do nothing).
3. Write the card, put it in the Pi, plug in the USB mic and speaker, and power it.
4. Wait **3–6 minutes**. The first boot grows the file system to fill the card (it may reboot once for this), makes the Pi's own SSH keys, and finishes Jellyfin's setup. Then you hear a chime and **"Car Jarvis is set up and ready…"**, with the network it joined.
5. Open `http://car-jarvis.local/` on a phone or laptop on the same Wi-Fi, or `ssh <PI_USER>@car-jarvis.local`.
6. **See the desktop:** install [RealVNC Viewer](https://www.realvnc.com/en/connect/download/viewer/) on your PC or phone, connect to `car-jarvis.local` (or the Pi's IP address), and log in with `PI_USER` / `PI_PASSWORD`. You get the Pi's full desktop, with a terminal, file manager and browser. TigerVNC Viewer 1.13 or newer also works.

Every later boot ends with a short "Jarvis ready" (set `ANNOUNCE_READY=no` to turn it off). A boot report is in `/var/log/car-jarvis-boot.log`. The project folder with your settings is in `~/car-jarvis-pi` on the Pi; to change Wi-Fi or other settings later, edit `~/car-jarvis-pi/car-jarvis.conf` and run `sudo bash ~/car-jarvis-pi/setup.sh`.

Then [test the mic and speaker](#test-the-mic-and-speaker) and go through the [headless checklist](#headless-checklist).

## Alternative: install over SSH

Use this instead of building an image if you'd rather install on a Pi directly. Fill in `car-jarvis.conf` as above. `PI_USER`, `PI_PASSWORD`, `SSH_PUBLIC_KEY` and `WIFI_SSID` aren't used here (Imager sets them; leave `WIFI_SSID` empty unless you want to add another network). `TIMEZONE` and `WIFI_COUNTRY` *are* applied by setup and replace what you chose in Imager, so set them to yours or leave them empty.

### Flash the SD card with Raspberry Pi Imager

1. Put the SD card in the PC and open Raspberry Pi Imager.
2. **Device:** Raspberry Pi 5.
3. **Operating system:** *Raspberry Pi OS (other)* → **Raspberry Pi OS Lite (64-bit)**. It must be the 64-bit Lite version based on Debian 13 "trixie" (the current one); setup refuses anything else.
4. **Storage:** your SD card.
5. When Imager offers **OS customisation** ("Would you like to apply OS customisation settings?" → *Edit settings*, or the customisation steps in newer Imager versions), fill in exactly these:

   | Setting | Value |
   |---|---|
   | Hostname | `car-jarvis` (the same as `PI_HOSTNAME` in car-jarvis.conf) |
   | Username | your choice, e.g. `jarvis-admin` (lowercase) |
   | Password | your choice. You need it for SSH and `sudo` |
   | Wireless LAN / Wi-Fi: SSID | your home Wi-Fi (or your phone's hotspot) name, exactly |
   | Wireless LAN / Wi-Fi: Password | that network's password |
   | Wireless LAN country | your country, e.g. GB, US, GH |
   | Locale: Time zone | yours, e.g. Europe/London |
   | Locale: Keyboard layout | anything (there's no keyboard) |
   | Services / Remote access: **Enable SSH** | **on**, with "Use password authentication" (or paste your public key under "Allow public-key authentication only") |
   | Raspberry Pi Connect | off (not needed) |

6. Save, choose **Yes** to apply the settings, and write the card. Imager then verifies it.

### First boot and SSH

1. Put the card in the Pi and power it. Nothing else needs plugging in yet (you can plug in the USB mic and speaker now or later).
2. Wait about **2–3 minutes**: the first boot expands the file system (it may reboot once).
3. On the PC, in PowerShell:

   ```bash
   ssh jarvis-admin@car-jarvis.local
   ```

   Use your own username. Type `yes` to trust the Pi the first time, then your password. If `car-jarvis.local` isn't found, see [Troubleshooting](#troubleshooting).

### Copy this folder to the Pi and run setup

From PowerShell **on the PC**, in the folder that contains `car-jarvis-pi` (`C:\LocGit\android app`):

```bash
scp -r car-jarvis-pi jarvis-admin@car-jarvis.local:
```

If you've built an image before, first move `car-jarvis-pi\work` and `car-jarvis-pi\output` out of the folder (or delete them): they hold several GB that the Pi doesn't need.

Then on the Pi (over SSH):

```bash
cd car-jarvis-pi && sudo bash setup.sh
```

It shows each step and logs everything to `/var/log/car-jarvis-setup.log`. If it stops (power cut, lost Wi-Fi, a failed download), **run the same command again**: finished steps are skipped and the step that failed is retried. To change settings later, edit `car-jarvis.conf` and rerun it; it's safe to run any number of times.

Rough times on a Pi 5 with ordinary home broadband (mostly download time):

| Step | What | Time |
|---|---|---|
| packages | audio, Bluetooth, player, Python tools from apt | 2–5 min |
| jellyfin | Jellyfin server from Jellyfin's apt repository | 2–4 min |
| python | voice libraries (onnxruntime, Vosk, Piper), hash-checked | 1–3 min |
| whisper | Whisper tiny.en speech model, ~80 MB | under 1 min |
| voices | four more Jarvis voices, ~360 MB | 1–3 min |
| youtube | yt-dlp and Deno in their own venv | about 1 min |
| models | wake word, speech recognition and voice models, ~110 MB | under 1 min |
| ollama | Ollama runtime (downloads 1.5 GB, keeps ~60 MB) | 3–10 min |
| kuksa | KUKSA databroker (only with `KUKSA=on`) | under 1 min |
| app, system, network, services | Car Jarvis files, hostname, hotspot, systemd | under 1 min |
| llm-model | the local AI model (`LOCAL_LLM_MODEL`: qwen2.5:3b in the example config, ~2 GB; 1.5b is ~1 GB) | 2–10 min |
| jellyfin-setup | Jellyfin account, Music library, API key | about 1 min |
| selftest | service check, speaker and mic test | about 30 s |

Total: usually 20–45 minutes. Set `LLM=off` in the config to skip the two AI downloads (about 3.5 GB). Other options: `sudo bash setup.sh --redo models` repeats a step, `--no-test` skips the audio test, `--list` lists the steps.

At the end, setup:

- finds the USB mic and speaker and writes their names into `/etc/car-jarvis/jarvis.conf`,
- plays a chime and says "Hello, I am Car Jarvis…" through the speaker,
- records 4 seconds from the mic (speak when it asks) and prints the level and what it understood,
- prints the addresses below.

Finally, check that everything comes back on its own:

```bash
sudo reboot
```

#### Skipping big downloads (optional)

If the Pi's internet is slow, you can download files on the PC, put them in a `downloads` folder inside `car-jarvis-pi` before the `scp`, and setup uses them instead (it still checks their checksums). File names must match: `ollama-linux-arm64.tar.zst` (Ollama v0.40.13), `vosk-model-small-en-us-0.15.zip`, `en_GB-alan-medium.onnx`, `en_GB-alan-medium.onnx.json`, and the three openWakeWord `.onnx` files. The Whisper files and the extra voices are always downloaded. The URLs are at the top of `setup.sh`. This is rarely faster, since the files still travel over Wi-Fi.

## Test the mic and speaker

On the **status page** (`http://car-jarvis.local/`): *Play test sound* for the speaker, *Record 4 s, play back and transcribe* for the mic, and a live mic level meter. Or over SSH:

```bash
jarvis speaker-test
jarvis mic-test
jarvis say "Testing, one two three"
jarvis status
```

Then say **"Hey Jarvis"**: you'll hear a rising two-note chime. Then say **"what time is it"**. The status page shows what it heard and answered.

## Voice commands

Say "Hey Jarvis", wait for the chime (or don't, it keeps listening), then:

| You say | It does |
|---|---|
| "play Bohemian Rhapsody", "play Queen", "play the album Abbey Road", "play the playlist Road Trip", "play Hello by Adele" | finds it in Jellyfin (tolerant of misheard words) and plays it |
| "play some music", "shuffle" | shuffles your whole library |
| "pause", "resume", "next", "previous", "stop" | music control |
| "what's playing?" | says the song and artist |
| "volume up" / "louder", "volume down" / "quieter", "set volume to 40", "mute", "unmute" | volume (also for its own voice) |
| "what time is it?", "what's the date?" | time and date (warns if the clock hasn't been synced) |
| "set a timer for 10 minutes", "how long is left?", "cancel the timer" | timers |
| "system status", "are you OK?" | services up or down, CPU temperature, memory, power problems, network |
| "what's my IP address?", "am I online?" | network info |
| "how hot are you?" | CPU temperature |
| "scan the music library", "how many songs do I have?" | Jellyfin library |
| "what's the weather?" | weather (needs internet and `WEATHER_LAT`/`WEATHER_LON`) |
| "shut down", "restart" | powers off or reboots after 10 s; "Hey Jarvis, cancel" stops it |
| "what can you do?" | lists commands |
| anything else ("who wrote Hamlet?") | answered by the cloud AI when online and configured, otherwise the local AI (a few seconds) |
| "what's my coolant temperature?", "is the engine hot?" | engine coolant temperature, and whether that's normal |
| "how much gas is left?", "check the battery", "how fast am I going?", "what's the RPM?" | live car data from the OBD adapter |
| "how's the car?" | a quick summary: engine temperature, battery, fuel, RPM |
| "check engine codes", "what's wrong with my car?" | reads the trouble codes and explains them in plain English |
| "clear the check engine light", then "confirm clear codes" | clears the codes (only after you confirm) |
| "how's my fuel economy?", "how far have I driven?", "last trip" | the current or last trip: distance, time, MPG |
| "open YouTube", "open music", "show me the map", "open settings" | switches every open dashboard to that screen |
| "switch to the midnight theme", "dark mode", "show the map on home", "use 24-hour clock", "turn off internet for maps", "turn off the greeting" | dashboard settings |
| "restart the music player" (or navigation, speech, mic, car data, Bluetooth, sound, dashboard, Wi-Fi, music library, AI), "restart yourself" | restarts that service, or all of Jarvis |
| "what's not working?", "is navigation running?" | service checks |
| "connect to the car stereo", "disconnect Bluetooth", "where is the sound going?" | Bluetooth and sound output |
| "sign in to YouTube", "show the video", "restart the song" | YouTube sign-in on the Pi's screen; the video on the dashboard when parked |
| "what version are you?", "shut down in 10 minutes" | version; timed shutdown |
| "help with YouTube" (or music, navigation, the car, settings, ...) | examples for that topic; the full list is under "What can I say?" on the dashboard's Jarvis screen |

More commands are in their own sections: [navigation](#navigation-and-search) ("navigate to …", "how far"), [YouTube](#youtube) ("play … on YouTube"), [car smarts](#car-smarts) ("when is my next oil change", "find the nearest gas station") and [memory](#jarvis-remembers) ("remember that …", "remember this place as the gym").

Music pauses while you talk to it and resumes afterwards.

## Addresses

On home Wi-Fi use `car-jarvis.local` (or the Pi's IP). On the Pi's own hotspot use `192.168.4.1`.

| What | Address |
|---|---|
| Status and test page | `http://car-jarvis.local/` |
| Jellyfin (web, or the Jellyfin phone app) | `http://car-jarvis.local:8096/`, sign in with `JELLYFIN_USER` / `JELLYFIN_PASSWORD` |
| SSH | `ssh <your user>@car-jarvis.local` |
| Media network share (if `SAMBA_PASSWORD` is set) | `\\car-jarvis.local\Media` |
| Car hotspot | Wi-Fi `HOTSPOT_SSID`, then `http://192.168.4.1/` |

Internal only (127.0.0.1): assistant 8091, voice (text-to-speech) 8092, audio output 8093, car data 8094, navigation 8095, YouTube audio relay 8097, Ollama 11434.

## Adding music

Put files in `/srv/media/music` (any folder layout; MP3, FLAC, M4A, OGG…). Jellyfin notices new files by itself. From the PC:

```bash
scp -r "C:\Users\you\Music\Some Album" jarvis-admin@car-jarvis.local:/srv/media/music/
```

Or use the `Media` network share if you set `SAMBA_PASSWORD`. Then say "Hey Jarvis, scan the music library" if it doesn't show up within a minute.

## Bluetooth to the car stereo

1. Put the car stereo in pairing mode ("add device" / "pair phone").
2. On the status page, *Bluetooth* → **Scan** → **pair** next to the car. Accept on the car's screen if it asks.
3. With `AUDIO_OUTPUT=auto` (the default), sound goes to the car whenever it's connected and to the USB speaker otherwise. The Pi reconnects by itself whenever the car is in range.

Over SSH instead: `bluetoothctl`, then `scan on`, `pair XX:XX:…`, `trust XX:XX:…`, `connect XX:XX:…`, and put the address in `BT_DEVICE`.

## In the car

What goes where (the plan from the Mazda CX-5 handoff, Oct 31 2026):

```
Vgate iCar Pro BLE --Bluetooth LE--> Raspberry Pi 5 --Wi-Fi--> Tablet (hotspot + dashboard)
  (OBD-II port)                       |  ^
                                      |  | USB mic (wake word)
                                      v
                   Mazda Connect (Bluetooth: car speakers; car mic during a "call")
```

### OBD adapter (car data)
- Use a **Bluetooth LE** ELM327 adapter such as the **Vgate iCar Pro BLE 4.0**, not a Wi-Fi one: the Pi's Wi-Fi can only join one network, and a Wi-Fi dongle would cut it off from the tablet and the internet.
- Plug it into the OBD-II port under the dashboard and turn the car on. No pairing needed: `jarvis-obd` finds it by name, connects, and reconnects every time the car starts (the Vgate sleeps 30 minutes after the engine stops). If it isn't found, put its address in `OBD_ADDRESS`.
- It reads standard engine data: RPM, speed, coolant, intake air, load, throttle, airflow, fuel level and battery voltage, plus trouble codes. Mazda-only data (tire pressures, door locks) needs manufacturer messages: a later stretch goal.
- **Warnings** are spoken automatically: coolant at 110 °C / 230 °F or more, or low battery voltage (thresholds in the config).
- **Trips** are logged to `/var/lib/car-jarvis/trips.db` with distance, time, fuel used (worked out from airflow) and MPG.
- Units follow `UNITS`: set `UNITS=imperial` for °F, mph and MPG.
- Check it: `curl -s localhost:8094/state` on the Pi, or `journalctl -u jarvis-obd -f`.
- **KUKSA / VSS:** `jarvis-obd` also publishes the data to a KUKSA databroker as standard [VSS](https://covesa.github.io/vehicle_signal_specification/) signals (`Vehicle.Speed`, `Vehicle.Powertrain.CombustionEngine.Speed`, `...EngineCoolant.Temperature`, `Vehicle.Powertrain.FuelSystem.RelativeLevel`, `Vehicle.LowVoltageBattery.CurrentVoltage`, trouble codes in `Vehicle.Diagnostics.DTCList`, and more). KUKSA is the vehicle data hub Automotive Grade Linux uses, so on the [AGL card](#second-sd-card-automotive-grade-linux) the AGL home screen shows the real car. On this card it's optional: `KUKSA=on` runs a local databroker.

### Tablet dashboard
- Turn on the tablet's hotspot and add it to `car-jarvis.conf` as `WIFI3_SSID` / `WIFI3_PASSWORD`, with a fixed address in `WIFI3_STATIC_IP` (Android hotspots often don't resolve `car-jarvis.local`). Find the range by connecting your phone to the hotspot and looking at its IP (e.g. `192.168.43.23` → use `192.168.43.50`).
- On the tablet, open `http://<that address>/dash` and add it to the home screen, or use a kiosk browser app, for a full-screen dashboard: speed, RPM, coolant, battery, fuel, live and trip economy, what's playing, whether Jarvis is listening, and a button to read trouble codes. Set the tablet's screen timeout to "never" while charging.
- The tablet's hotspot also gives the Pi internet (weather, cloud AI, notifications).

### Car audio (Bluetooth)
- Pair the car from the status page (*Bluetooth → Scan → pair*). The Pi offers itself as a music player (A2DP) **and** as a phone (hands-free audio gateway), so Mazda Connect can treat it like a phone. Music and Jarvis's replies play through the car speakers.
- **Car mic (`CAR_MIC=yes`, experimental):** after the USB mic hears "Hey Jarvis", the Pi opens a short Bluetooth "call" so the car turns the radio down and its own microphone records your command. The car mic only works during such a "call", so the USB mic is still needed for the wake word.
- Things to test in the car: whether Mazda Connect keeps both the Pi and your phone connected, which one gets real calls, what happens with CarPlay/Android Auto, and whether the steering-wheel talk button (it sends a voice-recognition request to the "phone") reaches the Pi.
- The Pi 5's single Bluetooth radio handles both the OBD adapter (BLE) and the car (Classic). If audio stutters while car data is being read, add a cheap USB Bluetooth dongle.

### Car power and the SD card
- Power the Pi from a 12 V→5 V 5 A USB-C converter on an **ACC (switched) fuse** with an add-a-fuse tap, so it starts with the car and with the Start-X remote start.
- Cutting power without a shutdown can corrupt the SD card. Two ways to protect it:
  1. **Safe shutdown on ACC off:** give the Pi a few seconds of power after ACC drops (a small UPS/supercap HAT), and wire an ACC-sense signal through an optocoupler (or divider) to a GPIO pin. Set `ACC_SENSE_GPIO` (BCM number) and `ACC_OFF_DELAY`; `jarvis-power` then says "Car is off. Shutting down." and powers off. **Never connect 12 V to a GPIO pin.**
  2. **Read-only root file system** (`sudo raspi-config` → Performance → Overlay File System). Very robust, but nothing you change survives a reboot (new music, paired devices, logs, trips), so turn it on only once everything is set up, and off again to make changes.
- Mount the Pi where the Active Cooler gets airflow, out of direct sun.

### Remote start (Phase 2)
`esp32-remote-start/` has firmware for an ESP32 at home that presses a spare fob's **lock** button in the Start-X sequence (never unlock); see its README for wiring and flashing. Remote start powers up the car and the Pi; when the Pi finds the engine running within 10 minutes of booting with the car parked, it sends your phone "Car's running. Engine at X°F" through [ntfy](https://ntfy.sh) (set `NTFY_TOPIC`, and subscribe to the same topic in the ntfy app). Range is limited to the fob's range from the ESP32.

### Shopping list
| Item | ~Cost | Notes |
|---|---|---|
| ~~Raspberry Pi 5 Active Cooler~~ | — | done |
| 12/24 V → 5 V 5 A USB-C step-down converter + add-a-fuse kit | ~$25 | on an ACC fuse |
| Official 27 W Pi 5 power supply | ~$13 | optional, for the bench |
| Vgate iCar Pro **Bluetooth 4.0 (BLE)** | $24–28 | sleeps 30 min after the engine stops |
| Small USB mic (omni, plug-and-play) | $10–20 | for the wake word |
| USB Bluetooth dongle | ~$10 | only if car audio and OBD clash |
| UPS/supercap HAT | ~$20–40 | only for safe shutdown on ACC off |
| ESP32 dev board + relay/optocoupler + spare fob | ~$15 + fob | Phase 2 remote start |

Tip from the plan: try the Vgate first with a free app (e.g. Car Scanner) on the tablet, and let the data you actually look at decide what to add next.

### Later ideas
GPS tracking and anti-theft, Mazda-specific CAN data (TPMS, locks), a 3D printer dashboard (Moonraker API), a wall-mounted smart home panel.

## Navigation and search

The dashboard's Search and Navigate screens, and voice commands like "navigate to Independence Hall", "how far", and "stop navigation".

- **Offline:** map, place search and routing run on the Pi from data built for your region (Pennsylvania and New Jersey by default, about 2.6 GB). Routes come from Valhalla, places and map data from OpenStreetMap.
- **Online:** with internet, search also asks Photon, and a route outside the offline map goes to the public OSRM server. There's no live traffic. Turn this off with "Internet for maps" in Settings, or `NAV_ONLINE=off`.
- **GPS:** plug in a USB receiver (u-blox based works well); gpsd finds it. Without one you can search, but routes need a starting point: a previous fix, or `WEATHER_LAT` and `WEATHER_LON` in the config.

Build the data on the PC, then install it:

```powershell
docker run --rm -v "${PWD}/nav:/nav:ro" -v "${PWD}/work/nav-data:/out" debian:trixie bash /nav/build-nav-data.sh
.\install-nav-data.ps1
```

Set `NAV_REGIONS` (Geofabrik paths) and `NAV_BBOX` on that `docker run` for other areas. `test/test_nav.py` drives the real service over the data with a simulated GPS.

## Hearing, answers and voice

- **Hearing:** two speech recognizers listen to each command. Vosk follows along as you talk and notices when you stop; then Whisper (tiny.en, about a second on the Pi 5) transcribes the whole thing far more accurately. Whichever version is a real command wins, so "YouTube", names and places come out right.
- **Follow-ups:** when Jarvis asks something back ("Want me to take you there?") or after an AI answer, it listens once more without "Hey Jarvis", after a chime.
- **Answers:** with internet and a Claude API key (Settings, Answers; get one at console.anthropic.com, about a cent a day), open questions go to Claude. Otherwise the Pi answers with its own model: Smarter (Qwen 2.5 3B, a few seconds) or Faster (1.5B). The AI is told the time and date, what you've asked it to remember, and the recent conversation.
- **Voice:** Settings, Voice: Alan (UK, the original), Northern English, and the natural-sounding Ryan (US), Lessac (US) and Cori (UK), at normal or a slightly faster pace. "Hear it" tries the choice. Jarvis starts talking after the first sentence is ready.

## Car smarts

Jarvis can't read the odometer, so it adds up the trips the OBD adapter logs.

- "The car has 45,000 miles" sets the count; "what's the mileage" reads it.
- "I just got an oil change" (or "I had the tires rotated", "I changed the air filter") records the service. "When is my next oil change" answers from the intervals: oil 5,000 miles or six months, tire rotation 7,500 miles, air filter 15,000 miles. The greeting mentions anything due within 300 miles or two weeks.
- "Where did I park" says where the car was last (with the GPS) and shows it on the dashboard map.
- "Find the nearest gas station" (or coffee, food, restaurant, parking, charging station, hospital, pharmacy, ATM, grocery store, restroom), then "yes" or "take me there". From the offline map, so it works without internet.
- Low fuel: below 15 percent (`LOW_FUEL_PCT`) while driving, Jarvis says so, at most every half hour, with the closest gas station.

## YouTube

YouTube plays through the same speakers as your music, as sound while driving. The video shows on the dashboard only when the car is parked: speed 0 from the car, or from the GPS. It needs internet.

- **Voice:** "play Bob Marley on YouTube", "YouTube lofi hip hop", "play the latest from MKBHD", "play the Huberman Lab podcast", "play a mix of Bob Marley", "resume my podcast". A song continues as a YouTube mix.
- **Dashboard:** The YouTube button (between Music and Jarvis) opens a screen with its own search, your lists (Subscriptions, Watch later, Liked, Playlists, Continue), and **Watch** when parked. Search also shows YouTube results under Music. Some videos (often official music) can't be shown outside YouTube; they keep playing as sound.
- **Your account (optional):** subscriptions, playlists, Watch later and liked videos need your YouTube sign-in. On the dashboard: Settings, YouTube account, **Sign in to YouTube**. Google's normal sign-in page opens in a browser on the Pi's screen; with no screen attached, connect to `car-jarvis.local` with VNC Viewer from your PC. Sign in (2-step verification works), wait for Settings to say "Signed in", then close that browser. Your password only goes to Google: the Pi keeps the sign-in cookies in `/var/lib/car-jarvis/youtube/`. **Sign out** in the same place removes them. Then you can say "play my subscriptions", "play my watch later", "play youtube playlist road trip". (Another way: export cookies from Chrome with an extension such as "Get cookies.txt LOCALLY" and run `.\install-youtube-cookies.ps1 path\to\cookies.txt`.)
- **Podcasts resume:** videos over 15 minutes remember where they stopped.

How it works: yt-dlp (with Deno, which it needs for YouTube) lives in its own venv at `/opt/car-jarvis/ytdlp`, and `jarvis-ytdlp-update.timer` updates it weekly, because YouTube changes often and an old yt-dlp stops working. YouTube refuses the player's own connections, so jarvis-brain relays the audio on `127.0.0.1:8097`. TikTok isn't included: its For You and trending feeds can't be read without the app.

## Jarvis remembers

Everything stays on the Pi, in `/var/lib/car-jarvis/memory.db`.

- **Your name and notes:** "my name is …", "remember that my oil change is due in March", "remember to pick up the dry cleaning", "what do you remember", "forget about the oil change", "forget that", "forget everything" (it asks you to confirm).
- **Places:** "remember this place as the gym" while parked there (needs the GPS), then "take me to the gym".
- **Usual trips:** every navigation is noted by day and hour. After two trips to the same place around the same time on weekdays (or weekends), it offers that trip. "Where do I usually go" lists them.
- **Conversations carry on:** your last few questions and answers (up to 3 days old) go to the LLM with each new question, so "how many people live there" follows "what's the capital of France". "Where were we" repeats the last exchange.
- **Greeting:** once each time the Pi starts, it says good morning (by name), the weather where the car is, reminders saved as "remember to …", and offers your usual trip. Say "yes" to go.

Settings on the dashboard turn the greeting and remembering conversations off, list everything it remembers, and forget any of it.

## Voice and connection diagnostics

Open **Settings → Voice & connections**, or the matching button on the Jarvis screen. The panel shows the configured Pi microphone, input level, listener status, last wake detection and recognized words, reply output and volume, and Wi-Fi, OBD, car-audio and GPS states. It refreshes with the existing dashboard status polls. Missing and stale listener status are shown explicitly; a quiet input alone does not mean the microphone has failed.

**Record 4s + playback** captures the Pi microphone, transcribes the sample and plays it through the selected Pi output. **Test speaker** plays the existing chime and spoken test. Neither test runs just from opening the page. **Set reply volume 40%** restores a moderate audible level and unmutes output using the existing volume API.

Expand **Reconnect & restart** for targeted wake-listener, speech-recognition, OBD, car-audio or navigation restarts. Restarting car audio retries the saved stereo; it does not pair a new device. Success means the restart request completed; check the connection status afterwards. Buttons stay disabled during a request, and errors are displayed in the panel. The full status-page link remains available for pairing, logs and advanced troubleshooting.

## Dashboard themes and settings

The gear icon on `/dash` opens Settings: seven themes (Graphite, Midnight, Canyon, Daylight, CX-5 Glass, Obsidian Glass, Midnight Cockpit; say "switch to the cockpit theme"), Home background (artwork or live map), 12- or 24-hour clock, Internet for maps, volume, Voice, Answers (Smarter or Faster local AI, Claude key), YouTube account, What Jarvis remembers, Make it yours (below), Voice & connections, and the Version. They're saved on the Pi, so every screen showing the dashboard matches (a few view choices, noted below, are kept per browser).

CX-5 Glass adds a white 2019 Mazda CX-5 render, smoked glass cards, cyan lighting and red accents. Select it in Settings or say "Hey Jarvis, switch to the glass theme" ("Mazda theme" also works). It uses the existing OBD readings and hides the vehicle art while the home map is shown. The light sweep and listening waveform respect reduced-motion preferences; the car image itself is static. Designed for a 2560 × 1600 Pixel Tablet in landscape. The theme also includes a skippable 1.8-second Mazda startup intro once per browser tab session, a Preview Mazda intro button in Settings, and a vehicle image in the theme picker. Automatic intro playback is skipped for reduced-motion users. The decorative Mazda emblem is AI-rendered, not an official logo file.

The CX-5 Glass vehicle card defaults to the overhead view. Use the view buttons to return to the original angle; this choice is saved per browser. SVG assets are served locally and work offline.

The dashboard does not simulate headlights. Beam artwork is shown only for a fresh verified OBD headlight-on reading and is removed if the reading is off, stale, invalid or disconnected. The current standard-PID reader does not decode a verified 2019 CX-5 headlight signal, so headlight status is unavailable and the artwork stays off. A verified Mazda decoder is still needed; time of day, dashboard theme, engine state and voltage are not substitutes. No unverified manufacturer-specific diagnostic requests are sent.

CX-5 Glass gauges: Home includes the speed/RPM dial; Drive adds a speed marker plus coolant, voltage and fuel arcs. Existing warning thresholds and unit settings remain in use. Gauges clear expired or unreachable readings, including battery voltage.

In CX-5 Glass, the Drive screen now offers Speed and RPM focus buttons. The selected focus also appears on Home and is saved per browser. RPM focus has a 0–7,000 RPM visual scale with the SKYACTIV-G 2.5 non-turbo redline marked at 6,500 RPM and keeps speed as a secondary reading. No-data states clear both dial modes.

Engine profile: 2019 SKYACTIV-G 2.5 naturally aspirated. Mazda lists a 6,500 RPM redline in its [2019 CX-5 specification deck, page 9](https://news.mazdausa.com/download/2019-Mazda-CX-5-Press-Kit-Spec-Deck.pdf). Both RPM arcs mark that zone, and RPM readouts change color at or above it. The visual scale remains 0–7,000 RPM; this scale endpoint is not the redline. No boost gauge is included.

### Music screen

The Music screen also shows current playback progress, a seek slider and an Up next button. Up next lists the current queue and lets you jump to a Jellyfin track; unavailable or replaced queue entries return an explicit error.

### Drive and Park layouts, Make it yours, trip history

Settings → Make it yours sets automatic/Drive/Park layout, vehicle/music/map emphasis, card spacing, following the tablet's light/dark appearance, and local history capture. Current microphone, volume, voice, memory and other settings are preserved. Auto uses fresh OBD or valid GPS speed, waits ten seconds at zero speed before the full layout, and labels missing speed as unknown. After driving, lost speed data keeps the Drive layout. A manual full layout does not mean the transmission is in Park. Movement overrides a requested Park layout. Video requires fresh stationary data; unknown speed does not unlock it.

Drive → Trips & health opens completed OBD trip totals, recorded GPS route traces with a position scrubber, coolant/voltage/RPM trends, fault scans, service records and navigation arrivals. Trips from before 1.5 keep their totals but have no GPS trace. Fuel and economy are airflow-based estimates. Missing samples are shown as missing, never as zero. When you arrive somewhere, a summary appears after stationary data is confirmed, with matching explicit saved notes where available.

`jarvis-history` quietly samples fresh, connected OBD data every ten seconds while the engine runs. It keeps `vehicle-history.db` on the Pi: up to 90 days and 100,000 samples plus 5,000 events. Pause capture in Settings; existing history remains available. It does not automatically scan or clear trouble codes, record microphone audio, speak, or notify anyone. Standard supported PID/readout information appears in Settings; Mazda-specific doors, TPMS, gear and lighting states still require real hardware verification.

## Second SD card: Automotive Grade Linux

The same Car Jarvis on [Automotive Grade Linux](https://www.automotivelinux.org/) (AGL), the Linux Foundation's open car head-unit platform, for a second SD card: swap cards to switch between them.

**What you get:** AGL unagi 21.0.4 (the long-term release) with its Flutter car home screen, plus Car Jarvis: wake word, speech, assistant, music player, Jellyfin, local AI, web status page and tablet dashboard, and car data. The car data feeds AGL's own vehicle data hub (KUKSA), so the home screen's speed, RPM and fuel gauges show your car.

**How it's built** (`build-agl.ps1`, two stages):
1. **AGL base image (Yocto).** AGL is built from source with Yocto in Docker: AGL's Pi 5 demo image plus `agl/meta-car-jarvis`, a small layer adding what Car Jarvis needs (mpv, libatomic, raspi-utils, sudo, jq...). It uses the same settings as AGL's own release build, so most of it comes from AGL's public prebuilt cache. The Yocto workspace lives in the Docker volume `car-jarvis-agl` (~100 GB). First build: hours; later ones reuse it.
2. **Car Jarvis.** Like `build.ps1`: unpacks the base image and runs `agl/setup-agl.sh` inside it: Python packages (`agl/requirements-agl.txt`, hash-pinned for AGL's Python 3.12), models, Jellyfin, Ollama, the services and your settings.

```powershell
.\build-agl.ps1                 # both stages; output\car-jarvis-agl.img
.\build-agl.ps1 -Stage image    # only stage 2 (after changing code or settings)
```
Stage 2 reuses the local AI model downloaded by `build.ps1`, so build the Raspberry Pi OS image once first (or set `LLM=off`). Flash `output\car-jarvis-agl.img` like the other image (Imager → Use custom, no customisation).

**On the AGL card:**
| | |
|---|---|
| Address | `car-jarvis-agl.local` (or `AGL_HOSTNAME`): status page, `/dash`, Jellyfin on 8096 |
| Login | SSH as `PI_USER` with `PI_PASSWORD` or your key; `sudo` works. AGL's passwordless root login is turned off. |
| Screen | AGL's home screen on the Pi's HDMI or touchscreen (no desktop or VNC) |
| Wi-Fi | connman joins `WIFI_SSID`, `WIFI2_SSID`, `WIFI3_SSID` (with `WIFI3_STATIC_IP`) |
| Sound | through AGL's PipeWire to its default speaker (HDMI, USB) |
| Car data | `jarvis-obd` → AGL's KUKSA databroker (TLS, AGL's demo provider token) |

**Not on the AGL card yet:** the fallback hotspot (`jarvis-network` is NetworkManager-based), Bluetooth audio to the car (bluez-alsa; AGL's Bluetooth is set up as a head unit receiving a phone's audio), the car's hands-free mic, the desktop and VNC, and the Samba share. Everything else works the same, including `jarvis status`.

## Changing settings later

- The live settings are in `/etc/car-jarvis/jarvis.conf` on the Pi. Edit with `sudo nano /etc/car-jarvis/jarvis.conf`, then `jarvis restart`.
- For the hotspot, extra Wi-Fi, hostname, time zone or a different local AI model, edit `car-jarvis.conf` in the `car-jarvis-pi` folder and rerun `sudo bash setup.sh`.
- Changed mic or speaker: set `MIC_DEVICE` / `USB_SPEAKER` back to `auto` in `/etc/car-jarvis/jarvis.conf` (or to part of the name shown by `arecord -l` / `aplay -l`) and run `jarvis restart`.
- Another Wi-Fi network: `sudo nmcli device wifi connect "Name" password "secret"` (saved for good).

## Versions and updates

Current release: **1.11.0**. See [CHANGELOG.md](CHANGELOG.md) for the graphics, audio/Bluetooth and Jellyfin changes.

Each release has a number in `overlay/opt/car-jarvis/VERSION`, a scoped Git commit and a matching tag (`v1.6.0`, ...). Pi deployments also have timestamped rollback snapshots. A local commit/tag does not imply it has been pushed to GitHub.

- **On the Pi:** Settings shows the installed version and commit from `/opt/car-jarvis/VERSION` and `BUILD`. The build metadata should identify the app code actually deployed.
- **For each completed change:** update `CHANGELOG.md`, bump the patch version for fixes or the minor version for new features, run relevant checks, then commit the scoped code, assets, tests and documentation together. Keep unrelated pending work out of the release. Tag the release after committing; publish to the remote when requested.
- **Secrets:** never stage `car-jarvis.conf`, credentials, generated images of SD cards, cookies, private runtime state or `BUILD`. Review the staged diff before committing.
- **Going back:** `.\update-pi.ps1 -Rollback` restores the previous Pi code snapshot. For a Git release, check out its tag, deploy the code, then return to the working branch. Current runtime configuration and databases are preserved during code rollback.

### Updating the Pi safely

From 1.5, `.\update-pi.ps1` does a code-only update with syntax validation, a Pi-side snapshot, service restarts and health checks. It installs the current commit exactly as committed (files that aren't committed are listed and left out; `-WorkingCopy` installs this folder as it is, and Settings then says so). Any Python change restarts every Jarvis service, since the modules load each other; dashboard-only changes restart just the web service. A service counts as healthy only if it's still running about 12 seconds later without having restarted. Failed health checks restore the previous code automatically. `.\update-pi.ps1 -CheckOnly` uploads and validates without installing. `.\update-pi.ps1 -Rollback` restores the code from before the last update (running it again doesn't bring the broken code back); `-Release <name>` chooses a snapshot. Current microphone settings, live configuration, models, Python environment and live databases stay in place during code rollback.

On the Pi, `sudo jarvis-release list` lists snapshots; `sudo jarvis-release snapshot` creates a recovery snapshot. The last three release snapshots live under `/var/backups/car-jarvis/releases`, protected for root access. They include code and private recovery copies of configuration/JSON/SQLite state; these copies may contain older history than the live history retention window. Code rollback does not automatically restore those data copies. `-FullInstall` retains the previous full installer for dependency or service-definition changes; code-only updates do not install new packages or systemd units. The first install of 1.5 (with `-FullInstall`) adds the new history unit and updater helper. The updater keeps its own copy at `/usr/local/lib/car-jarvis-release.py`, refreshed from `carjarvis/release.py` after each install.

The updater and recorder were tested with isolated fixture databases and failure injection. Hardware-dependent vehicle data, GPS reception, automatic in-car transitions and manufacturer-specific signals still need a real-car test.

## Headless checklist

Check each over SSH after the first boot (image) or after setup (SSH route), and again after a reboot (`sudo reboot`, wait a minute, reconnect):

| Check | Command | Expected |
|---|---|---|
| Boots to the desktop, no setup wizard | `systemctl get-default` | `graphical.target` (`multi-user.target` with `BASE_IMAGE=lite`) |
| VNC | `systemctl is-active wayvnc`, then connect with RealVNC Viewer to `car-jarvis.local` | `active`; you see the desktop |
| Reachable by name | from the PC: `ping car-jarvis.local` | replies |
| SSH starts at boot | `systemctl is-enabled ssh` | `enabled` |
| Time zone and locale | `timedatectl; locale` | your time zone and locale |
| On Wi-Fi | `nmcli -t -f NAME,DEVICE connection show --active` | a Wi-Fi connection on `wlan0` (`jarvis-wifi` with the built image, your network's name with Imager); `jarvis status` shows the network's real name |
| Hotspot is ready | `nmcli connection show jarvis-hotspot \| grep ssid` | your `HOTSPOT_SSID` |
| All services up | `jarvis status` | every line `active`, except `smbd` (only with `SAMBA_PASSWORD`) and `ollama` (only if the AI is on) |
| Services start with nobody logged in | `systemctl list-unit-files 'jarvis-*' jellyfin.service ollama.service` | `enabled` |
| Mic detected | `arecord -l; grep '^# Mic' /etc/asound.conf` | your USB mic (in both) |
| Speaker detected | `aplay -l; curl -s localhost:8093/state` | `"output": "USB: …"` or `"Bluetooth"` |
| Speaker works | `jarvis speaker-test` | you hear a chime and a sentence |
| Mic works | `jarvis mic-test` | `"verdict": "good"` and your words |
| Wake word | say "Hey Jarvis", then `journalctl -u jarvis-listen -n 5` | `wake word (score 0.9…)` |
| Whole chain | say "Hey Jarvis, what time is it?" | it answers |
| Jellyfin | `curl -s localhost:8096/System/Info/Public` | JSON with `"StartupWizardCompleted":true` |
| Assistant ↔ Jellyfin | `jarvis text "how many songs do I have"` | a number |
| Status page | open `http://car-jarvis.local/` on a phone | no red services (grey ones are switched off on purpose) |
| Power is good | `vcgencmd get_throttled` | `throttled=0x0` |
| Hotspot fallback | take the Pi out of Wi-Fi range (e.g. in the car), wait 1–2 minutes | Wi-Fi `HOTSPOT_SSID` appears; join it; `ssh <user>@192.168.4.1` works |

## Troubleshooting

### `car-jarvis.local` doesn't resolve / the Pi isn't on the network

Work down the list:

1. **Wait 3–5 minutes** after power-on. The first boot reboots once. With the built image, listen for the "ready" message: if you hear it, the Pi is running and says which network it joined (or that it started its hotspot).
2. **Try the IP address.** Your router's admin page lists connected devices (look for `car-jarvis`). Then `ssh <user>@<that IP>`. If the IP works but the name doesn't, it's name lookup: Windows 10/11 normally resolves `.local` names, but some VPNs, firewalls and "public network" settings block it. Set the PC's Wi-Fi to a Private network, or keep using the IP.
3. **Look for the Pi's hotspot.** If the Pi couldn't join your Wi-Fi (wrong password, 5 GHz-only or WPA3-only network, out of range), it starts the hotspot `HOTSPOT_SSID` about a minute after boot. This works from the first boot with the built image, and after `setup.sh` has run otherwise. Join it and use `ssh <user>@192.168.4.1` and `http://192.168.4.1/`. From there you can fix the Wi-Fi: edit `~/car-jarvis-pi/car-jarvis.conf` and run `sudo bash ~/car-jarvis-pi/setup.sh`.
4. **Built image and no hotspot either?** Check `WIFI_COUNTRY`, `WIFI_SSID` and `WIFI_PASSWORD` in `car-jarvis.conf`, rebuild (later builds are faster), and reflash. Make sure you chose **No** to Imager's OS customisation.
5. **SSH route, before setup has run:** there's no hotspot yet, so the Wi-Fi details in Imager must be right. Re-flash with Imager and check: the SSID is exact (it's case-sensitive), the password, the **Wireless LAN country**, and that the network is 2.4 GHz or 5 GHz WPA2 (not WPA3-only or a captive portal like hotel Wi-Fi). A phone hotspot works well for setup.
6. **Plug in Ethernet.** The Pi 5 has a network port; with a cable to the router it gets an address even if Wi-Fi fails, and `car-jarvis.local` works over the cable too.
7. **SSH route: check Imager wrote your settings.** Put the card in the PC and open its `bootfs` drive: `user-data` and `network-config` should list your hostname and Wi-Fi. (The built image doesn't use these files.)
8. **Power.** A weak supply can stop the Wi-Fi chip or reboot the Pi in a loop. The Pi's green LED should flicker during boot and then mostly stay on. Use the official 27 W supply for setup.

### Read the Pi's status report (no network, screen or speaker needed)

At every start the Pi writes `car-jarvis-status.txt` to the SD card's **bootfs** partition, and updates it after 1½, 4 and 10 minutes: network state, the Wi-Fi networks it can see, which services are running or failed, and the log's warnings, including the end of the previous start.

1. Unplug the Pi, wait a few seconds, and put the SD card in your PC.
2. Open the **bootfs** drive in File Explorer and open `car-jarvis-status.txt`. If no bootfs drive appears, right-click Start, choose **Disk Management**, right-click the 512 MB FAT32 partition on the SD card, choose **Change Drive Letter and Paths…** → **Add**, and pick a letter.
3. If the file isn't there at all, the Pi never got as far as starting Linux: rewrite the card, or try another card.

### Setup failed

Rerun `sudo bash setup.sh`: it resumes. The full log is `/var/log/car-jarvis-setup.log`. If a download's checksum fails, the file was corrupted or changed upstream; rerun first. `$'\r': command not found` means the script got Windows line endings: run `sed -i 's/\r$//' setup.sh` and try again.

### The wake word doesn't react

- `jarvis status`: is the mic level moving when you talk (`peak` around -30 to -10 dB)? If it's -90, the mic isn't found: `arecord -l`, then `sudo systemctl restart jarvis-audio-setup`.
- `journalctl -u jarvis-listen -f` while you say "Hey Jarvis" shows the result. If it barely misses in a noisy car, lower `WAKE_THRESHOLD` (e.g. 0.35) in `/etc/car-jarvis/jarvis.conf` and `jarvis restart`. If it fires by itself, raise it.
- To say only "Jarvis" instead, set `WAKE_WORD=jarvis`.

### No sound

- `curl -s localhost:8093/state` shows where sound goes. `"output": "no USB speaker found"`: check `aplay -l`. With Bluetooth: is the car connected (`bluetoothctl info <address>`)?
- `jarvis volume 80` in case it was muted or turned down.
- `journalctl -u jarvis-output -u jarvis-tts -n 30` for errors.

### Music commands say the library isn't set up

`sudo systemctl start jarvis-jellyfin-setup; journalctl -u jarvis-jellyfin-setup -n 30`. It needs Jellyfin running (`systemctl status jellyfin`).

### Other tools

`jarvis logs` follows all Car Jarvis logs. The status page has *log* and *restart* buttons for each service.

## How it works and why these models

Each part is a systemd service, enabled at boot, running as the `jarvis` system account (no login needed):

| Service | Job |
|---|---|
| `jarvis-network` | Joins saved Wi-Fi; starts the `jarvis-hotspot` access point (192.168.4.1) when none is in range; while nobody uses the hotspot, retries Wi-Fi every `HOTSPOT_RETRY_MINUTES` |
| `jarvis-audio-setup` | Finds the USB mic and writes `/etc/asound.conf` at boot and whenever a sound card is plugged in |
| `jarvis-listen` | Reads the mic all the time and spots the wake word, then streams your command to speech recognition |
| `jarvis-stt` | Speech-to-text: Vosk while you talk, then Whisper on the whole command |
| `jarvis-brain` | The assistant: matches commands, runs them, writes the reply; falls back to the AI for questions. Also memory, car smarts and the YouTube audio relay |
| `jarvis-tts` | Text-to-speech (Piper, five voices), starting after the first sentence |
| `jarvis-player` | Music player (mpv) streaming from Jellyfin or YouTube |
| `jarvis-output` | Mixes all sound and sends it to the USB speaker / adapter or the Bluetooth car stereo, with the master volume |
| `jarvis-bluetooth` | Keeps the car stereo connected |
| `jarvis-web` | Status page and the `/dash` dashboard on port 80 |
| `jarvis-jellyfin-setup` | One-time Jellyfin account, library and API key (skips itself afterwards) |
| `jarvis-ready` | At each boot, once everything is up: writes `/var/log/car-jarvis-boot.log` and says "ready" through the speaker |
| `jarvis-bootdiag` | From early in each boot: writes `car-jarvis-status.txt` to the SD card's boot partition, readable on any PC |
| `jarvis-obd` | Car data from the Bluetooth OBD adapter: live values, trouble codes, warnings, trip and MPG logging, the remote-start notification |
| `jarvis-nav` | Offline maps, place search and routing (Valhalla), USB GPS |
| `jarvis-history` | Samples car data every 10 s while the engine runs, for Trips & health |
| `jarvis-ytdlp-update.timer` | Updates yt-dlp weekly |
| `kuksa-databroker` | Car data as VSS signals (only with `KUKSA=on`) |
| `jarvis-power` | Shuts the Pi down when the car's ACC line goes off (if `ACC_SENSE_GPIO` is set) |
| `lightdm`, `wayvnc` | Desktop with automatic login; VNC server on port 5900 |
| `jellyfin`, `ollama`, `bluealsa`, `avahi-daemon`, `ssh` | Music server, local AI, Bluetooth audio, `.local` names, SSH |

The desktop (Raspberry Pi OS's own, with automatic login and `wayvnc` for VNC) is there to look at and work on the Pi. Car Jarvis doesn't depend on it: the voice services run whether or not anyone is logged in. The desktop's own sound server (PipeWire) is switched off, because the voice services use the sound cards and Bluetooth audio directly; so desktop apps have no sound.

All sound plays into an ALSA loopback mixer and `jarvis-output` copies it to the real output. That's because the Bluetooth audio layer in Debian 13 (bluez-alsa 4.3) can't take two players at once (music plus the voice). It also means unplugging the speaker or losing Bluetooth never crashes the player, and the output can switch while music plays.

Memory on a 4 GB Pi (approximate, with Jellyfin idle):

| Part | Model | RAM | Why this one |
|---|---|---|---|
| Wake word | openWakeWord **"hey jarvis" v0.1** (three small ONNX models, ~3 MB) | ~60 MB | Trained specifically for "hey jarvis", so few false triggers; uses a few percent of one core. It runs directly with onnxruntime because the `openwakeword` package pulls in scipy and scikit-learn (~100 MB) needed only for training. |
| Speech-to-text | **Vosk small en-US 0.15** (40 MB) + **Whisper tiny.en** (faster-whisper, int8, ~80 MB) | ~300 MB + ~150 MB | Vosk streams in real time and notices when you stop; Whisper then transcribes the whole command (about a second) far more accurately. Whichever version is a real command wins. Song names that are still misheard are fuzzy-matched against your library. |
| Assistant | rule-based commands in Python | ~40 MB | Instant, predictable and fully offline for everything a car needs. |
| Open questions, offline | **Qwen2.5 3B** (Smarter, ~2 GB, Q4) or **1.5B** (Faster, ~1 GB) via Ollama | ~1.2–2.2 GB while loaded, freed after 30 min idle | Fits beside Jellyfin on 4 GB and answers in a few seconds; answers are spoken sentence by sentence as they're generated. Settings → Answers picks one (only installed models can be used). Ollama is capped at 2.2 GB. |
| Open questions, online | Claude Haiku (`CLOUD_LLM_MODEL`, or any OpenAI-compatible API) | none | Better answers when there's signal, once you add an API key in Settings → Answers. |
| Text-to-speech | Piper **en_GB "Alan" medium** (63 MB) by default, plus Northern English, Ryan, Lessac and Cori | ~150 MB | Alan is a natural British male voice (fitting for "Jarvis"); all are much faster than real time on a Pi 5. |
| Music | Jellyfin + mpv | ~300 MB + 50 MB | |

The desktop adds roughly 400–600 MB. Peak use is roughly 3–3.5 GB with the 3B model loaded, leaving room for Jellyfin and the system (plus Raspberry Pi OS's compressed swap).

### Files

| Path in this folder | Installed to |
|---|---|
| `build.ps1`, `builder/build-image.sh` | the image builder (runs on the PC, in Docker) |
| `setup.sh` | the installer: run on the Pi, or by the image builder inside the image; the image keeps a copy in `~/car-jarvis-pi` |
| `car-jarvis.conf.example` → `car-jarvis.conf` | `/etc/car-jarvis/jarvis.conf` (without the setup-only passwords) |
| `requirements.txt` | Python packages, pinned with hashes, in `/opt/car-jarvis/venv` |
| `overlay/opt/car-jarvis/carjarvis/` | the assistant's Python code |
| `overlay/opt/car-jarvis/web/index.html`, `dash.html` | the status page and the dashboard (`vendor/` holds its font and artwork) |
| `overlay/etc/systemd/system/` | service definitions |
| `overlay/usr/local/sbin/` | network, Bluetooth, audio, Jellyfin, yt-dlp and release (`jarvis-release`) helper scripts |
| `overlay/usr/local/bin/jarvis`, `jarvis-youtube-signin` | the `jarvis` command; the YouTube sign-in browser |
| `update-pi.ps1` | updates the Pi's code from the PC (with snapshot and rollback) |
| `nav/`, `install-nav-data.ps1` | builds and installs the offline map data |
| `agl/`, `build-agl.ps1` | the Automotive Grade Linux card |
| `test/` | laptop tests (below) |

Models live in `/opt/car-jarvis/models`, state (volume, paired car, Jellyfin API key, dashboard settings, memory, trips, history, YouTube sign-in) in `/var/lib/car-jarvis`.

## What has and hasn't been tested

Tested on a Windows laptop in Docker, without a Pi:

- **A full image build** with a dummy settings file (Lite edition): `.\build.ps1` finished in 20 minutes (with downloads already cached) and produced a 5.6 GB image. `setup.sh` ran every step inside the image under ARM emulation. The builder's own check then found all services enabled, the Python voice libraries loading, the wake-word model running, and Ollama listing the `qwen2.5:1.5b` model.
- **A separate read-only inspection of that image file** (55 checks, all passed): the file system is clean; the first-boot state is untouched (the file system grows to fill the card, and each Pi makes its own SSH keys); the login user, SSH key, hostname, time zone, locale, Wi-Fi country, saved Wi-Fi (with special characters in the password) and hotspot are set; the setup wizard and cloud-init are off; every service is enabled at boot; the live config holds no passwords; models, Jellyfin and Ollama (CPU libraries only) are in place; no build leftovers.
- **The desktop edition built with your real settings**: 16 minutes, 9.2 GB. A read-only inspection of that image passed every check: it boots to the desktop with automatic login as your user, has a 1920×1080 virtual screen, the VNC server is enabled, the Wi-Fi radio is switched on, your Wi-Fi networks and the hotspot are saved, the status report and persistent logs are on, the desktop's sound server is off, and everything from the Lite checks above still holds. Raspberry Pi's setup-wizard account is removed by its own service at first boot.
- **Car side** (`test/test_car.py`, also run by `run-tests.sh`, 31 checks, all pass): the ELM327 parsing (single- and multi-frame trouble codes, non-CAN cars, supported-PID maps), MPG maths, and the whole path from a simulated car through `jarvis-obd` to the assistant's spoken answers, clearing codes with confirmation, trip logging and the dashboard API. The Bluetooth connection to a real adapter, real Mazda data, the car's hands-free mic, ACC shutdown and the ESP32 bridge haven't been tested with hardware.
- `bash test/run-tests.sh` runs the real voice pipeline with the real models in a Python 3.13 container: Piper speaks "Hey Jarvis… what time is it?", that audio is fed in as a fake microphone, and it goes through wake word → speech-to-text → assistant → spoken reply. It also checks that the wake word ignores other sentences, the command routing for 20 phrases, volume control, and the status page's API (status, command, mic test). All 32 checks pass.
- **Commands, memory, YouTube and the dashboard** (`test/test_commands.py`, `test_memory.py`, `test_youtube.py`, `test_experience.py`, `test_web_experience.py`, `test_audio_output.py`, `test_music_library.py`, `test_headlights.py`, `test_http_security.py`; `run-tests.sh` runs them too): every phrase on the dashboard's "What can I say?" list reaches a command, plus themes, services, Bluetooth, the two speech recognizers, car smarts, memory, YouTube parsing, layouts, history, audio output choice, the Jellyfin library, headlight gating, the dashboard's request checks and the updater's rollback.
- Every pinned download URL was fetched and its checksum matched. All shell scripts pass shellcheck.

Only testable on the Pi with real hardware:

- Booting the image: first-boot resize, joining your Wi-Fi, Jellyfin's automatic setup, the spoken "ready" message, and the desktop and VNC. (A first Lite card booted but didn't join the Wi-Fi; the cause wasn't confirmed. This build switches the Wi-Fi radio on explicitly and adds the status report to find out if it happens again.)
- Your USB mic and speaker, the ALSA loopback mixing, and Bluetooth pairing with your car stereo.
- Wake-word reliability with a real voice, road noise and music playing (the threshold may need tuning).
- The fallback hotspot and the Wi-Fi retry.
- Speed and memory on the Pi 5 (the numbers above are estimates), and the local AI's answer time.
- Playing music through Jellyfin.
- Since 1.4: Whisper, follow-ups and the new voices with a real voice in the car; mileage, parking spots, nearby search and Drive/Park switching with the real OBD adapter and GPS.
- The SSH route (`setup.sh` on a live Pi): its install steps are the ones that ran in the image build, but the live-only parts (starting services, the audio self-test) haven't run on a Pi.

## Dashboard security

The dashboard validates Host against the Pi hostname, localhost and current interface IPs; optional WEB_ALLOWED_HOSTS entries may name an explicit additional host (comma separated, no wildcard). Browser API requests from another origin are rejected. Requests are bounded to 64 KiB JSON objects and concurrent connections/read time are limited. Keys are sent to Jellyfin using authorization headers, not player URLs.

Password-free access is intentionally retained for this installation. Anyone with network access to the Pi can still use its dashboard APIs; CSRF/Host checks do not authenticate other LAN clients. Do not expose port 80 or management ports to the public internet. WEB_PASSWORD enables the existing optional dashboard login; HTTP Basic credentials require a trusted network or a separately configured HTTPS endpoint. No TLS, firewall or remote-access policy is silently claimed by these app controls.

See [SECURITY.md](SECURITY.md) for the trust boundary, operational limits and private vulnerability reporting.

### Connection recovery

The dashboard checks the Pi locally, independently of internet access. If contact is lost it shows a reconnect banner, retries read-only health checks with backoff and refreshes after recovery. Requests have timeouts; identical in-flight requests are shared. Music, voice and other actions are not automatically replayed after a lost response, so check the current state before retrying an unconfirmed action. Preferences show Saved only after the Pi confirms them.
