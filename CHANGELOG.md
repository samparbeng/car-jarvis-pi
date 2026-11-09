# Changelog

## 1.11.1 — 2026-11-08

### Graphics
- Redesigned vehicle status as a Mazda showcase with white CX-5 artwork, chrome branding, frosted instrument tiles, individual line icons and state indicators.
- Driving guidance gains a directional navigation emblem and clearer visual hierarchy. Glass-family gauges gain layered instrument faces and sharper tick contrast.
- Graphics follow the selected palette, including Daylight; telemetry freshness and hardware behavior are unchanged.

## 1.11.0 — 2026-11-08

### Cockpit
- Vehicle status panel shows fresh OBD connection, engine RPM, coolant, electrical voltage, microphone input and selected audio output. Stale/missing readings expire rather than remain green; this is not a vehicle safety certification.
- Focused driving layout shows next-turn distance, instruction, remaining trip and connection status. Home animations and music browsing are suppressed in Drive; existing motion detection and stationary hysteresis remain authoritative.
- The status panel closes when driving mode activates. No hardware tests or vehicle commands run automatically.

## 1.10.0 — 2026-11-08

### Graphics
- Graphite, Midnight, Canyon and Daylight now share CX-5 Glass cards, white Mazda artwork, vehicle viewpoints, startup graphics, speed/RPM dials and mini gauges.
- Each palette keeps its own coordinated surfaces, highlights, gauge colors and navigation accents; Daylight uses pearl glass with dark, readable instrumentation.
- Theme previews show the Mazda artwork for every Glass palette. Verified OBD headlight gating is unchanged.

## 1.9.0 — 2026-11-08

### Reliability
- Fast LAN-only health checks, a reconnect banner, bounded exponential backoff and immediate refresh after connection recovery or browser resume.
- Local API requests have timeouts and share identical in-flight work, preventing slow polls and repeated pending actions from piling up. Actions are never automatically retried after reconnecting.
- Failed or unconfirmed actions show a visible notification. Preference changes are applied only after Pi acknowledgement; stale preference loads cannot overwrite an in-progress save.
- Hidden dashboard tabs pause their main polls. Connection loss clears headlight confirmation immediately.

## 1.8.1 — 2026-11-08

### Fixed
- Pi updates restart every Jarvis service when any Python module changes. The old hand-kept map missed modules loaded by other services (music library, Bluetooth audio, headlights, player, speech), so an update could report success while old code kept running.
- The update health check waits about 12 seconds and checks again, and fails a service that restarted itself, so a crash loop triggers the automatic rollback.
- Running `-Rollback` twice no longer puts the broken code back: rollback restores the newest pre-update snapshot and keeps its own copy separately.
- `update-pi.ps1` installs the current commit exactly as committed, with Unix line endings; uncommitted files are listed and left out (`-WorkingCopy` includes them). Settings' version card now matches what was installed.
- In Automatic audio output, a preferred USB speaker that's been swapped falls back to any USB speaker again. An explicit "USB, this speaker" choice still stays silent rather than play elsewhere.
- "Switch to the cockpit theme" and other two-word theme names work by voice, and the reply uses the theme's real name.
- The audio output API reports a clear error instead of failing when the output service returns a non-JSON error.

### Changed
- The history service checks service records once a minute instead of every 5 seconds, and sets up its tables once per process (fewer SD card writes).
- The updater has one source file (`carjarvis/release.py`); setup and each install copy it to `/usr/local/lib`.
- Removed seven unused dashboard files (five lighting SVGs of 1.6 MB each and the old Jellyfin library scripts).
- `run-tests.sh` also runs the unit tests, including audio output, music library, headlights and HTTP checks.


## 1.8.0 — 2026-11-08

### Security
- Added a commit-pinned, read-only GitHub security-check workflow and weekly dependency-update configuration.
- Dashboard requests validate the Pi's hostname/local interface addresses and reject cross-site browser API requests and cross-origin actions, reducing CSRF and DNS-rebinding exposure.
- Strict dashboard HTTP parsing enforces JSON objects, a 64 KiB body limit, bounded concurrent connections, read timeouts and generic unhandled-error responses.
- Browser responses include anti-framing, nosniff, referrer and restricted embedding/form policies. Existing map, artwork and audio functionality is retained.
- Atomic JSON saves now use unique owner-only temporary files, preventing concurrent-save collisions and broad local readability.
- Jellyfin stream URLs no longer include the API key; the player already uses authorization headers. Queue files are created owner-only.
- Added a Security & access status card. Password-free trusted-network access remains enabled as requested; this is not authentication or HTTPS and does not secure public-internet exposure.

## 1.7.1 — 2026-11-08

### Fixed
- The Music screen labels a disconnected output as waiting instead of claiming audio is playing on it. Connected Bluetooth output also shows its saved device name.

## 1.7.0 — 2026-11-08

### Added
- Jellyfin playback progress and a seek slider on the Music screen, disabled when no seekable track is active.
- Up next queue browsing, metadata and jumping by stable player entry ID. Stale entries are rejected instead of playing a different queue position.
- Batched queue metadata lookup and same-origin artwork; private stream URLs and API keys remain on the Pi.

## 1.6.1 — 2026-11-08

### Fixed
- Headlight artwork starts off and illuminates only for a fresh, strict boolean headlight-on reading marked as verified OBD data. Stale, missing, malformed or disconnected data turns the beam artwork off.
- Removed manual lighting/replay controls. Repeated telemetry, theme changes and view changes do not replay the turn-on animation; reduced-motion mode uses steady artwork.
- Added an independent five-second freshness watchdog and an explicit unknown headlight field in the OBD state.
- The current reader has no verified Mazda headlight PID/CAN decoder. It therefore reports unavailable and keeps the animation off; no manufacturer-specific command or inferred headlight state was added.

## 1.6.0 — 2026-11-08

### Added
- Selectable Obsidian Glass and Midnight Cockpit themes, rear-view white CX-5 artwork, live instrument details, home Speed/RPM controls and microphone-responsive listening visuals.
- Persistent audio output selection: automatic, USB device, Bluetooth car audio or system configuration.
- Tablet Bluetooth audio discovery and pairing, including numeric-code confirmation and PIN/passkey entry.
- Live Bluetooth device names, Connected badges and a separate Active audio output indicator.
- Jellyfin browsing from the home music card: artists, albums, songs and playlists, search, pagination, artist/album playback, cover art and current artist details.
- Regression tests for audio selection, pairing, connection identity and library browsing.

### Fixed
- Failed Bluetooth pairing no longer replaces the remembered car audio device.
- Device badges use current BlueZ state rather than scan-time connection flags.
- Jellyfin playback errors are reported in the browser; library API responses omit credentials and stream URLs.

### Scope and validation
- The rejected procedural 360-degree car viewport is excluded.
- Independent pending AGL/image/SD-backup edits are excluded.
- Local Python and browser tests pass. Live Pi checks cover theme persistence, output preferences, Bluetooth discovery/identity, Jellyfin artists/albums/tracks, search and cover art.
- Mazda Bluetooth pairing/playback and in-car hardware behavior still require testing in the car. No exact CX-5 3D asset is included.

## 1.5.0

Existing release commit: `700d861` — CX-5 Glass theme, Drive/Park layouts, trip history and safer updates. Earlier release history remains in Git tags and commits.
