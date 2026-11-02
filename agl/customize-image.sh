#!/bin/bash
# Builds output/car-jarvis-agl.img: the AGL base image (agl/build-base.sh) with
# Car Jarvis installed by agl/setup-agl.sh, ready to flash to a second SD card.
# Runs inside a privileged debian:trixie container started by build-agl.ps1:
#   /build                     this folder (downloads cached in work/)
#   /config/car-jarvis.conf    your settings
#   /agl                       the Yocto workspace volume (base image in /agl/out)
set -Eeuo pipefail
trap 'printf "\n\033[1;31mERROR: build stopped at line %s: %s\033[0m\n" "$LINENO" "$BASH_COMMAND" >&2' ERR

BUILD=/build
CONF=/config/car-jarvis.conf
BASE=${AGL_BASE:-/agl/out/car-jarvis-agl-base.wic.xz}
WORK=$BUILD/work
DL=$WORK/downloads
MODELS_CACHE=$WORK/ollama-models
OUT_DIR=$BUILD/output
TMP_IMG=/var/tmp/car-jarvis-agl.img
ROOT=/mnt/agl
EXTRA_MB=6000
SLACK_MB=600

log() { printf '\n\033[1;36m==> %s\033[0m\n' "$*"; }
info() { printf '    %s\n' "$*"; }
die() { printf '\n\033[1;31mERROR: %s\033[0m\n' "$*" >&2; exit 1; }
START=$(date +%s)

# ---------------------------------------------------------------- config
[ -f "$CONF" ] || die "No config file."
while IFS= read -r line || [ -n "$line" ]; do
    line=${line%$'\r'}
    [[ "$line" =~ ^[[:space:]]*([A-Z0-9_]+)[[:space:]]*=(.*)$ ]] || continue
    key=${BASH_REMATCH[1]} val=${BASH_REMATCH[2]}
    val="${val#"${val%%[![:space:]]*}"}"; val="${val%"${val##*[![:space:]]}"}"
    if [[ "$val" =~ ^\"(.*)\"$ || "$val" =~ ^\'(.*)\'$ ]]; then val=${BASH_REMATCH[1]}; fi
    printf -v "CFG_$key" '%s' "$val"
done < "$CONF"
cfg() { local v="CFG_$1"; printf '%s' "${!v:-${2:-}}"; }
PI_USER=$(cfg PI_USER)
LLM_MODE=$(cfg LLM auto)
LLM_MODEL=$(cfg LOCAL_LLM_MODEL qwen2.5:1.5b)
COUNTRY=$(cfg WIFI_COUNTRY)
[[ "$PI_USER" =~ ^[a-z][a-z0-9_-]*$ ]] || die "PI_USER must be set"
PI_PASSWORD=$(cfg PI_PASSWORD)
[ ${#PI_PASSWORD} -ge 8 ] || die "PI_PASSWORD must be at least 8 characters"
[ -f "$BASE" ] || die "No AGL base image. Build it first: .\\build-agl.ps1 (it runs the Yocto build)."

# ---------------------------------------------------------------- tools and downloads
log "Installing build tools"
export DEBIAN_FRONTEND=noninteractive
apt-get -qq update
apt-get -qq install -y --no-install-recommends xz-utils fdisk e2fsprogs dosfstools curl ca-certificates openssl \
    rsync jq zstd procps >/dev/null
mount -t binfmt_misc binfmt_misc /proc/sys/fs/binfmt_misc 2>/dev/null || true
[ -e /proc/sys/fs/binfmt_misc/qemu-aarch64 ] || [ -e /proc/sys/fs/binfmt_misc/aarch64 ] ||
    die "Docker can't run ARM programs. Run once: docker run --privileged --rm tonistiigi/binfmt --install arm64"
eval "$(sed -n '/^OLLAMA_VERSION=/,/^STEPS=/p' "$BUILD/setup.sh" | grep -v '^STEPS=')"
eval "$(grep -E '^JELLYFIN(_FFMPEG)?(_VERSION|_SHA256)?=' "$BUILD/agl/setup-agl.sh")"

mkdir -p "$DL" "$MODELS_CACHE" "$OUT_DIR"
get() {
    local url=$1 f=$2 sum=$3
    if [ -f "$f" ] && echo "$sum  $f" | sha256sum -c --status; then info "$(basename "$f"): cached"; return; fi
    info "$(basename "$f"): downloading"
    curl -fL --retry 5 --retry-delay 5 --progress-bar -o "$f.part" "$url"
    echo "$sum  $f.part" | sha256sum -c --status || die "$(basename "$f"): checksum doesn't match"
    mv "$f.part" "$f"
}
log "Downloading (cached in work/)"
get "$VOSK_URL" "$DL/vosk-model-small-en-us-0.15.zip" "$VOSK_SHA256"
get "$PIPER_URL.onnx" "$DL/en_GB-alan-medium.onnx" "$PIPER_SHA256"
get "$PIPER_URL.onnx.json" "$DL/en_GB-alan-medium.onnx.json" "$PIPER_JSON_SHA256"
while IFS=: read -r f sum; do get "$OWW_URL/$f" "$DL/$f" "$sum"; done <<<"$OWW_FILES"
get "https://repo.jellyfin.org/files/server/linux/latest-stable/arm64/jellyfin_$JELLYFIN_VERSION-arm64.tar.xz" \
    "$DL/jellyfin_$JELLYFIN_VERSION-arm64.tar.xz" "$JELLYFIN_SHA256"
get "https://repo.jellyfin.org/files/ffmpeg/linux/latest-8.x/arm64/$JELLYFIN_FFMPEG" "$DL/$JELLYFIN_FFMPEG" "$JELLYFIN_FFMPEG_SHA256"
if [ "$LLM_MODE" != off ]; then
    get "https://github.com/ollama/ollama/releases/download/$OLLAMA_VERSION/ollama-linux-arm64.tar.zst" \
        "$DL/ollama-linux-arm64.tar.zst" "$OLLAMA_SHA256"
    name=${LLM_MODEL%%:*} tag=${LLM_MODEL#*:}
    [ "$tag" = "$LLM_MODEL" ] && tag=latest
    [[ "$name" == */* ]] || name="library/$name"
    [ -f "$MODELS_CACHE/manifests/registry.ollama.ai/$name/$tag" ] ||
        die "The AI model $LLM_MODEL isn't in work/ollama-models yet: build the Raspberry Pi OS image once (.\\build.ps1), or set LLM=off"
fi

# ---------------------------------------------------------------- unpack and mount
log "Unpacking the AGL base image"
rm -f "$TMP_IMG"
xz -dc "$BASE" > "$TMP_IMG"
truncate -s +${EXTRA_MB}M "$TMP_IMG"
sfdisk -d "$TMP_IMG"
NPARTS=$(sfdisk -d "$TMP_IMG" | grep -c '^/')
ROOTN=$NPARTS   # the root file system is the last partition
echo ", +" | sfdisk -q -N "$ROOTN" --no-reread "$TMP_IMG"
part() { sfdisk -d "$TMP_IMG" | awk -F'[=,]' -v p="img$1 " 'index($0, p) {gsub(/ /,""); print $2, $4}'; }
read -r BOOT_START BOOT_SIZE < <(part 1)
read -r ROOT_START ROOT_SIZE < <(part "$ROOTN")
BOOT_DEV=$(losetup -f --show -o $(( BOOT_START * 512 )) --sizelimit $(( BOOT_SIZE * 512 )) "$TMP_IMG")
ROOT_DEV=$(losetup -f --show -o $(( ROOT_START * 512 )) --sizelimit $(( ROOT_SIZE * 512 )) "$TMP_IMG")
unmount_all() {
    local m
    for m in "$ROOT/boot" "$ROOT/dev/pts" "$ROOT/dev" "$ROOT/proc" "$ROOT/sys" "$ROOT/run" "$ROOT/tmp" "$ROOT"; do
        mountpoint -q "$m" && umount -l "$m"
    done
    return 0
}
cleanup() {
    set +e
    unmount_all
    [ -n "${BOOT_DEV:-}" ] && losetup -d "$BOOT_DEV" 2>/dev/null
    [ -n "${ROOT_DEV:-}" ] && losetup -d "$ROOT_DEV" 2>/dev/null
}
trap cleanup EXIT
e2fsck -fy "$ROOT_DEV" >/dev/null || true
resize2fs "$ROOT_DEV" >/dev/null
mkdir -p "$ROOT"
mount "$ROOT_DEV" "$ROOT"
mkdir -p "$ROOT/boot"
mount "$BOOT_DEV" "$ROOT/boot"
mount -t proc proc "$ROOT/proc"
mount -t sysfs sys "$ROOT/sys"
mount --bind /dev "$ROOT/dev"
mount --bind /dev/pts "$ROOT/dev/pts"
mount -t tmpfs tmpfs "$ROOT/run"
mount -t tmpfs tmpfs "$ROOT/tmp"
grep -qi 'automotive grade linux\|^ID=agl' "$ROOT/etc/os-release" || die "The base image isn't AGL"
info "$(. "$ROOT/etc/os-release"; echo "$PRETTY_NAME")"
info "boot partition: $(ls "$ROOT/boot" | tr '\n' ' ' | cut -c1-200)"

RESOLV_WAS=""
if [ -e "$ROOT/etc/resolv.conf" ] || [ -L "$ROOT/etc/resolv.conf" ]; then
    RESOLV_WAS=$(readlink "$ROOT/etc/resolv.conf" || echo file)
    mv "$ROOT/etc/resolv.conf" "$ROOT/etc/resolv.conf.car-jarvis-orig"
fi
cp /etc/resolv.conf "$ROOT/etc/resolv.conf"
in_agl() { chroot "$ROOT" /usr/bin/env -i PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin HOME=/root LANG=C.UTF-8 "$@"; }
[ "$(in_agl uname -m)" = aarch64 ] || die "ARM emulation isn't working"

# ---------------------------------------------------------------- Ollama
if [ "$LLM_MODE" != off ]; then
    log "Adding Ollama $OLLAMA_VERSION and $LLM_MODEL"
    rm -rf "$ROOT/usr/local/lib/ollama"
    mkdir -p "$ROOT/usr/local"
    tar --zstd -xf "$DL/ollama-linux-arm64.tar.zst" -C "$ROOT/usr/local" --no-same-owner \
        --exclude='lib/ollama/cuda_*' --exclude='lib/ollama/*jetpack*'
    echo "$OLLAMA_VERSION" > "$ROOT/usr/local/lib/ollama/.version"
    mkdir -p "$ROOT/var/lib/ollama/models"
    rsync -a "$MODELS_CACHE/" "$ROOT/var/lib/ollama/models/" --exclude '*.part' --exclude '*.new'
fi

# ---------------------------------------------------------------- Car Jarvis
log "Installing Car Jarvis (setup-agl.sh, ARM emulation: 10-30 min)"
PROJECT=/root/car-jarvis-pi
rsync -r --chmod=D755,F644 --exclude /work --exclude /output --exclude /.git --exclude /test \
    --exclude /car-jarvis.conf --exclude /downloads --exclude __pycache__ "$BUILD/" "$ROOT$PROJECT/"
cp "$CONF" "$ROOT$PROJECT/car-jarvis.conf"
mkdir -p "$ROOT$PROJECT/downloads"
cp "$DL"/vosk-model-small-en-us-0.15.zip "$DL"/*.onnx "$DL"/*.onnx.json "$DL/jellyfin_$JELLYFIN_VERSION-arm64.tar.xz" \
    "$DL/$JELLYFIN_FFMPEG" "$ROOT$PROJECT/downloads/"
in_agl env PI_PASSWORD_HASH="$(openssl passwd -6 "$PI_PASSWORD")" bash "$PROJECT/agl/setup-agl.sh"
rm -rf "$ROOT$PROJECT"

# The Wi-Fi country, read by the kernel at boot.
if [ -n "$COUNTRY" ] && [ -f "$ROOT/boot/cmdline.txt" ]; then
    sed -i "s/ cfg80211.ieee80211_regdom=[A-Z]*//; s/\$/ cfg80211.ieee80211_regdom=$COUNTRY/" "$ROOT/boot/cmdline.txt"
fi

# ---------------------------------------------------------------- report
log "Checking the image"
REPORT=$OUT_DIR/car-jarvis-agl-build-report.txt
{
    echo "Car Jarvis AGL image, built $(date -u '+%Y-%m-%d %H:%M UTC')"
    echo "Base: $(. "$ROOT/etc/os-release"; echo "$PRETTY_NAME") + meta-car-jarvis"
    echo "Hostname: $(cat "$ROOT/etc/hostname")   Login: $PI_USER (sudo)   Wi-Fi: $(cfg WIFI_SSID '(none)')"
    echo
    echo "Services enabled at boot:"
    for s in sshd.socket connman avahi-daemon pipewire kuksa-databroker jellyfin ollama jarvis-audio-setup jarvis-output \
             jarvis-player jarvis-tts jarvis-stt jarvis-brain jarvis-listen jarvis-web jarvis-obd jarvis-power \
             jarvis-jellyfin-setup jarvis-ready; do
        printf '  %-24s %s\n' "$s" "$(in_agl systemctl is-enabled "$s" 2>/dev/null || true)"
    done
    echo
    echo "Python voice stack:"
    in_agl env PYTHONPATH=/opt/car-jarvis JARVIS_CONF=/etc/car-jarvis/jarvis.conf /opt/car-jarvis/venv/bin/python -c "
import numpy as np, onnxruntime, vosk, piper, kuksa_client
from carjarvis import brain, kuksa, listen, obd, output, stt, tts, wake, web
w = wake.HeyJarvis('/opt/car-jarvis/models/openwakeword')
print('  imports ok; wake word model loads; silence scores', round(max(w.process(np.zeros(1280, np.int16)) for _ in range(10)), 3))
print('  numpy', np.__version__, '/ onnxruntime', onnxruntime.__version__)
" 2>&1 | grep -v cpuid_info
    echo "  mpv: $(in_agl mpv --version 2>/dev/null | head -1)"
    echo "  KUKSA CA: $([ -f "$ROOT/etc/kuksa-val/CA.pem" ] && echo present || echo MISSING)"
    echo "  PipeWire ALSA device: $(ls "$ROOT"/usr/share/alsa/alsa.conf.d/*pipewire* 2>/dev/null | xargs -r -n1 basename | tr '\n' ' ')"
    echo "Jellyfin: $(ls "$ROOT/opt/jellyfin/jellyfin" >/dev/null 2>&1 && echo "$JELLYFIN_VERSION installed" || echo MISSING)"
    [ "$LLM_MODE" = off ] || echo "Ollama: $(cat "$ROOT/usr/local/lib/ollama/.version")"
    echo "Wi-Fi (connman): $(grep -c '^\[service_' "$ROOT/var/lib/connman/car-jarvis.config") network(s)"
    echo "Kernel command line: $(cat "$ROOT/boot/cmdline.txt" 2>/dev/null || echo '(no cmdline.txt)')"
    echo "Disk used: $(df -h --output=used "$ROOT" | tail -1 | tr -d ' ')"
} 2>&1 | tee "$REPORT"

# ---------------------------------------------------------------- tidy up
log "Cleaning up"
rm -f "$ROOT/etc/resolv.conf"
if [ "$RESOLV_WAS" = file ]; then mv "$ROOT/etc/resolv.conf.car-jarvis-orig" "$ROOT/etc/resolv.conf"
elif [ -n "$RESOLV_WAS" ]; then rm -f "$ROOT/etc/resolv.conf.car-jarvis-orig"; ln -s "$RESOLV_WAS" "$ROOT/etc/resolv.conf"
fi
rm -rf "$ROOT/root/.cache" "$ROOT/opt/car-jarvis/venv/.cache"
find "$ROOT/opt/car-jarvis" -name __pycache__ -prune -exec rm -rf {} +
# SELinux (permissive on AGL): relabel the new files on first boot.
[ -d "$ROOT/etc/selinux" ] && touch "$ROOT/.autorelabel"
sync
unmount_all

# ---------------------------------------------------------------- shrink
log "Shrinking the image"
e2fsck -fy "$ROOT_DEV" >/dev/null || true
resize2fs -M "$ROOT_DEV" >/dev/null 2>&1
BS=$(dumpe2fs -h "$ROOT_DEV" 2>/dev/null | awk -F: '/^Block size/{gsub(/ /,"",$2); print $2}')
BLOCKS=$(dumpe2fs -h "$ROOT_DEV" 2>/dev/null | awk -F: '/^Block count/{gsub(/ /,"",$2); print $2}')
BLOCKS=$(( BLOCKS + SLACK_MB * 1048576 / BS ))
resize2fs "$ROOT_DEV" "$BLOCKS" >/dev/null
e2fsck -fy "$ROOT_DEV" >/dev/null || true
losetup -d "$BOOT_DEV" "$ROOT_DEV"
BOOT_DEV="" ROOT_DEV=""
SECTORS=$(( (BLOCKS * BS / 512 + 2047) / 2048 * 2048 ))
echo ", $SECTORS" | sfdisk -q -N "$ROOTN" --no-reread "$TMP_IMG"
truncate -s $(( (ROOT_START + SECTORS) * 512 )) "$TMP_IMG"
trap - EXIT

log "Copying the image to output/"
cp "$TMP_IMG" "$OUT_DIR/car-jarvis-agl.img.part"
mv "$OUT_DIR/car-jarvis-agl.img.part" "$OUT_DIR/car-jarvis-agl.img"
rm -f "$TMP_IMG"
(cd "$OUT_DIR" && sha256sum car-jarvis-agl.img > car-jarvis-agl.img.sha256)
log "Done in $(( ($(date +%s) - START) / 60 )) min: output/car-jarvis-agl.img ($(( $(stat -c %s "$OUT_DIR/car-jarvis-agl.img") / 1048576 )) MB)"
echo "    Report: output/car-jarvis-agl-build-report.txt"
echo "    Flash it to a SECOND SD card with Raspberry Pi Imager (Use custom), choose NO to OS customisation."
