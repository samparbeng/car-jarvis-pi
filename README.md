# Car Jarvis

An offline-first voice assistant for the car, on a Raspberry Pi 5 (4 GB) with no screen, keyboard or HDMI, ever.
Say **"Hey Jarvis"**, then a command: play music from your own Jellyfin library, change the volume, ask the time, set a timer, check the Pi's health, or ask a question.
Everything basic works with no signal. Weather and the cloud AI are used only when there's internet.

How it's installed: you flash plain Raspberry Pi OS Lite with Raspberry Pi Imager (that sets up Wi-Fi, your login and SSH), copy this folder to the Pi, and run `setup.sh` once over SSH. It installs and configures everything, and every service then starts at boot with nobody logged in.

- [What you need](#what-you-need)
- [1. Fill in the settings](#1-fill-in-the-settings)
- [2. Flash the SD card with Raspberry Pi Imager](#2-flash-the-sd-card-with-raspberry-pi-imager)
- [3. First boot and SSH](#3-first-boot-and-ssh)
- [4. Copy this folder to the Pi and run setup](#4-copy-this-folder-to-the-pi-and-run-setup)
- [5. Test the mic and speaker](#5-test-the-mic-and-speaker)
- [Voice commands](#voice-commands)
- [Addresses](#addresses)
- [Adding music](#adding-music)
- [Bluetooth to the car stereo](#bluetooth-to-the-car-stereo)
- [Changing settings later](#changing-settings-later)
- [Headless checklist](#headless-checklist)
- [Troubleshooting](#troubleshooting)
- [How it works and why these models](#how-it-works-and-why-these-models)
- [What has and hasn't been tested](#what-has-and-hasnt-been-tested)

## What you need

- Raspberry Pi 5 (4 GB) and a microSD card of **32 GB or more** (A2 class recommended).
- A **USB microphone** (a USB conference mic or USB webcam mic works well in a car).
- Sound out, one of:
  - a **USB speaker**,
  - a **USB-to-3.5 mm adapter** (a USB sound card) into the car's AUX input. The Pi 5 has **no 3.5 mm headphone jack**, so "AUX" always needs one of these,
  - the car stereo over **Bluetooth**.
- Power: the Pi 5 wants **5 V / 5 A over USB-C** (the official 27 W supply, or a car adapter rated for the Pi 5). Weak car chargers cause under-voltage, which the status page and "Hey Jarvis, system status" report.
- Windows PC with [Raspberry Pi Imager](https://www.raspberrypi.com/software/). Windows 10/11 already includes `ssh` and `scp`.
- Internet on the Pi **during setup** (it downloads about 3 GB, most of it the optional local AI). After that, nothing needs internet.

## 1. Fill in the settings

In this folder, copy `car-jarvis.conf.example` to `car-jarvis.conf` and fill it in. At least:

- `HOTSPOT_PASSWORD`: 8+ characters, for the Pi's own Wi-Fi when it can't find yours.
- `JELLYFIN_PASSWORD`: for the Jellyfin music server account.

Everything else has working defaults; the file explains each setting. `car-jarvis.conf` holds passwords and is git-ignored.

## 2. Flash the SD card with Raspberry Pi Imager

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

## 3. First boot and SSH

1. Put the card in the Pi and power it. Nothing else needs plugging in yet (you can plug in the USB mic and speaker now or later).
2. Wait about **2 minutes**: the first boot expands the file system and reboots once.
3. On the PC, in PowerShell:

   ```bash
   ssh jarvis-admin@car-jarvis.local
   ```

   Use your own username. Type `yes` to trust the Pi the first time, then your password. If `car-jarvis.local` isn't found, see [Troubleshooting](#troubleshooting).

## 4. Copy this folder to the Pi and run setup

From PowerShell **on the PC**, in the folder that contains `car-jarvis-pi` (`C:\LocGit\android app`):

```bash
scp -r car-jarvis-pi jarvis-admin@car-jarvis.local:
```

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
| models | wake word, speech recognition and voice models, ~110 MB | under 1 min |
| ollama | Ollama runtime (downloads 1.5 GB, keeps ~60 MB) | 3–10 min |
| app, system, network, services | Car Jarvis files, hostname, hotspot, systemd | under 1 min |
| llm-model | the local AI model, ~1 GB | 2–10 min |
| jellyfin-setup | Jellyfin account, Music library, API key | about 1 min |
| selftest | service check, speaker and mic test | about 30 s |

Total: usually 15–35 minutes. Set `LLM=off` in the config to skip the two AI downloads (about 2.5 GB). Other options: `sudo bash setup.sh --redo models` repeats a step, `--no-test` skips the audio test, `--list` lists the steps.

At the end, setup:

- finds the USB mic and speaker and writes their names into `/etc/car-jarvis/jarvis.conf`,
- plays a chime and says "Hello, I am Car Jarvis…" through the speaker,
- records 4 seconds from the mic (speak when it asks) and prints the level and what it understood,
- prints the addresses below.

Finally, check that everything comes back on its own:

```bash
sudo reboot
```

### Skipping big downloads (optional)

If the Pi's internet is slow, you can download files on the PC, put them in a `downloads` folder inside `car-jarvis-pi` before the `scp`, and setup uses them instead (it still checks their checksums). File names must match: `ollama-linux-arm64.tar.zst` (Ollama v0.40.13), `vosk-model-small-en-us-0.15.zip`, `en_GB-alan-medium.onnx`, `en_GB-alan-medium.onnx.json`, and the three openWakeWord `.onnx` files. The URLs are at the top of `setup.sh`. This is rarely faster, since the files still travel over Wi-Fi.

## 5. Test the mic and speaker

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

Internal only (127.0.0.1): assistant 8091, speech 8092, audio output 8093, Ollama 11434.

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

## Changing settings later

- The live settings are in `/etc/car-jarvis/jarvis.conf` on the Pi. Edit with `sudo nano /etc/car-jarvis/jarvis.conf`, then `jarvis restart`.
- For the hotspot, extra Wi-Fi, hostname, time zone or a different local AI model, edit `car-jarvis.conf` in the `car-jarvis-pi` folder and rerun `sudo bash setup.sh`.
- Changed mic or speaker: set `MIC_DEVICE` / `USB_SPEAKER` back to `auto` in `/etc/car-jarvis/jarvis.conf` (or to part of the name shown by `arecord -l` / `aplay -l`) and run `jarvis restart`.
- Another Wi-Fi network: `sudo nmcli device wifi connect "Name" password "secret"` (saved for good).

## Headless checklist

Check each over SSH after setup and after a reboot (`sudo reboot`, wait a minute, reconnect):

| Check | Command | Expected |
|---|---|---|
| Boots to console, no desktop or wizard | `systemctl get-default` | `multi-user.target` |
| Reachable by name | from the PC: `ping car-jarvis.local` | replies |
| SSH starts at boot | `systemctl is-enabled ssh` | `enabled` |
| Time zone and locale | `timedatectl; locale` | your time zone and locale |
| On Wi-Fi | `nmcli -t -f NAME,DEVICE connection show --active` | your Wi-Fi on `wlan0` |
| Hotspot is ready | `nmcli connection show jarvis-hotspot \| grep ssid` | your `HOTSPOT_SSID` |
| All services up | `jarvis status` | every line `active` (ollama only if the AI is on) |
| Services start with nobody logged in | `systemctl list-unit-files 'jarvis-*' jellyfin.service ollama.service` | `enabled` |
| Mic detected | `arecord -l; grep MIC_DEVICE /etc/car-jarvis/jarvis.conf` | your USB mic |
| Speaker detected | `aplay -l; curl -s localhost:8093/state` | `"output": "USB: …"` or `"Bluetooth"` |
| Speaker works | `jarvis speaker-test` | you hear a chime and a sentence |
| Mic works | `jarvis mic-test` | `"verdict": "good"` and your words |
| Wake word | say "Hey Jarvis", then `journalctl -u jarvis-listen -n 5` | `wake word (score 0.9…)` |
| Whole chain | say "Hey Jarvis, what time is it?" | it answers |
| Jellyfin | `curl -s localhost:8096/System/Info/Public` | JSON with `"StartupWizardCompleted":true` |
| Assistant ↔ Jellyfin | `jarvis text "how many songs do I have"` | a number |
| Status page | open `http://car-jarvis.local/` on a phone | all green |
| Power is good | `vcgencmd get_throttled` | `throttled=0x0` |
| Hotspot fallback | take the Pi out of Wi-Fi range (e.g. in the car), wait 1–2 minutes | Wi-Fi `HOTSPOT_SSID` appears; join it; `ssh <user>@192.168.4.1` works |

## Troubleshooting

### `car-jarvis.local` doesn't resolve / the Pi isn't on the network

Work down the list:

1. **Wait 3 minutes** after power-on. The first boot reboots once.
2. **Try the IP address.** Your router's admin page lists connected devices (look for `car-jarvis`). Then `ssh <user>@<that IP>`. If the IP works but the name doesn't, it's name lookup: Windows 10/11 normally resolves `.local` names, but some VPNs, firewalls and "public network" settings block it. Set the PC's Wi-Fi to a Private network, or keep using the IP.
3. **Look for the Pi's hotspot.** If the Pi couldn't join your Wi-Fi (wrong password, 5 GHz-only or WPA3-only network, out of range), it starts the hotspot `HOTSPOT_SSID` about a minute after boot. This only works after `setup.sh` has run. Join it and use `ssh <user>@192.168.4.1` and `http://192.168.4.1/`.
4. **Before setup has run** there's no hotspot yet, so the Wi-Fi details in Imager must be right. Re-flash with Imager and check: the SSID is exact (it's case-sensitive), the password, the **Wireless LAN country**, and that the network is 2.4 GHz or 5 GHz WPA2 (not WPA3-only or a captive portal like hotel Wi-Fi). A phone hotspot works well for setup.
5. **Plug in Ethernet.** The Pi 5 has a network port; with a cable to the router it gets an address even if Wi-Fi fails, and `car-jarvis.local` works over the cable too.
6. **Read the SD card on the PC.** If the card's `bootfs` partition opens in Explorer, the Pi wrote nothing there, but you can confirm Imager's settings were written (the `user-data` / `network-config` files list your hostname and Wi-Fi).
7. **Power.** A weak supply can stop the Wi-Fi chip or reboot the Pi in a loop. The Pi's green LED should flicker during boot and then mostly stay on. Use the official 27 W supply for setup.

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
| `jarvis-stt` | Speech-to-text (Vosk) |
| `jarvis-brain` | The assistant: matches commands, runs them, writes the reply; falls back to the AI for questions |
| `jarvis-tts` | Text-to-speech (Piper) |
| `jarvis-player` | Music player (mpv) streaming from Jellyfin |
| `jarvis-output` | Mixes all sound and sends it to the USB speaker / adapter or the Bluetooth car stereo, with the master volume |
| `jarvis-bluetooth` | Keeps the car stereo connected |
| `jarvis-web` | Status and test page on port 80 |
| `jarvis-jellyfin-setup` | One-time Jellyfin account, library and API key (skips itself afterwards) |
| `jellyfin`, `ollama`, `bluealsa`, `avahi-daemon`, `ssh` | Music server, local AI, Bluetooth audio, `.local` names, SSH |

All sound plays into an ALSA loopback mixer and `jarvis-output` copies it to the real output. That's because the Bluetooth audio layer in Debian 13 (bluez-alsa 4.3) can't take two players at once (music plus the voice). It also means unplugging the speaker or losing Bluetooth never crashes the player, and the output can switch while music plays.

Memory on a 4 GB Pi (approximate, with Jellyfin idle):

| Part | Model | RAM | Why this one |
|---|---|---|---|
| Wake word | openWakeWord **"hey jarvis" v0.1** (three small ONNX models, ~3 MB) | ~60 MB | Trained specifically for "hey jarvis", so few false triggers; uses a few percent of one core. It runs directly with onnxruntime because the `openwakeword` package pulls in scipy and scikit-learn (~100 MB) needed only for training. |
| Speech-to-text | **Vosk small en-US 0.15** (40 MB) | ~300 MB | Streams in real time with its own end-of-sentence detection, so replies start as soon as you stop talking. Whisper (even `base.en`) would be more accurate on free speech but needs ~1–3 s extra per command and more RAM. Song names that Vosk mishears are fuzzy-matched against your library. |
| Assistant | rule-based commands in Python | ~40 MB | Instant, predictable and fully offline for everything a car needs. |
| Open questions, offline | **Qwen2.5 1.5B** via Ollama (~1 GB, Q4) | ~1.2 GB while loaded, freed after 30 min idle | Small enough to sit beside Jellyfin on 4 GB and answer in a few seconds (~6–8 words/s on a Pi 5); answers are spoken sentence by sentence as they're generated. `qwen2.5:0.5b` is faster but simpler. Ollama is capped at 2.2 GB. |
| Open questions, online | Claude Haiku (or any OpenAI-compatible API) | none | Better answers when there's signal, if you add an API key. |
| Text-to-speech | Piper **en_GB "Alan" medium** (63 MB) | ~150 MB | Natural British male voice (fitting for "Jarvis"); much faster than real time on a Pi 5. |
| Music | Jellyfin + mpv | ~300 MB + 50 MB | |

Peak use is roughly 2.5 GB with the local AI loaded, leaving room for Jellyfin and the system (plus Raspberry Pi OS's compressed swap).

### Files

| Path in this folder | Installed to |
|---|---|
| `setup.sh` | run from here |
| `car-jarvis.conf.example` → `car-jarvis.conf` | `/etc/car-jarvis/jarvis.conf` (without the setup-only passwords) |
| `requirements.txt` | Python packages, pinned with hashes, in `/opt/car-jarvis/venv` |
| `overlay/opt/car-jarvis/carjarvis/` | the assistant's Python code |
| `overlay/opt/car-jarvis/web/index.html` | the status page |
| `overlay/etc/systemd/system/` | service definitions |
| `overlay/usr/local/sbin/` | network, Bluetooth, audio and Jellyfin helper scripts |
| `overlay/usr/local/bin/jarvis` | the `jarvis` command |
| `test/` | laptop tests (below) |

Models live in `/opt/car-jarvis/models`, state (volume, paired car, Jellyfin API key) in `/var/lib/car-jarvis`.

## What has and hasn't been tested

Tested on a Windows laptop in Docker, without a Pi:

- `bash test/run-tests.sh` runs the real voice pipeline with the real models in a Python 3.13 container: Piper speaks "Hey Jarvis… what time is it?", that audio is fed in as a fake microphone, and it goes through wake word → speech-to-text → assistant → spoken reply. It also checks that the wake word ignores other sentences, the command routing for 20 phrases, volume control, and the status page's API (status, command, mic test). All 32 checks pass.
- The hash-pinned Python packages install and import on arm64 Debian 13 (emulated).
- Every pinned download URL was fetched and its checksum matched.
- All shell scripts pass shellcheck.

Only testable on the Pi with real hardware:

- The whole of `setup.sh` as a run (apt, Jellyfin's repository, Ollama, systemd, NetworkManager): it's written to be rerun safely, but it hasn't been run on a Pi yet.
- Your USB mic and speaker, the ALSA loopback mixing, and Bluetooth pairing with your car stereo.
- Wake-word reliability with a real voice, road noise and music playing (the threshold may need tuning).
- The fallback hotspot and the Wi-Fi retry.
- Speed and memory on the Pi 5 (the numbers above are estimates), and the local AI's answer time.
- Jellyfin's setup wizard automation and playing music through it.
