SUMMARY = "System packages Car Jarvis needs on AGL"
LICENSE = "MIT"

# Not allarch: libatomic gets renamed per architecture (libatomic1).
PACKAGE_ARCH = "${TUNE_PKGARCH}"
inherit packagegroup

RDEPENDS:${PN} = " \
    python3-modules python3-venv python3-ensurepip python3-sqlite3 \
    kuksa-client \
    libatomic \
    mpv \
    alsa-utils alsa-utils-aplay alsa-utils-amixer \
    pipewire-alsa wireplumber \
    avahi-daemon avahi-utils libnss-mdns \
    bluez5 \
    sqlite3 jq curl ca-certificates zstd tar xz rsync sudo \
    iw wireless-regdb-static \
    raspi-utils \
    icu \
"
