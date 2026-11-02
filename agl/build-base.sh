#!/bin/bash
# Builds the AGL base image for Car Jarvis with Yocto: AGL unagi's Flutter IVI
# demo for the Raspberry Pi 5 plus meta-car-jarvis. Runs as the "builder" user
# inside the container started by build-agl.ps1, with the Yocto workspace in
# the Docker volume car-jarvis-agl (/agl). Reuses AGL's public prebuilt-object
# cache (sstate mirror), so only what differs from AGL's own release is compiled.
set -Eeuo pipefail
trap 'printf "\n\033[1;31mERROR: AGL build stopped at line %s: %s\033[0m\n" "$LINENO" "$BASH_COMMAND" >&2' ERR

AGL_VERSION=21.0.4   # AGL unagi, the long-term release
AGL_SHA256=eb5cb68592fa2d90bd6e72b691ebe396ba7dcad7107ef8818931aec7eaa03778
AGL_URL=https://download.automotivelinux.org/AGL/release/unagi/agl-unagi-$AGL_VERSION.tar.bz2
SRC=/agl/agl-unagi-$AGL_VERSION
BUILD=/agl/build
OUT=/agl/out
IMAGE=car-jarvis-agl-base
log() { printf '\n\033[1;36m==> %s\033[0m\n' "$*"; }

log "AGL unagi $AGL_VERSION source"
if [ ! -f "$SRC/.complete" ]; then
    cd /agl
    curl -fL --retry 5 --progress-bar -o agl.tar.bz2.part "$AGL_URL"
    echo "$AGL_SHA256  agl.tar.bz2.part" | sha256sum -c --quiet
    rm -rf "$SRC" && tar xjf agl.tar.bz2.part && rm agl.tar.bz2.part
    touch "$SRC/.complete"
fi
rsync -a --delete /src/agl/meta-car-jarvis/ "$SRC/meta-car-jarvis/"

log "Configuring (the same features as AGL's own Pi 5 release build, so its prebuilt cache matches)"
cd "$SRC"
# aglsetup.sh is sourced: it writes conf/ and leaves us in the build folder.
trap - ERR; set +eu
# shellcheck disable=SC1091
source meta-agl/scripts/aglsetup.sh -f -m raspberrypi5 -b "$BUILD" agl-demo agl-devel agl-netboot agl-ptest agl-ci >/dev/null
rc=$?
set -eu
trap 'printf "
[1;31mERROR: AGL build stopped at line %s: %s[0m
" "$LINENO" "$BASH_COMMAND" >&2' ERR
[ $rc = 0 ] && [ "$PWD" = "$BUILD" ] || { echo "aglsetup.sh failed ($rc)"; exit 1; }
grep -q meta-car-jarvis conf/bblayers.conf || echo "BBLAYERS += \"$SRC/meta-car-jarvis\"" >> conf/bblayers.conf
cat >> conf/local.conf <<CONF

# ---- Car Jarvis build host settings (after AGL's CI settings, so these win) ----
DL_DIR = "/agl/downloads"
SSTATE_DIR = "/agl/sstate-cache"
# AGL's public cache of prebuilt objects for this release.
SSTATE_MIRRORS = "file://.* https://download.automotivelinux.org/sstate-mirror/unagi/\${DEFAULTTUNE}/PATH;downloadfilename=PATH"
# AGL's public read-only hash equivalence server, so the prebuilt objects match
# (AGL's CI uses internal servers for this and for package revisions).
BB_HASHSERVE = "auto"
BB_HASHSERVE_UPSTREAM = "prserv.automotivelinux.org:8888"
PRSERV_HOST = ""
INHERIT:remove = "buildhistory archiver"
INHERIT += "rm_work"
BB_NUMBER_THREADS = "$(nproc)"
PARALLEL_MAKE = "-j $(nproc)"
# mpv plays music through ffmpeg's decoders.
LICENSE_FLAGS_ACCEPTED += "commercial_ffmpeg"
CONF

log "Building $IMAGE (first build: 1-4 hours; later builds are quick)"
bitbake "$IMAGE"

log "Copying the image"
mkdir -p "$OUT"
DEPLOY=$BUILD/tmp/deploy/images/raspberrypi5
cp -L "$DEPLOY/$IMAGE-raspberrypi5.wic.xz" "$OUT/$IMAGE.wic.xz"
cp -L "$DEPLOY/$IMAGE-raspberrypi5.manifest" "$OUT/$IMAGE.manifest"
(cd "$OUT" && sha256sum "$IMAGE.wic.xz" > "$IMAGE.wic.xz.sha256")
log "Done: $IMAGE.wic.xz ($(( $(stat -c %s "$OUT/$IMAGE.wic.xz") / 1048576 )) MB)"
