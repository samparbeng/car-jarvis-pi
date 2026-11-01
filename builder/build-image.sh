#!/bin/bash
# Builds output/car-jarvis.img: Raspberry Pi OS Lite (64-bit) with Car Jarvis
# fully installed, ready to flash. Runs inside a privileged debian:trixie
# container started by build.ps1:
#   /build                     this folder (downloads are cached in work/)
#   /config/car-jarvis.conf    your settings
# It runs setup.sh inside the image (CAR_JARVIS_IMAGE=1), so the image gets
# exactly what "sudo bash setup.sh" installs on a Pi.
set -Eeuo pipefail
# Say where it stopped, so a failure is never silent.
trap 'printf "\n\033[1;31mERROR: build stopped at line %s: %s\033[0m\n" "$LINENO" "$BASH_COMMAND" >&2' ERR

BUILD=/build
CONF=${CAR_JARVIS_CONF:-/config/car-jarvis.conf}
WORK=$BUILD/work
DL=$WORK/downloads
MODELS_CACHE=$WORK/ollama-models
OUT_DIR=$BUILD/output
TMP_IMG=/var/tmp/car-jarvis.img   # built on the container's own disk (much faster than the Windows folder)
ROOT=/mnt/root
URL_DESKTOP=https://downloads.raspberrypi.com/raspios_arm64_latest
URL_LITE=https://downloads.raspberrypi.com/raspios_lite_arm64_latest
EXTRA_MB=6500        # room for everything setup.sh installs; trimmed again at the end
SLACK_MB=600         # free space left in the finished image; the Pi grows it to the card on first boot

log() { printf '\n\033[1;36m==> %s\033[0m\n' "$*"; }
info() { printf '    %s\n' "$*"; }
die() { printf '\n\033[1;31mERROR: %s\033[0m\n' "$*" >&2; exit 1; }
START=$(date +%s)

# ---------------------------------------------------------------- config
[ -f "$CONF" ] || die "No config file. Copy car-jarvis.conf.example to car-jarvis.conf and fill it in."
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
PI_PASSWORD=$(cfg PI_PASSWORD)
SSH_KEY=$(cfg SSH_PUBLIC_KEY)
COUNTRY=$(cfg WIFI_COUNTRY)
LOCALE=$(cfg LOCALE en_GB.UTF-8)
KEYMAP=$(cfg KEYBOARD_LAYOUT gb)
LLM_MODE=$(cfg LLM auto)
LLM_MODEL=$(cfg LOCAL_LLM_MODEL qwen2.5:1.5b)
EDITION=$(cfg BASE_IMAGE desktop)
case "$EDITION" in
    desktop) BASE_URL=$URL_DESKTOP BASE=$WORK/base-desktop.img.xz BASE_LABEL="Raspberry Pi OS with Desktop (64-bit)" ;;
    lite) BASE_URL=$URL_LITE BASE=$WORK/base.img.xz BASE_LABEL="Raspberry Pi OS Lite (64-bit)" ;;
    *) die "BASE_IMAGE must be desktop or lite" ;;
esac

[[ "$PI_USER" =~ ^[a-z][a-z0-9_-]*$ ]] || die "PI_USER must be set: lowercase letters/numbers, starting with a letter (e.g. jarvis-admin)"
[ "$PI_USER" != jarvis ] && [ "$PI_USER" != ollama ] || die "PI_USER can't be 'jarvis' or 'ollama' (those are service accounts)"
[ ${#PI_PASSWORD} -ge 8 ] || die "PI_PASSWORD must be at least 8 characters (you need it for SSH and sudo)"
[[ "$COUNTRY" =~ ^[A-Z]{2}$ ]] || die "WIFI_COUNTRY must be set to two capital letters (e.g. GB, US, GH); Wi-Fi stays off without it"
[ -z "$SSH_KEY" ] || [[ "$SSH_KEY" =~ ^(ssh-|ecdsa-|sk-) ]] || die "SSH_PUBLIC_KEY doesn't look like a public key (it should start with ssh-ed25519 or ssh-rsa)"
[ -n "$(cfg WIFI_SSID)" ] || info "Note: WIFI_SSID is empty, so the Pi will only be reachable on its own hotspot or Ethernet."

# ---------------------------------------------------------------- tools
log "Installing build tools"
export DEBIAN_FRONTEND=noninteractive
apt-get -qq update
apt-get -qq install -y --no-install-recommends xz-utils fdisk e2fsprogs curl ca-certificates openssl \
    rsync jq zstd procps >/dev/null
mount -t binfmt_misc binfmt_misc /proc/sys/fs/binfmt_misc 2>/dev/null || true
if [ ! -e /proc/sys/fs/binfmt_misc/qemu-aarch64 ] && [ ! -e /proc/sys/fs/binfmt_misc/aarch64 ]; then
    die "Docker can't run ARM programs. Run once: docker run --privileged --rm tonistiigi/binfmt --install arm64"
fi

# Pinned download URLs and checksums come from setup.sh, so both stay in step.
eval "$(sed -n '/^OLLAMA_VERSION=/,/^STEPS=/p' "$BUILD/setup.sh" | grep -v '^STEPS=')"

# ---------------------------------------------------------------- downloads (cached in work/)
mkdir -p "$DL" "$MODELS_CACHE" "$OUT_DIR"
get() {  # get URL FILE SHA256
    local url=$1 f=$2 sum=$3
    if [ -f "$f" ] && echo "$sum  $f" | sha256sum -c --status; then info "$(basename "$f"): cached"; return; fi
    info "$(basename "$f"): downloading"
    curl -fL --retry 5 --retry-delay 5 --progress-bar -o "$f.part" "$url"
    echo "$sum  $f.part" | sha256sum -c --status || die "$(basename "$f"): checksum doesn't match"
    mv "$f.part" "$f"
}

log "Downloading (cached in work/ for the next build)"
if [ ! -f "$BASE" ]; then
    url=$(curl -fsSLI -o /dev/null -w '%{url_effective}' "$BASE_URL")
    info "$BASE_LABEL: $(basename "$url")"
    sum=$(curl -fsSL "$url.sha256" | cut -d' ' -f1)
    get "$url" "$BASE" "$sum"
    basename "$url" > "$BASE.name"
else
    info "$BASE_LABEL: cached ($(cat "$BASE.name" 2>/dev/null || basename "$BASE"))"
fi
get "$VOSK_URL" "$DL/vosk-model-small-en-us-0.15.zip" "$VOSK_SHA256"
get "$PIPER_URL.onnx" "$DL/en_GB-alan-medium.onnx" "$PIPER_SHA256"
get "$PIPER_URL.onnx.json" "$DL/en_GB-alan-medium.onnx.json" "$PIPER_JSON_SHA256"
while IFS=: read -r f sum; do get "$OWW_URL/$f" "$DL/$f" "$sum"; done <<<"$OWW_FILES"

if [ "$LLM_MODE" != off ]; then
    get "https://github.com/ollama/ollama/releases/download/$OLLAMA_VERSION/ollama-linux-arm64.tar.zst" \
        "$DL/ollama-linux-arm64.tar.zst" "$OLLAMA_SHA256"
    # The AI model, straight from Ollama's registry in the layout Ollama stores it
    # (manifests/<registry>/<namespace>/<name>/<tag> + blobs/sha256-<hash>).
    name=${LLM_MODEL%%:*} tag=${LLM_MODEL#*:}
    [ "$tag" = "$LLM_MODEL" ] && tag=latest
    [[ "$name" == */* ]] || name="library/$name"
    mdir="$MODELS_CACHE/manifests/registry.ollama.ai/$name"
    mkdir -p "$mdir" "$MODELS_CACHE/blobs"
    curl -fsSL --retry 5 -H 'Accept: application/vnd.docker.distribution.manifest.v2+json' \
        -o "$mdir/$tag.new" "https://registry.ollama.ai/v2/$name/manifests/$tag" ||
        die "Couldn't find the AI model $LLM_MODEL in Ollama's library (check LOCAL_LLM_MODEL)"
    for d in $(jq -r '.config.digest, .layers[].digest' "$mdir/$tag.new"); do
        f="$MODELS_CACHE/blobs/${d/:/-}"
        if [ -f "$f" ] && echo "${d#sha256:}  $f" | sha256sum -c --status; then continue; fi
        info "$LLM_MODEL: downloading $(jq -r --arg d "$d" '[.config, .layers[]] | map(select(.digest==$d))[0].size / 1048576 | floor' "$mdir/$tag.new") MB"
        curl -fL --retry 5 --retry-delay 5 --progress-bar -o "$f.part" "https://registry.ollama.ai/v2/$name/blobs/$d"
        echo "${d#sha256:}  $f.part" | sha256sum -c --status || die "$LLM_MODEL: checksum doesn't match"
        mv "$f.part" "$f"
    done
    mv "$mdir/$tag.new" "$mdir/$tag"
    info "$LLM_MODEL: ready"
fi

# ---------------------------------------------------------------- unpack and mount
log "Unpacking the image"
rm -f "$TMP_IMG"
xz -dc "$BASE" > "$TMP_IMG"
truncate -s +${EXTRA_MB}M "$TMP_IMG"
echo ", +" | sfdisk -q -N 2 --no-reread "$TMP_IMG"
part() {  # part N -> "start size" in sectors
    sfdisk -d "$TMP_IMG" | awk -F'[=,]' -v p="img$1 " 'index($0, p) {gsub(/ /,""); print $2, $4}'
}
read -r BOOT_START BOOT_SIZE < <(part 1)
read -r ROOT_START ROOT_SIZE < <(part 2)
# No udev in containers, so map each partition with an offset instead of losetup -P.
BOOT_DEV=$(losetup -f --show -o $(( BOOT_START * 512 )) --sizelimit $(( BOOT_SIZE * 512 )) "$TMP_IMG")
ROOT_DEV=$(losetup -f --show -o $(( ROOT_START * 512 )) --sizelimit $(( ROOT_SIZE * 512 )) "$TMP_IMG")

unmount_all() {
    local m
    for m in "$ROOT/boot/firmware" "$ROOT/dev/pts" "$ROOT/dev" "$ROOT/proc" "$ROOT/sys" "$ROOT/run" "$ROOT"; do
        mountpoint -q "$m" && umount -l "$m"
    done
    return 0
}
cleanup() {
    set +e
    pkill -f "ollama serve" 2>/dev/null
    unmount_all
    [ -n "${BOOT_DEV:-}" ] && losetup -d "$BOOT_DEV" 2>/dev/null
    [ -n "${ROOT_DEV:-}" ] && losetup -d "$ROOT_DEV" 2>/dev/null
}
trap cleanup EXIT

e2fsck -fy "$ROOT_DEV" >/dev/null || true
resize2fs "$ROOT_DEV" >/dev/null
mkdir -p "$ROOT"
mount "$ROOT_DEV" "$ROOT"
mount "$BOOT_DEV" "$ROOT/boot/firmware"
mount -t proc proc "$ROOT/proc"
mount -t sysfs sys "$ROOT/sys"
mount --bind /dev "$ROOT/dev"
mount --bind /dev/pts "$ROOT/dev/pts"
mount -t tmpfs tmpfs "$ROOT/run"

grep -q 'VERSION_CODENAME=trixie' "$ROOT/etc/os-release" || die "The base image isn't Debian 13 trixie; delete $BASE to fetch the current one."
[ -f "$ROOT/boot/firmware/kernel_2712.img" ] || die "The base image has no Raspberry Pi 5 kernel; delete $BASE."

# Kept as they were, so the Pi still does its first-boot jobs (grow the file
# system to fill the card, make unique SSH keys).
cp -a "$ROOT/etc/machine-id" /tmp/machine-id.orig 2>/dev/null || true
BASE_HAD_HOST_KEYS=$(compgen -G "$ROOT/etc/ssh/ssh_host_*_key" | wc -l || true)

mv "$ROOT/etc/resolv.conf" "$ROOT/etc/resolv.conf.car-jarvis-orig"
cp /etc/resolv.conf "$ROOT/etc/resolv.conf"
# Don't let package installs start services inside the build.
printf '#!/bin/sh\nexit 101\n' > "$ROOT/usr/sbin/policy-rc.d"
chmod +x "$ROOT/usr/sbin/policy-rc.d"

in_pi() { chroot "$ROOT" /usr/bin/env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin HOME=/root \
    DEBIAN_FRONTEND=noninteractive LANG=C.UTF-8 "$@"; }
[ "$(in_pi uname -m)" = aarch64 ] || die "ARM emulation isn't working"

# ---------------------------------------------------------------- headless basics
# (What Raspberry Pi Imager's customisation would otherwise do.)
log "Login user, SSH, locale and keyboard"
HASH=$(openssl passwd -6 "$PI_PASSWORD")
# Renames the image's placeholder user, sets the password and turns off the
# first-boot "create a user" prompt.
in_pi /usr/lib/userconf-pi/userconf "$PI_USER" "$HASH" >/dev/null 2>&1 || true
in_pi id "$PI_USER" >/dev/null 2>&1 || die "Creating user $PI_USER failed"
HOME_DIR=$(in_pi getent passwd "$PI_USER" | cut -d: -f6)
if [ -n "$SSH_KEY" ]; then
    install -d -m 700 "$ROOT$HOME_DIR/.ssh"
    printf '%s\n' "$SSH_KEY" > "$ROOT$HOME_DIR/.ssh/authorized_keys"
    chmod 600 "$ROOT$HOME_DIR/.ssh/authorized_keys"
    in_pi chown -R "$PI_USER:$PI_USER" "$HOME_DIR/.ssh"
    info "SSH key added for $PI_USER"
fi
in_pi systemctl enable ssh >/dev/null 2>&1
rm -f "$ROOT/boot/firmware/ssh" 2>/dev/null || true

if grep -q "^# *$LOCALE " "$ROOT/etc/locale.gen" || grep -q "^$LOCALE " "$ROOT/etc/locale.gen"; then
    sed -i "s/^# *\($LOCALE .*\)/\1/" "$ROOT/etc/locale.gen"
    in_pi locale-gen >/dev/null
    printf 'LANG=%s\n' "$LOCALE" > "$ROOT/etc/default/locale"
    info "locale $LOCALE"
else
    info "Unknown LOCALE $LOCALE, keeping the default"
fi
sed -i "s/^XKBLAYOUT=.*/XKBLAYOUT=\"$KEYMAP\"/" "$ROOT/etc/default/keyboard" 2>/dev/null || true
# Everything is configured here; cloud-init has nothing to do on first boot.
touch "$ROOT/etc/cloud/cloud-init.disabled"

# ---------------------------------------------------------------- Ollama and the AI model
if [ "$LLM_MODE" != off ]; then
    log "Adding Ollama $OLLAMA_VERSION and $LLM_MODEL"
    rm -rf "$ROOT/usr/local/lib/ollama"
    # The CUDA libraries (1.4 GB) are for NVIDIA boards; the Pi only needs the CPU ones.
    tar --zstd -xf "$DL/ollama-linux-arm64.tar.zst" -C "$ROOT/usr/local" --no-same-owner \
        --exclude='lib/ollama/cuda_*' --exclude='lib/ollama/*jetpack*'
    echo "$OLLAMA_VERSION" > "$ROOT/usr/local/lib/ollama/.version"
    mkdir -p "$ROOT/var/lib/ollama/models"
    rsync -a "$MODELS_CACHE/" "$ROOT/var/lib/ollama/models/" --exclude '*.part' --exclude '*.new'
fi

# ---------------------------------------------------------------- Car Jarvis (setup.sh)
log "Running setup.sh inside the image (slow: ARM emulation, 15-40 min)"
PROJECT=$HOME_DIR/car-jarvis-pi
rsync -r --chmod=D755,F644 --exclude /work --exclude /output --exclude /.git --exclude /test \
    --exclude /car-jarvis.conf --exclude /downloads --exclude __pycache__ "$BUILD/" "$ROOT$PROJECT/"
cp "$CONF" "$ROOT$PROJECT/car-jarvis.conf"
mkdir -p "$ROOT$PROJECT/downloads"
cp "$DL"/*.zip "$DL"/*.onnx "$DL"/*.onnx.json "$ROOT$PROJECT/downloads/"
in_pi env CAR_JARVIS_IMAGE=1 CAR_JARVIS_LOGIN_USER="$PI_USER" bash "$PROJECT/setup.sh" --no-test
rm -rf "$ROOT$PROJECT/downloads"
in_pi chown -R "$PI_USER:$PI_USER" "$PROJECT"
chmod 600 "$ROOT$PROJECT/car-jarvis.conf"
[ "$LLM_MODE" = off ] || in_pi chown -R ollama:ollama /var/lib/ollama

# ---------------------------------------------------------------- check what we built
log "Checking the image"
REPORT=$OUT_DIR/car-jarvis-build-report.txt
{
    echo "Car Jarvis image, built $(date -u '+%Y-%m-%d %H:%M UTC')"
    echo "Base: $(cat "$BASE.name" 2>/dev/null || echo cached image)"
    echo "Hostname: $(cat "$ROOT/etc/hostname")   User: $PI_USER   Wi-Fi: $(cfg WIFI_SSID '(none)')   Country: $COUNTRY"
    echo "Default target: $(in_pi systemctl get-default)   Edition: $EDITION"
    echo "Desktop login: $(grep -h '^autologin-user=' "$ROOT/etc/lightdm/lightdm.conf" 2>/dev/null || echo 'none (console)')"
    echo "Desktop sound server (PipeWire): $([ "$(readlink "$ROOT/etc/systemd/user/pipewire.service" 2>/dev/null)" = /dev/null ] && echo 'off (voice services own the audio)' || echo on)"
    echo "Wi-Fi radio: $(grep -h '^WirelessEnabled=' "$ROOT/var/lib/NetworkManager/NetworkManager.state" 2>/dev/null)"
    echo
    echo "Services enabled at boot:"
    for s in ssh NetworkManager avahi-daemon lightdm wayvnc bluetooth bluealsa jellyfin ollama jarvis-audio-setup \
             jarvis-output jarvis-player jarvis-tts jarvis-stt jarvis-brain jarvis-listen jarvis-web jarvis-network \
             jarvis-bluetooth jarvis-jellyfin-setup jarvis-ready jarvis-bootdiag; do
        printf '  %-24s %s\n' "$s" "$(in_pi systemctl is-enabled "$s" 2>/dev/null || true)"
    done
    echo
    echo "Python voice stack:"
    in_pi env PYTHONPATH=/opt/car-jarvis JARVIS_CONF=/etc/car-jarvis/jarvis.conf /opt/car-jarvis/venv/bin/python -c "
import numpy, onnxruntime, vosk, piper
from carjarvis import brain, listen, output, stt, tts, wake, web
import os
w = wake.HeyJarvis('/opt/car-jarvis/models/openwakeword')
import numpy as np
print('  imports ok; wake word model loads; silence scores', round(max(w.process(np.zeros(1280, np.int16)) for _ in range(10)), 3))
print('  numpy', numpy.__version__, '/ onnxruntime', onnxruntime.__version__)
" 2>&1 | grep -v cpuid_info
    echo
    echo "Models:"
    (cd "$ROOT/opt/car-jarvis/models" && du -sh vosk piper openwakeword | sed 's/^/  /')
    if [ "$LLM_MODE" != off ]; then
        echo
        echo "Ollama:"
        in_pi /usr/local/bin/ollama --version 2>&1 | sed 's/^/  /' | grep -iv warning || true
        # Start Ollama briefly to prove it can see the model.
        in_pi env OLLAMA_MODELS=/var/lib/ollama/models OLLAMA_HOST=127.0.0.1:11555 HOME=/tmp \
            /usr/local/bin/ollama serve >/tmp/ollama.log 2>&1 &
        ok=""
        for _ in $(seq 1 60); do
            out=$(in_pi env OLLAMA_HOST=127.0.0.1:11555 HOME=/tmp /usr/local/bin/ollama list 2>/dev/null) && { ok=1; break; }
            sleep 2
        done
        pkill -f "ollama serve" 2>/dev/null || true
        [ -n "$ok" ] && sed 's/^/  /' <<<"$out" || echo "  ollama didn't start under emulation (see the build log); the model files are in place"
    fi
    echo
    echo "Wi-Fi connections: $(ls "$ROOT/etc/NetworkManager/system-connections" | tr '\n' ' ')"
    echo "Kernel command line: $(cat "$ROOT/boot/firmware/cmdline.txt")"
    echo "Disk used: $(df -h --output=used "$ROOT" | tail -1 | tr -d ' ')"
} 2>&1 | tee "$REPORT"
sleep 2

# ---------------------------------------------------------------- tidy up
log "Cleaning up"
rm -f "$ROOT/usr/sbin/policy-rc.d"
mv -f "$ROOT/etc/resolv.conf.car-jarvis-orig" "$ROOT/etc/resolv.conf"
in_pi apt-get clean
rm -rf "$ROOT/var/lib/apt/lists/"* "$ROOT/var/cache/car-jarvis/"* "$ROOT/tmp/"* "$ROOT/root/.ollama" \
    "$ROOT/root/.cache" "$ROOT/opt/car-jarvis/venv/.cache"
find "$ROOT/opt/car-jarvis" -name __pycache__ -prune -exec rm -rf {} +
[ "$BASE_HAD_HOST_KEYS" -gt 0 ] || rm -f "$ROOT"/etc/ssh/ssh_host_*  # each Pi makes its own at first boot
if [ -f /tmp/machine-id.orig ]; then cp -a /tmp/machine-id.orig "$ROOT/etc/machine-id"; else rm -f "$ROOT/etc/machine-id"; fi
rm -f "$ROOT/var/lib/dbus/machine-id"
sync
unmount_all

# ---------------------------------------------------------------- shrink
log "Shrinking the image (the Pi grows it to fill the SD card on first boot)"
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
echo ", $SECTORS" | sfdisk -q -N 2 --no-reread "$TMP_IMG"
truncate -s $(( (ROOT_START + SECTORS) * 512 )) "$TMP_IMG"
trap - EXIT

log "Copying the image to output/"
cp "$TMP_IMG" "$OUT_DIR/car-jarvis.img.part"
mv "$OUT_DIR/car-jarvis.img.part" "$OUT_DIR/car-jarvis.img"
rm -f "$TMP_IMG"
(cd "$OUT_DIR" && sha256sum car-jarvis.img > car-jarvis.img.sha256)

log "Done in $(( ($(date +%s) - START) / 60 )) min: output/car-jarvis.img ($(( $(stat -c %s "$OUT_DIR/car-jarvis.img") / 1048576 )) MB)"
echo "    Report: output/car-jarvis-build-report.txt"
echo "    Flash it with Raspberry Pi Imager: Choose OS > Use custom > car-jarvis.img,"
echo "    and choose NO when Imager offers OS customisation (it's all built in)."
