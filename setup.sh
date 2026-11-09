#!/bin/bash
# Car Jarvis setup: run on the Raspberry Pi 5 over SSH, from this folder:
#
#     sudo bash setup.sh            install or resume (skips finished steps)
#     sudo bash setup.sh --redo X   run step X again even if it finished
#     sudo bash setup.sh --no-test  skip the audio self-test at the end
#     sudo bash setup.sh --list     list the steps
#
# Needs car-jarvis.conf next to this script (copy car-jarvis.conf.example).
# Safe to run again at any time. Log: /var/log/car-jarvis-setup.log
#
# build.ps1 also runs this script inside the SD card image it builds, with
# CAR_JARVIS_IMAGE=1: then nothing is started (there's no running Pi), and
# what needs real hardware (Jellyfin's first-run setup, sound cards) happens
# at first boot instead.
set -euo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
IMAGE=${CAR_JARVIS_IMAGE:-0}
LOG=/var/log/car-jarvis-setup.log
DONE_DIR=/var/lib/car-jarvis/setup-done
APP=/opt/car-jarvis
MODELS=$APP/models
CACHE=/var/cache/car-jarvis
STATE=/var/lib/car-jarvis
ETC=/etc/car-jarvis
MEDIA=/srv/media

# Pinned downloads (checked against these SHA-256 sums).
OLLAMA_VERSION=v0.40.13
OLLAMA_SHA256=913d9a28da6da86d551ce4ca531457767bb14d511cbc1d5ca93e9b3b8b9a8666
VOSK_URL=https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip
VOSK_SHA256=30f26242c4eb449f948e42cb302dd7a686cb29a3423a8367f99ff41780942498
# Whisper tiny.en for faster-whisper (CTranslate2, int8 at load), pinned to one revision.
WHISPER_URL=https://huggingface.co/Systran/faster-whisper-tiny.en/resolve/0d3d19a32d3338f10357c0889762bd8d64bbdeba
WHISPER_FILES="config.json:14b1b421a90349bc551b881461426b561a874049cb9e4c4864f2ca384f6a7cc5
model.bin:1a5afae06a4db91c975c9a9d78be5cc110ee4ea022ad57d55492e4550e936b2a
tokenizer.json:929c5252409436dce1b38a75d1abbcb5e132d170d8e324e4e04ed915fa2d22df
vocabulary.txt:ff77588746d3a2595d32ab5b69ffd7b95ce2441ac57533cb66fc3eb575a115cf"
PIPER_URL=https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/en/en_GB/alan/medium/en_GB-alan-medium
PIPER_SHA256=0a309668932205e762801f1efc2736cd4b0120329622adf62be09e56339d3330
PIPER_JSON_SHA256=c0f0d124e5895c00e7c03b35dcc8287f319a6998a365b182deb5c8e752ee8c1e
# More voices to choose from in Settings: path under rhasspy/piper-voices, .onnx and .onnx.json checksums.
PIPER_VOICES_URL=https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/en
PIPER_VOICES="en_GB/northern_english_male/medium/en_GB-northern_english_male-medium:57a219ae8e638873db7d18893304be5069c42868f392bb95c3ff17f0690d0689:69557ed3d974463453e9b0c09dd99a7ed0e52b8b87b64b357dbeeb2540a97d47
en_US/ryan/high/en_US-ryan-high:b3990d7606e183ec8dbfba70a4607074f162de1a0c412e0180d1ff60bb154eca:c6d3b98f08315cb4bebf0d49d50fc4ff491b503c64b940cd3d5ca28543b48011
en_US/lessac/high/en_US-lessac-high:4cabf7c3a638017137f34a1516522032d4fe3f38228a843cc9b764ddcbcd9e09:db42b97d9859f257bc1561b8ed980e7fb2398402050a74ddd6cbec931a92412f
en_GB/cori/high/en_GB-cori-high:470b4dd634c98f8a4850d7626ffc3dfc90774628eeef6605a6dd8f88f30a5903:9e7fb5b5671612c22f3c81cbe46c1ae87b031a4632bcb509e499dad6f1e2adec"
KUKSA_VERSION=0.6.1  # the KUKSA databroker AGL unagi ships
KUKSA_SHA256=5a54e021fbaed16a023b13305895158ccf261a31176860a2352bbe9146c13ab9
VSS_JSON_URL=https://github.com/COVESA/vehicle_signal_specification/releases/download/v6.0/vss.json
VSS_JSON_SHA256=b77785180dbe7fc674e4965ab9c1c58dcc97433867cf4abf4e3f78c013550e78
OWW_URL=https://github.com/dscripka/openWakeWord/releases/download/v0.5.1
OWW_FILES="melspectrogram.onnx:ba2b0e0f8b7b875369a2c89cb13360ff53bac436f2895cced9f479fa65eb176f
embedding_model.onnx:70d164290c1d095d1d4ee149bc5e00543250a7316b59f31d056cff7bd3075c1f
hey_jarvis_v0.1.onnx:94a13cfe60075b132f6a472e7e462e8123ee70861bc3fb58434a73712ee0d2cb"

STEPS="packages jellyfin users python whisper voices youtube models ollama kuksa app system network services llm-model jellyfin-setup selftest"  # app..services and selftest run every time
JARVIS_SERVICES="jarvis-audio-setup jarvis-output jarvis-player jarvis-tts jarvis-stt jarvis-brain jarvis-listen jarvis-web jarvis-history jarvis-network jarvis-bluetooth jarvis-obd jarvis-nav jarvis-power"

# ---------------------------------------------------------------- helpers
c_step() { printf '\n\033[1;36m==> [%s] %s\033[0m\n' "$1" "$2"; }
info() { printf '    %s\n' "$*"; }
warn() { printf '\033[1;33m    WARNING: %s\033[0m\n' "$*"; }
die() { printf '\n\033[1;31mERROR: %s\033[0m\n    Log: %s\n' "$*" "$LOG" >&2; exit 1; }

REDO=() NO_TEST=0
while [ $# -gt 0 ]; do
    case "$1" in
        --redo) REDO+=("${2:?--redo needs a step name}"); shift ;;
        --no-test) NO_TEST=1 ;;
        --list) echo "$STEPS" | tr ' ' '\n'; exit 0 ;;
        -h|--help) sed -n '2,11s/^# \{0,1\}//p' "$0"; exit 0 ;;
        *) die "unknown option $1 (try --help)" ;;
    esac
    shift
done

if [ "$(id -u)" -ne 0 ]; then
    exec sudo bash "$0" "$@"
fi

mkdir -p "$DONE_DIR" "$CACHE" "$(dirname "$LOG")"
exec > >(tee -a "$LOG") 2>&1
echo
echo "======== Car Jarvis setup, $(date) ========"

is_done() {
    local s
    for s in "${REDO[@]+"${REDO[@]}"}"; do [ "$s" = "$1" ] && return 1; done
    [ -f "$DONE_DIR/$1" ]
}
mark_done() { date > "$DONE_DIR/$1"; }

# step NAME DESCRIPTION: returns 1 (skip) if NAME finished before.
step() {
    if is_done "$1"; then
        printf '\n\033[1;32m==> [%s] already done, skipping\033[0m\n' "$1"
        return 1
    fi
    c_step "$1" "$2"
    STEP_START=$(date +%s)
}
finish() {
    mark_done "$1"
    info "done in $(( $(date +%s) - STEP_START )) s"
}
# live CMD...: runs CMD only on a running Pi, not while building an image.
live() { [ "$IMAGE" = 1 ] || "$@"; }

# fetch URL DEST SHA256: downloads unless DEST already has the right checksum.
# A copy in ./downloads/ (same file name) is used instead of downloading.
fetch() {
    local url=$1 dest=$2 sum=$3 name
    name=$(basename "$dest")
    if [ -f "$dest" ] && echo "$sum  $dest" | sha256sum -c --status; then
        info "$name: already here"
        return 0
    fi
    if [ -f "$HERE/downloads/$name" ] && echo "$sum  $HERE/downloads/$name" | sha256sum -c --status; then
        info "$name: copying from downloads/"
        cp "$HERE/downloads/$name" "$dest.part"
    else
        info "$name: downloading"
        curl -fL --retry 5 --retry-delay 5 -C - --progress-bar -o "$dest.part" "$url" ||
            curl -fL --retry 5 --retry-delay 5 --progress-bar -o "$dest.part" "$url"
    fi
    echo "$sum  $dest.part" | sha256sum -c --status || {
        rm -f "$dest.part"
        die "$name: checksum doesn't match (corrupted or changed download). Run setup again."
    }
    mv "$dest.part" "$dest"
}

# ---------------------------------------------------------------- config
[ -f "$HERE/car-jarvis.conf" ] ||
    die "car-jarvis.conf not found next to setup.sh. Copy car-jarvis.conf.example to car-jarvis.conf and fill it in."
chmod 600 "$HERE/car-jarvis.conf"
# Strip Windows line endings from everything we install (files edited on Windows).
find "$HERE" -path "$HERE/downloads" -prune -o -type f \( -name '*.sh' -o -name '*.conf*' -o -name '*.py' \
    -o -name '*.service' -o -name '*.html' -o -name '*.rules' -o -name '*.txt' -o -path '*/sbin/*' \
    -o -path '*/bin/*' \) -print0 | xargs -0 sed -i 's/\r$//'

# Reads KEY=value lines literally (no shell parsing, so symbols in passwords are fine).
while IFS= read -r line || [ -n "$line" ]; do
    [[ "$line" =~ ^[[:space:]]*([A-Z0-9_]+)[[:space:]]*=(.*)$ ]] || continue
    key=${BASH_REMATCH[1]} val=${BASH_REMATCH[2]}
    val="${val#"${val%%[![:space:]]*}"}"; val="${val%"${val##*[![:space:]]}"}"
    if [[ "$val" =~ ^\"(.*)\"$ || "$val" =~ ^\'(.*)\'$ ]]; then val=${BASH_REMATCH[1]}; fi
    printf -v "CFG_$key" '%s' "$val"
done < "$HERE/car-jarvis.conf"
cfg() { local v="CFG_$1"; printf '%s' "${!v:-${2:-}}"; }

PI_HOSTNAME=$(cfg PI_HOSTNAME car-jarvis)
LOGIN_USER=${CAR_JARVIS_LOGIN_USER:-${SUDO_USER:-$(id -un 1000 2>/dev/null || echo root)}}
LLM_MODE=$(cfg LLM auto)
LOCAL_LLM_MODEL=$(cfg LOCAL_LLM_MODEL qwen2.5:1.5b)

[[ "$PI_HOSTNAME" =~ ^[a-zA-Z0-9-]+$ ]] || die "PI_HOSTNAME can only use letters, numbers and -"
pw=$(cfg HOTSPOT_PASSWORD); [ ${#pw} -ge 8 ] || die "HOTSPOT_PASSWORD in car-jarvis.conf must be at least 8 characters"
[ -n "$(cfg JELLYFIN_PASSWORD)" ] || [ -s "$STATE/jellyfin.env" ] || die "JELLYFIN_PASSWORD is empty in car-jarvis.conf"
for n in WIFI WIFI2 WIFI3; do
    pw=$(cfg "${n}_PASSWORD")
    if [ -n "$(cfg "${n}_SSID")" ] && [ ${#pw} -lt 8 ]; then
        die "${n}_PASSWORD must be at least 8 characters (or leave ${n}_SSID empty)"
    fi
done
[ -z "$(cfg WIFI_COUNTRY)" ] || [[ "$(cfg WIFI_COUNTRY)" =~ ^[A-Z]{2}$ ]] || die "WIFI_COUNTRY must be two capital letters, like GB"

# ---------------------------------------------------------------- preflight
c_step preflight "Checking the Pi"
[ "$(uname -m)" = aarch64 ] || die "This needs 64-bit Raspberry Pi OS (found $(uname -m)). Flash 'Raspberry Pi OS Lite (64-bit)'."
. /etc/os-release
[ "${VERSION_CODENAME:-}" = trixie ] ||
    die "This needs Raspberry Pi OS based on Debian 13 'trixie' (found ${PRETTY_NAME:-unknown}). Flash the current Raspberry Pi OS Lite (64-bit)."
if [ "$IMAGE" = 1 ]; then
    info "Building an SD card image"
else
    MODEL=$(tr -d '\0' < /proc/device-tree/model 2>/dev/null || echo unknown)
    info "Board: $MODEL"
    [[ "$MODEL" == *"Raspberry Pi 5"* ]] || warn "This was made for a Raspberry Pi 5; continuing anyway."
fi
info "Memory: $(( $(awk '/MemTotal/{print $2}' /proc/meminfo) / 1024 )) MB, free disk: $(df -BG --output=avail / | tail -1 | tr -d ' ')"
[ "$(df -BM --output=avail / | tail -1 | tr -dc 0-9)" -gt 5000 ] || die "Less than 5 GB free on the SD card."
if ! curl -fsS -o /dev/null --max-time 10 https://deb.debian.org; then
    is_done ollama && is_done models && is_done python && is_done jellyfin ||
        die "No internet. Setup downloads about 3 GB; connect the Pi to Wi-Fi with internet and run it again."
    warn "No internet, but all downloads are done; continuing."
fi
info "Login user: $LOGIN_USER"

# ---------------------------------------------------------------- packages
if step packages "Installing system packages (2-5 min)"; then
    export DEBIAN_FRONTEND=noninteractive
    apt-get update
    apt-get install -y --no-install-recommends \
        alsa-utils mpv bluez bluez-alsa-utils libasound2-plugin-bluez \
        python3 python3-venv libatomic1 jq curl ca-certificates zstd iw rfkill wireless-regdb \
        avahi-daemon avahi-utils network-manager dnsmasq-base samba sudo \
        gnupg bsdextrautils gpsd
    finish packages
fi

# ---------------------------------------------------------------- jellyfin
if step jellyfin "Installing Jellyfin (2-4 min)"; then
    install -d -m 755 /etc/apt/keyrings
    curl -fsSL https://repo.jellyfin.org/jellyfin_team.gpg.key | gpg --dearmor --yes -o /etc/apt/keyrings/jellyfin.gpg
    cat > /etc/apt/sources.list.d/jellyfin.sources <<EOF
Types: deb
URIs: https://repo.jellyfin.org/debian
Suites: $VERSION_CODENAME
Components: main
Architectures: arm64
Signed-By: /etc/apt/keyrings/jellyfin.gpg
EOF
    apt-get update
    DEBIAN_FRONTEND=noninteractive apt-get install -y jellyfin
    systemctl enable jellyfin
    live systemctl start jellyfin
    finish jellyfin
fi

# ---------------------------------------------------------------- users
if step users "Creating service accounts and folders"; then
    getent group jarvis >/dev/null || groupadd --system jarvis
    id jarvis >/dev/null 2>&1 || useradd --system --gid jarvis --home-dir "$STATE" --shell /usr/sbin/nologin jarvis
    usermod -aG audio,bluetooth,video,systemd-journal jarvis
    getent group ollama >/dev/null || groupadd --system ollama
    id ollama >/dev/null 2>&1 || useradd --system --gid ollama --home-dir /var/lib/ollama --shell /usr/sbin/nologin ollama
    [ "$LOGIN_USER" != root ] && usermod -aG audio,bluetooth,jarvis,jellyfin "$LOGIN_USER"
    install -d -o jarvis -g jarvis -m 750 "$STATE"
    install -d -o ollama -g ollama -m 750 /var/lib/ollama
    install -d -m 755 "$APP" "$MODELS"
    install -d -m 750 -g jarvis "$ETC"
    install -d -m 2775 -o "$LOGIN_USER" -g jellyfin "$MEDIA" "$MEDIA/music"
    finish users
fi

# ---------------------------------------------------------------- python
REQ_SUM=$(sha256sum "$HERE/requirements.txt" | cut -c1-16)
if [ "$(cat "$APP/venv/.requirements" 2>/dev/null)" != "$REQ_SUM" ]; then rm -f "$DONE_DIR/python"; fi
if step python "Installing the Python voice libraries (1-3 min)"; then
    [ -x "$APP/venv/bin/python" ] || python3 -m venv "$APP/venv"
    "$APP/venv/bin/pip" install --disable-pip-version-check -q --upgrade pip
    "$APP/venv/bin/pip" install --disable-pip-version-check --require-hashes -r "$HERE/requirements.txt"
    "$APP/venv/bin/python" -c "import numpy, onnxruntime, vosk, piper; print('    numpy', numpy.__version__, '/ onnxruntime', onnxruntime.__version__)"
    echo "$REQ_SUM" > "$APP/venv/.requirements"
    finish python
fi

# ---------------------------------------------------------------- Whisper
# A second, more accurate speech recognizer (jarvis-stt uses it after Vosk), ~80 MB.
if step whisper "Downloading the Whisper speech model (~80 MB)"; then
    install -d "$MODELS/whisper"
    while IFS=: read -r f sum; do
        fetch "$WHISPER_URL/$f" "$MODELS/whisper/$f" "$sum"
    done <<<"$WHISPER_FILES"
    chmod -R a+rX "$MODELS/whisper"
    finish whisper
fi

# ---------------------------------------------------------------- voices
if step voices "Downloading more voices for Jarvis (~360 MB)"; then
    install -d "$MODELS/piper"
    while IFS=: read -r path sum jsum; do
        n=$(basename "$path")
        fetch "$PIPER_VOICES_URL/$path.onnx" "$MODELS/piper/$n.onnx" "$sum"
        fetch "$PIPER_VOICES_URL/$path.onnx.json" "$MODELS/piper/$n.onnx.json" "$jsum"
    done <<<"$PIPER_VOICES"
    chmod -R a+rX "$MODELS/piper"
    finish voices
fi

# ---------------------------------------------------------------- YouTube
# yt-dlp and Deno in their own venv, updated weekly by jarvis-ytdlp-update.timer.
# The sign-in (jarvis-youtube-signin, on the desktop as the login user) and the services share
# STATE/youtube through the jarvis group.
install -d -m 2770 -o jarvis -g jarvis "$STATE/youtube"
[ -f "$STATE/youtube-cookies.txt" ] && mv "$STATE/youtube-cookies.txt" "$STATE/youtube/cookies.txt" && chmod 660 "$STATE/youtube/cookies.txt"
if step youtube "Installing yt-dlp for YouTube"; then
    sh "$HERE/overlay/usr/local/sbin/jarvis-ytdlp-update"
    finish youtube
fi

# ---------------------------------------------------------------- models
if step models "Downloading voice models (~110 MB)"; then
    install -d "$MODELS/piper" "$MODELS/openwakeword"
    fetch "$VOSK_URL" "$CACHE/vosk-model-small-en-us-0.15.zip" "$VOSK_SHA256"
    if [ ! -f "$MODELS/vosk/.sha256" ] || [ "$(cat "$MODELS/vosk/.sha256")" != "$VOSK_SHA256" ]; then
        rm -rf "$MODELS/vosk" "$MODELS/vosk.tmp"
        mkdir "$MODELS/vosk.tmp"
        python3 -c "import sys, zipfile; zipfile.ZipFile(sys.argv[1]).extractall(sys.argv[2])" \
            "$CACHE/vosk-model-small-en-us-0.15.zip" "$MODELS/vosk.tmp"
        mv "$MODELS/vosk.tmp/vosk-model-small-en-us-0.15" "$MODELS/vosk"
        rmdir "$MODELS/vosk.tmp"
        echo "$VOSK_SHA256" > "$MODELS/vosk/.sha256"
    fi
    fetch "$PIPER_URL.onnx" "$MODELS/piper/en_GB-alan-medium.onnx" "$PIPER_SHA256"
    fetch "$PIPER_URL.onnx.json" "$MODELS/piper/en_GB-alan-medium.onnx.json" "$PIPER_JSON_SHA256"
    ln -sfn en_GB-alan-medium.onnx "$MODELS/piper/voice.onnx"
    ln -sfn en_GB-alan-medium.onnx.json "$MODELS/piper/voice.onnx.json"
    while IFS=: read -r f sum; do
        fetch "$OWW_URL/$f" "$MODELS/openwakeword/$f" "$sum"
    done <<<"$OWW_FILES"
    chmod -R a+rX "$MODELS"
    finish models
fi

# ---------------------------------------------------------------- ollama
if [ "$LLM_MODE" = off ]; then
    info "LLM=off: skipping the local AI model"
else
    if [ "$(cat /usr/local/lib/ollama/.version 2>/dev/null)" != "$OLLAMA_VERSION" ]; then rm -f "$DONE_DIR/ollama"; fi
    if [ "$(cat /usr/local/lib/ollama/.version 2>/dev/null)" = "$OLLAMA_VERSION" ] && [ -x /usr/local/bin/ollama ]; then
        mark_done ollama  # already installed (the image builder unpacks it directly)
    fi
    if step ollama "Installing Ollama $OLLAMA_VERSION (downloads 1.5 GB, keeps ~60 MB; 3-10 min)"; then
        TAR=$CACHE/ollama-linux-arm64.tar.zst
        fetch "https://github.com/ollama/ollama/releases/download/$OLLAMA_VERSION/ollama-linux-arm64.tar.zst" "$TAR" "$OLLAMA_SHA256"
        live systemctl stop ollama 2>/dev/null || true
        rm -rf /usr/local/lib/ollama
        # Same layout as Ollama's own installer (bin/ollama + lib/ollama under /usr/local).
        # The CUDA libraries (1.4 GB) are for NVIDIA boards; the Pi only needs the CPU ones.
        tar --zstd -xf "$TAR" -C /usr/local --no-same-owner \
            --exclude='lib/ollama/cuda_*' --exclude='lib/ollama/*jetpack*'
        echo "$OLLAMA_VERSION" > /usr/local/lib/ollama/.version
        rm -f "$TAR"  # 1.5 GB we no longer need
        /usr/local/bin/ollama --version || true
        finish ollama
    fi
fi

# ---------------------------------------------------------------- KUKSA databroker
# AGL's vehicle data hub. jarvis-obd publishes the car data to it as standard VSS
# signals; on this card it only runs with KUKSA=on (small: ~10 MB).
if [ "$(cat /usr/local/lib/kuksa/.version 2>/dev/null)" != "$KUKSA_VERSION" ]; then rm -f "$DONE_DIR/kuksa"; fi
if step kuksa "Installing the KUKSA databroker $KUKSA_VERSION (AGL's vehicle data hub)"; then
    TAR=$CACHE/databroker-arm64-$KUKSA_VERSION.tar.gz
    fetch "https://github.com/eclipse-kuksa/kuksa-databroker/releases/download/$KUKSA_VERSION/databroker-arm64-$KUKSA_VERSION.tar.gz" "$TAR" "$KUKSA_SHA256"
    rm -rf /usr/local/lib/kuksa && mkdir -p /usr/local/lib/kuksa /usr/share/vss
    tar -xzf "$TAR" -C /usr/local/lib/kuksa --no-same-owner
    ln -sf /usr/local/lib/kuksa/databroker /usr/local/bin/databroker
    fetch "$VSS_JSON_URL" /usr/share/vss/vss.json "$VSS_JSON_SHA256"
    chmod a+r /usr/share/vss/vss.json
    echo "$KUKSA_VERSION" > /usr/local/lib/kuksa/.version
    rm -f "$TAR"
    finish kuksa
fi

# ---------------------------------------------------------------- app
# Always re-installed (fast), so rerunning setup applies code and config changes.
c_step app "Installing Car Jarvis services and config"
# Copied as root-owned 644/755 files whatever they were on the computer they came from.
rm -rf "$APP/carjarvis" "$APP/web"
cp -r --no-preserve=mode,ownership,timestamps "$HERE/overlay/." /
chmod 755 /usr/local/sbin/jarvis-* /usr/local/bin/jarvis
# The updater runs from its own root-owned copy, so replacing the app code can't change it mid-update.
install -D -m 644 "$APP/carjarvis/release.py" /usr/local/lib/car-jarvis-release.py
live systemd-tmpfiles --create /etc/tmpfiles.d/car-jarvis.conf
# Keep the system log across reboots (journald.conf.d/car-jarvis.conf), so the
# end of a failed boot can still be read afterwards.
install -d -m 2755 -g systemd-journal /var/log/journal

# Live config for the services. Passwords that only setup needs stay out of it.
# Detected sound cards from an earlier run are kept unless the config names one.
OLD_MIC=$(sed -n 's/^MIC_DEVICE=//p' "$ETC/jarvis.conf" 2>/dev/null || true)
OLD_SPK=$(sed -n 's/^USB_SPEAKER=//p' "$ETC/jarvis.conf" 2>/dev/null || true)
{
    echo "# Car Jarvis live settings, written by setup.sh from car-jarvis.conf."
    echo "# Edit here and run 'jarvis restart' to apply."
    grep -E '^[[:space:]]*[A-Z0-9_]+[[:space:]]*=' "$HERE/car-jarvis.conf" |
        grep -vE '^[[:space:]]*(PI_PASSWORD|WIFI_PASSWORD|JELLYFIN_PASSWORD|HOTSPOT_PASSWORD|WIFI2_PASSWORD|WIFI3_PASSWORD|SAMBA_PASSWORD|MIC_DEVICE|USB_SPEAKER)[[:space:]]*='
    mic=$(cfg MIC_DEVICE auto); spk=$(cfg USB_SPEAKER auto)
    [ "$mic" = auto ] && [ -n "$OLD_MIC" ] && mic=$OLD_MIC
    [ "$spk" = auto ] && [ -n "$OLD_SPK" ] && spk=$OLD_SPK
    echo "MIC_DEVICE=$mic"
    echo "USB_SPEAKER=$spk"
} > "$ETC/jarvis.conf.new"
chown root:jarvis "$ETC/jarvis.conf.new"
chmod 640 "$ETC/jarvis.conf.new"
mv "$ETC/jarvis.conf.new" "$ETC/jarvis.conf"

if [ ! -s "$STATE/jellyfin.env" ] && [ -n "$(cfg JELLYFIN_PASSWORD)" ]; then
    (umask 077; printf 'JELLYFIN_USER=%q\nJELLYFIN_PASSWORD=%q\nCOUNTRY=%q\n' \
        "$(cfg JELLYFIN_USER jarvis)" "$(cfg JELLYFIN_PASSWORD)" "$(cfg WIFI_COUNTRY US)" > "$ETC/jellyfin-setup.env")
fi

# The web page may restart services and the assistant may shut the Pi down.
SUDO_UNITS=""
for u in $JARVIS_SERVICES jellyfin ollama bluetooth bluealsa avahi-daemon ssh smbd NetworkManager; do
    SUDO_UNITS+=", /usr/bin/systemctl restart $u"
done
printf '# Car Jarvis: what the jarvis service account may do as root.\njarvis ALL=(root) NOPASSWD: /usr/bin/systemctl poweroff, /usr/bin/systemctl reboot%s\n' \
    "$SUDO_UNITS" > /etc/sudoers.d/car-jarvis.new
chmod 440 /etc/sudoers.d/car-jarvis.new
visudo -cf /etc/sudoers.d/car-jarvis.new >/dev/null || die "generated sudoers file is invalid"
mv /etc/sudoers.d/car-jarvis.new /etc/sudoers.d/car-jarvis

if [ "$IMAGE" != 1 ]; then  # sound cards only exist on the running Pi
    modprobe snd-aloop id=Loopback pcm_substreams=2 2>/dev/null || modprobe snd-aloop || warn "couldn't load the ALSA loopback module (snd-aloop)"
    udevadm control --reload-rules || true
    /usr/local/sbin/jarvis-audio-setup --no-restart || warn "audio setup failed"
fi
info "installed to $APP"

# ---------------------------------------------------------------- system
c_step system "Hostname, time zone, headless boot, SSH"
if [ "$(cat /etc/hostname)" != "$PI_HOSTNAME" ]; then
    echo "$PI_HOSTNAME" > /etc/hostname
    live hostnamectl set-hostname "$PI_HOSTNAME"
    sed -i "s/^127\.0\.1\.1.*/127.0.1.1\t$PI_HOSTNAME/" /etc/hosts
    grep -q '^127\.0\.1\.1' /etc/hosts || printf '127.0.1.1\t%s\n' "$PI_HOSTNAME" >> /etc/hosts
    info "hostname is now $PI_HOSTNAME (reachable as $PI_HOSTNAME.local)"
fi
TZ_NAME=$(cfg TIMEZONE)
if [ -n "$TZ_NAME" ]; then
    if [ -f "/usr/share/zoneinfo/$TZ_NAME" ]; then
        ln -sfn "/usr/share/zoneinfo/$TZ_NAME" /etc/localtime
        echo "$TZ_NAME" > /etc/timezone
    else
        warn "unknown TIMEZONE $TZ_NAME"
    fi
fi
COUNTRY=$(cfg WIFI_COUNTRY)
if [ -n "$COUNTRY" ]; then
    # The kernel's Wi-Fi regulatory domain, read at boot (Wi-Fi stays blocked without it).
    sed -i "s/ cfg80211.ieee80211_regdom=[A-Z]*//; s/\$/ cfg80211.ieee80211_regdom=$COUNTRY/" /boot/firmware/cmdline.txt
    if [ "$IMAGE" != 1 ] && command -v raspi-config >/dev/null; then
        raspi-config nonint do_wifi_country "$COUNTRY" >/dev/null 2>&1 || warn "couldn't set Wi-Fi country"
    fi
fi
# A fresh Raspberry Pi OS card keeps the Wi-Fi radio switched off (rfkill, and
# NetworkManager's own "wireless enabled" switch) until its setup tools set
# the country. Switch both on for good.
install -d /var/lib/systemd/rfkill /var/lib/NetworkManager
for f in /var/lib/systemd/rfkill/*wlan*; do [ -e "$f" ] && echo 0 > "$f"; done
NMSTATE=/var/lib/NetworkManager/NetworkManager.state
[ -f "$NMSTATE" ] || printf '[main]\n' > "$NMSTATE"
for k in NetworkingEnabled WirelessEnabled; do
    if grep -q "^$k=" "$NMSTATE"; then sed -i "s/^$k=.*/$k=true/" "$NMSTATE"; else echo "$k=true" >> "$NMSTATE"; fi
done
live rfkill unblock wifi 2>/dev/null || true
live nmcli radio wifi on 2>/dev/null || true

systemctl enable ssh >/dev/null 2>&1 || true
if [ -x /usr/sbin/lightdm ] && [ "$(cfg DESKTOP yes)" != no ]; then
    # Desktop, logged in automatically as the login user.
    systemctl set-default graphical.target >/dev/null
    LDM=/etc/lightdm/lightdm.conf
    if grep -q '^\[Seat:\*\]' "$LDM"; then
        sed -i '/^\[Seat:\*\]/,/^\[/{/^#\{0,1\}autologin-user=/d}' "$LDM"
        sed -i "/^\[Seat:\*\]/a autologin-user=$LOGIN_USER" "$LDM"
    else
        printf '\n[Seat:*]\nautologin-user=%s\n' "$LOGIN_USER" >> "$LDM"
    fi
    # A virtual screen, so the desktop exists (and shows over VNC) with no monitor plugged in.
    RES=$(cfg SCREEN_RESOLUTION 1920x1080)
    sed -i "s/ video=HDMI-A-1:[^ ]*//; s/\$/ video=HDMI-A-1:${RES}@60D/" /boot/firmware/cmdline.txt
    # The voice services use the sound cards and Bluetooth audio directly. The
    # desktop's own sound server (PipeWire) would take them over, so it stays off.
    systemctl --global mask pipewire.socket pipewire.service wireplumber.service \
        pipewire-pulse.socket pipewire-pulse.service >/dev/null 2>&1 || true
    BOOTS="the desktop (graphical.target, automatic login as $LOGIN_USER, ${RES} virtual screen)"
    if [ "$(cfg VNC yes)" != no ]; then
        # Raspberry Pi's VNC server for its Wayland desktop; viewers log in with the Pi user's password.
        dpkg -s wayvnc >/dev/null 2>&1 || DEBIAN_FRONTEND=noninteractive apt-get install -y wayvnc
        if systemctl cat wayvnc.service >/dev/null 2>&1; then
            systemctl enable wayvnc.service >/dev/null 2>&1
        else
            SUDO_USER=$LOGIN_USER raspi-config nonint do_vnc 0 >/dev/null 2>&1 || warn "couldn't turn on VNC"
        fi
        live systemctl restart wayvnc 2>/dev/null || true
        BOOTS+=", VNC on port 5900"
    fi
else
    systemctl set-default multi-user.target >/dev/null
    BOOTS="the console (multi-user.target, no desktop)"
fi
info "boots to $BOOTS; SSH on; time zone $(cat /etc/timezone 2>/dev/null || echo unchanged)"

if [ -n "$(cfg SAMBA_PASSWORD)" ] && [ "$LOGIN_USER" != root ]; then
    if ! grep -q '^\[Media\]' /etc/samba/smb.conf; then
        cat >> /etc/samba/smb.conf <<EOF

[Media]
   comment = Car Jarvis media (Jellyfin picks up new files automatically)
   path = $MEDIA
   valid users = $LOGIN_USER
   read only = no
   force group = jellyfin
   create mask = 0664
   directory mask = 2775
EOF
    fi
    printf '%s\n%s\n' "$(cfg SAMBA_PASSWORD)" "$(cfg SAMBA_PASSWORD)" | smbpasswd -s -a "$LOGIN_USER" >/dev/null
    systemctl enable smbd >/dev/null 2>&1
    live systemctl restart smbd
    info "network share: \\\\$PI_HOSTNAME.local\\Media (user $LOGIN_USER)"
else
    systemctl disable smbd nmbd >/dev/null 2>&1 || true
    live systemctl stop smbd nmbd >/dev/null 2>&1 || true
fi

# ---------------------------------------------------------------- network
c_step network "Wi-Fi and fallback hotspot"
# Written as NetworkManager connection files, so this works in an image too.
# It doesn't touch the connection you're using right now.
NMDIR=/etc/NetworkManager/system-connections
install -d -m 700 "$NMDIR"
nm_escape() { printf '%s' "$1" | sed 's/\\/\\\\/g; s/;/\\;/g'; }
nm_uuid() {  # keeps a connection's ID across reruns
    sed -n 's/^uuid=//p' "$NMDIR/$1.nmconnection" 2>/dev/null | grep . || cat /proc/sys/kernel/random/uuid
}
write_wifi() {  # write_wifi NAME SSID PASSWORD PRIORITY [STATIC_IP[/PREFIX]]
    local f="$NMDIR/$1.nmconnection" uuid ip=${5:-} ipv4="method=auto"
    uuid=$(nm_uuid "$1")
    if [ -n "$ip" ]; then
        # A fixed address, e.g. for a tablet's hotspot where .local names don't resolve.
        [[ "$ip" == */* ]] || ip="$ip/24"
        local gw="${ip%.*}.1"
        ipv4=$(printf 'method=manual\naddress1=%s,%s\ndns=%s;1.1.1.1;' "$ip" "$gw" "$gw")
    fi
    cat > "$f.new" <<EOF
[connection]
id=$1
uuid=$uuid
type=wifi
interface-name=wlan0
autoconnect=true
autoconnect-priority=$4

[wifi]
mode=infrastructure
ssid=$(nm_escape "$2")

[wifi-security]
key-mgmt=wpa-psk
psk=$(nm_escape "$3")

[ipv4]
$ipv4

[ipv6]
method=auto
EOF
    chmod 600 "$f.new"; mv "$f.new" "$f"
}
uuid=$(nm_uuid jarvis-hotspot)
cat > "$NMDIR/jarvis-hotspot.nmconnection.new" <<EOF
[connection]
id=jarvis-hotspot
uuid=$uuid
type=wifi
interface-name=wlan0
autoconnect=false

[wifi]
mode=ap
ssid=$(nm_escape "$(cfg HOTSPOT_SSID Car-Jarvis)")
band=bg
channel=6

[wifi-security]
key-mgmt=wpa-psk
proto=rsn
pairwise=ccmp
group=ccmp
psk=$(nm_escape "$(cfg HOTSPOT_PASSWORD)")

[ipv4]
method=shared
address1=192.168.4.1/24

[ipv6]
method=disabled
EOF
chmod 600 "$NMDIR/jarvis-hotspot.nmconnection.new"
mv "$NMDIR/jarvis-hotspot.nmconnection.new" "$NMDIR/jarvis-hotspot.nmconnection"
info "hotspot: '$(cfg HOTSPOT_SSID Car-Jarvis)' at 192.168.4.1 (starts only when no saved Wi-Fi is in range)"
# Home Wi-Fi first, then the tablet's hotspot (WIFI3, in the car), then WIFI2.
for spec in "WIFI:jarvis-wifi:10" "WIFI3:jarvis-wifi3:8" "WIFI2:jarvis-wifi2:5"; do
    IFS=: read -r key con prio <<<"$spec"
    if [ -n "$(cfg "${key}_SSID")" ]; then
        write_wifi "$con" "$(cfg "${key}_SSID")" "$(cfg "${key}_PASSWORD")" "$prio" "$(cfg "${key}_STATIC_IP")"
        info "Wi-Fi saved: $(cfg "${key}_SSID")$( [ -n "$(cfg "${key}_STATIC_IP")" ] && echo " (fixed address $(cfg "${key}_STATIC_IP"))")"
    fi
done
live nmcli connection reload || true
[ "$IMAGE" = 1 ] || info "saved Wi-Fi: $(nmcli -t -f NAME,TYPE connection show | awk -F: '$2=="802-11-wireless"{print $1}' | paste -sd, -)"

# ---------------------------------------------------------------- services
c_step services "Enabling and starting services"
live systemctl daemon-reload
# Navigation: gpsd picks up the USB GPS when it's plugged in; the offline data goes here (install-nav-data.ps1).
dpkg -s gpsd >/dev/null 2>&1 || DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends gpsd
install -d -o jarvis -g jarvis /var/lib/car-jarvis/nav
cat > /etc/default/gpsd <<'EOF'
START_DAEMON="true"
USBAUTO="true"
DEVICES=""
GPSD_OPTIONS="-n"
EOF
ENABLE="$JARVIS_SERVICES gpsd.socket jarvis-ytdlp-update.timer jarvis-ready jarvis-bootdiag jellyfin avahi-daemon bluetooth bluealsa NetworkManager ssh"
[ "$LLM_MODE" != off ] && ENABLE+=" ollama"
if [ "$(cfg KUKSA auto | tr '[:upper:]' '[:lower:]')" = on ]; then
    ENABLE+=" kuksa-databroker"
else
    systemctl disable kuksa-databroker >/dev/null 2>&1 || true
    live systemctl stop kuksa-databroker >/dev/null 2>&1 || true
fi
if [ "$LLM_MODE" = off ]; then
    systemctl disable ollama >/dev/null 2>&1 || true
    live systemctl stop ollama >/dev/null 2>&1 || true
fi
# shellcheck disable=SC2086
systemctl enable $ENABLE jarvis-jellyfin-setup >/dev/null 2>&1 || warn "couldn't enable all of: $ENABLE"
live systemctl start gpsd.socket >/dev/null 2>&1 || true
if [ "$IMAGE" != 1 ]; then
    systemctl restart avahi-daemon bluealsa 2>/dev/null || true
    # shellcheck disable=SC2086
    systemctl restart $JARVIS_SERVICES || warn "some Car Jarvis services didn't start (the self-test below shows which)"
    [ "$LLM_MODE" != off ] && systemctl restart ollama
    [[ " $ENABLE " == *" kuksa-databroker "* ]] && systemctl restart kuksa-databroker
fi
info "enabled: $ENABLE"

# ---------------------------------------------------------------- local AI model
if [ "$LLM_MODE" != off ]; then
    if [ -f "$DONE_DIR/llm-model" ] && [ "$(cat "$DONE_DIR/llm-model.name" 2>/dev/null)" != "$LOCAL_LLM_MODEL" ]; then
        rm -f "$DONE_DIR/llm-model"
    fi
    # Ollama keeps each model's manifest at manifests/<registry>/<namespace>/<name>/<tag>.
    name=${LOCAL_LLM_MODEL%%:*} tag=${LOCAL_LLM_MODEL#*:}
    [ "$tag" = "$LOCAL_LLM_MODEL" ] && tag=latest
    [[ "$name" == */* ]] || name="library/$name"
    MANIFEST=/var/lib/ollama/models/manifests/registry.ollama.ai/$name/$tag
    if step llm-model "Downloading the local AI model $LOCAL_LLM_MODEL (~1 GB, 2-10 min)"; then
        if [ -f "$MANIFEST" ]; then
            info "already downloaded"
        elif [ "$IMAGE" = 1 ]; then
            die "the image builder should have downloaded $LOCAL_LLM_MODEL"
        else
            for _ in $(seq 1 30); do curl -fsS http://127.0.0.1:11434/ >/dev/null 2>&1 && break; sleep 1; done
            OLLAMA_HOST=127.0.0.1:11434 /usr/local/bin/ollama pull "$LOCAL_LLM_MODEL"
        fi
        echo "$LOCAL_LLM_MODEL" > "$DONE_DIR/llm-model.name"
        finish llm-model
    fi
fi

if [ "$IMAGE" = 1 ]; then
    # Jellyfin's account, library and API key are made by jarvis-jellyfin-setup at
    # first boot; sound cards are found by jarvis-audio-setup; jarvis-ready says
    # "ready" through the speaker once everything is up.
    echo
    echo "Car Jarvis is installed in the image. First boot finishes Jellyfin and audio setup."
    exit 0
fi

# ---------------------------------------------------------------- jellyfin setup
if step jellyfin-setup "Setting up Jellyfin (account, Music library, API key)"; then
    systemctl is-active -q jellyfin || systemctl start jellyfin
    if [ -s "$STATE/jellyfin.env" ] && [ ! -f "$ETC/jellyfin-setup.env" ]; then
        info "already set up"
    else
        COUNTRY=$(cfg WIFI_COUNTRY US) /usr/local/sbin/jarvis-jellyfin-setup ||
            die "Jellyfin setup failed. Check: journalctl -u jellyfin -n 50"
    fi
    finish jellyfin-setup
fi

# ---------------------------------------------------------------- audio detection + self-test
c_step audio "Detecting the USB mic and speaker"
list_usb() {  # $1 = p (playback) or c (capture); prints "card id|card name"
    local line re='^ *([0-9]+) \[([^] ]+) *\]: ([^ ]+) - (.*)$'
    while IFS= read -r line; do
        [[ "$line" =~ $re ]] || continue
        [ "${BASH_REMATCH[3]}" = USB-Audio ] || continue
        compgen -G "/proc/asound/card${BASH_REMATCH[1]}/pcm*$1" >/dev/null && echo "${BASH_REMATCH[2]}|${BASH_REMATCH[4]}"
    done < /proc/asound/cards
}
MICS=$(list_usb c); SPKS=$(list_usb p)
set_conf() {  # set_conf KEY VALUE in the live config
    sed -i "s|^$1=.*|$1=$2|" "$ETC/jarvis.conf"
}
if [ -n "$MICS" ]; then
    info "USB mics found:"; sed 's/^/      /' <<<"$MICS"
    if [ "$(cfg MIC_DEVICE auto)" = auto ]; then
        set_conf MIC_DEVICE "$(head -1 <<<"$MICS" | cut -d'|' -f1)"
        info "using mic: $(head -1 <<<"$MICS" | cut -d'|' -f2) (MIC_DEVICE=$(head -1 <<<"$MICS" | cut -d'|' -f1))"
    fi
else
    warn "No USB microphone found. Plug one in: it's picked up automatically (no reboot needed)."
fi
if [ -n "$SPKS" ]; then
    info "USB speakers / sound cards found:"; sed 's/^/      /' <<<"$SPKS"
    if [ "$(cfg USB_SPEAKER auto)" = auto ]; then
        # USB mics often show up as sound cards with an output too; prefer a card
        # that isn't the mic, and fall back to the mic's card (e.g. a speakerphone).
        pick=""
        while IFS= read -r s; do
            grep -qxF "${s%%|*}" <(cut -d'|' -f1 <<<"$MICS") || { pick=$s; break; }
        done <<<"$SPKS"
        pick=${pick:-$(head -1 <<<"$SPKS")}
        set_conf USB_SPEAKER "$(cut -d'|' -f1 <<<"$pick")"
        info "using speaker: $(cut -d'|' -f2 <<<"$pick") (USB_SPEAKER=$(cut -d'|' -f1 <<<"$pick"))"
    fi
else
    info "No USB speaker found (fine if you use Bluetooth: pair the car stereo from the status page)."
fi
/usr/local/sbin/jarvis-audio-setup --no-restart >/dev/null || true
systemctl restart jarvis-output jarvis-listen jarvis-tts

if [ "$NO_TEST" = 1 ]; then
    info "self-test skipped (--no-test)"
else
    c_step selftest "Checking services and testing audio"
    webcurl() { if [ -n "$(cfg WEB_PASSWORD)" ]; then curl -fsS -u "jarvis:$(cfg WEB_PASSWORD)" "$@"; else curl -fsS "$@"; fi; }
    sleep 5
    for _ in $(seq 1 40); do
        curl -fsS http://127.0.0.1:8092/health >/dev/null 2>&1 && webcurl http://127.0.0.1/api/status >/dev/null 2>&1 && break
        sleep 2
    done
    FAILED=""
    for s in $JARVIS_SERVICES jellyfin; do
        if systemctl is-active -q "$s"; then info "ok    $s"; else info "DOWN  $s"; FAILED+=" $s"; fi
    done
    if [ "$LLM_MODE" != off ]; then systemctl is-active -q ollama && info "ok    ollama" || { info "DOWN  ollama"; FAILED+=" ollama"; }; fi
    [ -z "$FAILED" ] || warn "Not running:$FAILED. See: journalctl -u <name> -n 50"

    REPLY_JSON=$(webcurl -H 'Content-Type: application/json' --data '{"text":"what time is it","speak":false}' \
        http://127.0.0.1/api/command 2>/dev/null || true)
    if [ "$(jq -r .intent <<<"$REPLY_JSON" 2>/dev/null)" = tell_time ]; then
        info "assistant: \"what time is it\" -> $(jq -r .reply <<<"$REPLY_JSON")"
    else
        warn "assistant didn't answer a test command: $REPLY_JSON"
    fi

    OUT=$(curl -fsS http://127.0.0.1:8093/state 2>/dev/null | jq -r .output 2>/dev/null || echo "unknown")
    info "speaker: playing a chime and a sentence on: $OUT"
    curl -fsS -H 'Content-Type: application/json' --data '{"kind":"test","wait":true}' http://127.0.0.1:8092/chime >/dev/null 2>&1 || true
    curl -fsS -H 'Content-Type: application/json' \
        --data '{"text":"Hello, I am Car Jarvis. If you can hear me, the speaker works.","wait":true}' \
        http://127.0.0.1:8092/speak >/dev/null 2>&1 || warn "the speech service didn't respond"
    if [ -n "$MICS" ]; then
        info "mic: recording 4 seconds - say something now, e.g. \"testing one two three\"..."
        MIC_JSON=$(webcurl -H 'Content-Type: application/json' --data '{"seconds":4,"playback":false}' \
            http://127.0.0.1/api/mic-test 2>/dev/null || true)
        if [ -n "$MIC_JSON" ]; then
            info "mic: peak $(jq -r .peak_db <<<"$MIC_JSON") dB, average $(jq -r .rms_db <<<"$MIC_JSON") dB -> $(jq -r .verdict <<<"$MIC_JSON")"
            info "mic: heard \"$(jq -r '.text // ""' <<<"$MIC_JSON")\""
        else
            warn "mic test failed; see journalctl -u jarvis-web -n 30"
        fi
    fi
fi

# ---------------------------------------------------------------- summary
IP=$(hostname -I | awk '{print $1}')
cat <<EOF

$(printf '\033[1;32m')Car Jarvis is set up.$(printf '\033[0m')

  Status and test page:  http://$PI_HOSTNAME.local/          (or http://$IP/)
  Jellyfin:              http://$PI_HOSTNAME.local:8096/     user $(cfg JELLYFIN_USER jarvis)
  Put music in:          $MEDIA/music   (scp, or the Media network share if enabled)
  SSH:                   ssh $LOGIN_USER@$PI_HOSTNAME.local
  In the car:            Wi-Fi "$(cfg HOTSPOT_SSID Car-Jarvis)", then http://192.168.4.1/

  Say "Hey Jarvis" ... "what time is it". Command line: jarvis status | jarvis ask "..." | jarvis logs
  Log of this setup: $LOG

Reboot once to check that everything comes back by itself:  sudo reboot
EOF
