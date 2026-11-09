# Changelog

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
