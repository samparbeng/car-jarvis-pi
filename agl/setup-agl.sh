#!/bin/bash
# Installs Car Jarvis into an AGL (Automotive Grade Linux) root file system.
# The AGL counterpart of setup.sh: same app, models, settings and services,
# with AGL's own pieces where AGL has them (connman for Wi-Fi, PipeWire for
# sound, AGL's KUKSA databroker for car data). Run by agl/customize-image.sh
# inside the image (chroot), from a copy of this project; not on a live Pi.
set -Eeuo pipefail
trap 'printf "\n\033[1;31mERROR: setup-agl.sh stopped at line %s: %s\033[0m\n" "$LINENO" "$BASH_COMMAND" >&2' ERR

HERE=$(cd "$(dirname "$0")/.." && pwd)
DL=$HERE/downloads
APP=/opt/car-jarvis
MODELS=$APP/models
STATE=/var/lib/car-jarvis
ETC=/etc/car-jarvis
MEDIA=/srv/media
JELLYFIN_VERSION=12.4
JELLYFIN_SHA256=df3fb741e5be00810861ea1035bd282f0afff228fcc62812e898e6489676768a
JELLYFIN_FFMPEG=jellyfin-ffmpeg_8.1.3-1_portable_linuxarm64-gpl.tar.xz
JELLYFIN_FFMPEG_SHA256=7bc8e8d0986f7f4693f63e9728570f671f07b6e21c05d5465dd7ce461d1631dc
# Car Jarvis services that run on AGL. Not here: jarvis-network (NetworkManager;
# AGL uses connman), jarvis-bluetooth (bluez-alsa), jarvis-bootdiag, and our own
# kuksa-databroker (AGL has one).
SERVICES="jarvis-audio-setup jarvis-output jarvis-player jarvis-tts jarvis-stt jarvis-brain jarvis-listen jarvis-web jarvis-obd jarvis-power jarvis-ready"

step() { printf '\n\033[1;36m==> %s\033[0m\n' "$*"; }
info() { printf '    %s\n' "$*"; }
die() { printf '\n\033[1;31mERROR: %s\033[0m\n' "$*" >&2; exit 1; }

# ---------------------------------------------------------------- config
while IFS= read -r line || [ -n "$line" ]; do
    line=${line%$'\r'}
    [[ "$line" =~ ^[[:space:]]*([A-Z0-9_]+)[[:space:]]*=(.*)$ ]] || continue
    key=${BASH_REMATCH[1]} val=${BASH_REMATCH[2]}
    val="${val#"${val%%[![:space:]]*}"}"; val="${val%"${val##*[![:space:]]}"}"
    if [[ "$val" =~ ^\"(.*)\"$ || "$val" =~ ^\'(.*)\'$ ]]; then val=${BASH_REMATCH[1]}; fi
    printf -v "CFG_$key" '%s' "$val"
done < "$HERE/car-jarvis.conf"
cfg() { local v="CFG_$1"; printf '%s' "${!v:-${2:-}}"; }

PI_USER=$(cfg PI_USER)
HOST=$(cfg AGL_HOSTNAME "$(cfg PI_HOSTNAME car-jarvis)-agl")
LLM_MODE=$(cfg LLM auto)
eval "$(sed -n '/^OLLAMA_VERSION=/,/^STEPS=/p' "$HERE/setup.sh" | grep -v '^STEPS=')"
[ "$(uname -m)" = aarch64 ] || die "run this inside the AGL image (aarch64)"
grep -qi 'automotive grade linux\|^ID=agl' /etc/os-release || die "this isn't an AGL root file system"

# ---------------------------------------------------------------- users
step "Users and folders"
for g in audio video bluetooth systemd-journal input; do getent group "$g" >/dev/null || groupadd -r "$g"; done
getent group jarvis >/dev/null || groupadd -r jarvis
id jarvis >/dev/null 2>&1 || useradd -r -g jarvis -d "$STATE" -s /sbin/nologin jarvis
usermod -aG audio,bluetooth,video,systemd-journal jarvis
# PipeWire: AGL runs one system-wide instance; its socket's group lets the voice services use it.
PW_GROUP=$(sed -n 's/^SocketGroup=//p' /usr/lib/systemd/system/pipewire.socket 2>/dev/null | head -1)
[ -n "$PW_GROUP" ] && getent group "$PW_GROUP" >/dev/null && usermod -aG "$PW_GROUP" jarvis
for u in ollama jellyfin; do
    getent group "$u" >/dev/null || groupadd -r "$u"
    id "$u" >/dev/null 2>&1 || useradd -r -g "$u" -d "/var/lib/$u" -s /sbin/nologin "$u"
done
usermod -aG video jellyfin
# Your login (with sudo); AGL's own root login with no password is switched off.
getent group wheel >/dev/null || groupadd -r wheel
id "$PI_USER" >/dev/null 2>&1 || useradd -m -s /bin/bash "$PI_USER"
usermod -p "${PI_PASSWORD_HASH:?customize-image.sh passes the password hash}" -aG wheel,audio,video,bluetooth,jarvis,jellyfin "$PI_USER"
echo '%wheel ALL=(ALL:ALL) ALL' > /etc/sudoers.d/10-wheel && chmod 440 /etc/sudoers.d/10-wheel
passwd -l root >/dev/null
HOME_DIR=$(getent passwd "$PI_USER" | cut -d: -f6)
if [ -n "$(cfg SSH_PUBLIC_KEY)" ]; then
    install -d -m 700 -o "$PI_USER" -g "$PI_USER" "$HOME_DIR/.ssh"
    printf '%s\n' "$(cfg SSH_PUBLIC_KEY)" > "$HOME_DIR/.ssh/authorized_keys"
    chmod 600 "$HOME_DIR/.ssh/authorized_keys" && chown "$PI_USER:$PI_USER" "$HOME_DIR/.ssh/authorized_keys"
fi
SSHD=/etc/ssh/sshd_config
sed -i '/^# Car Jarvis/,$d' "$SSHD"
printf '# Car Jarvis: log in as %s (password or key); no root or empty-password logins.\nPermitRootLogin no\nPermitEmptyPasswords no\nPasswordAuthentication yes\n' "$PI_USER" >> "$SSHD"
install -d -o jarvis -g jarvis -m 750 "$STATE"
install -d -o ollama -g ollama -m 750 /var/lib/ollama
install -d -o jellyfin -g jellyfin -m 750 /var/lib/jellyfin /var/cache/jellyfin /var/log/jellyfin /etc/jellyfin
install -d -m 755 "$APP" "$MODELS"
install -d -m 750 -g jarvis "$ETC"
install -d -m 2775 -o "$PI_USER" -g jellyfin "$MEDIA" "$MEDIA/music"

# ---------------------------------------------------------------- python
step "Python voice libraries (AGL's Python $(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])'))"
python3 -m venv "$APP/venv"
"$APP/venv/bin/pip" install --disable-pip-version-check -q --upgrade pip
"$APP/venv/bin/pip" install --disable-pip-version-check -q --require-hashes -r "$HERE/agl/requirements-agl.txt"
"$APP/venv/bin/python" -c "import numpy, onnxruntime, vosk, piper, kuksa_client, bleak; print('    numpy', numpy.__version__, '/ onnxruntime', onnxruntime.__version__)"

# ---------------------------------------------------------------- models
step "Voice models"
install -d "$MODELS/piper" "$MODELS/openwakeword"
rm -rf "$MODELS/vosk" /tmp/vosk
python3 -c "import sys, zipfile; zipfile.ZipFile(sys.argv[1]).extractall(sys.argv[2])" "$DL/vosk-model-small-en-us-0.15.zip" /tmp/vosk
mv /tmp/vosk/vosk-model-small-en-us-0.15 "$MODELS/vosk" && rm -rf /tmp/vosk
echo "$VOSK_SHA256" > "$MODELS/vosk/.sha256"
cp "$DL/en_GB-alan-medium.onnx" "$DL/en_GB-alan-medium.onnx.json" "$MODELS/piper/"
ln -sfn en_GB-alan-medium.onnx "$MODELS/piper/voice.onnx"
ln -sfn en_GB-alan-medium.onnx.json "$MODELS/piper/voice.onnx.json"
while IFS=: read -r f _; do cp "$DL/$f" "$MODELS/openwakeword/"; done <<<"$OWW_FILES"
chmod -R a+rX "$MODELS"

# ---------------------------------------------------------------- Jellyfin
step "Jellyfin $JELLYFIN_VERSION"
for f in "jellyfin_$JELLYFIN_VERSION-arm64.tar.xz:$JELLYFIN_SHA256" "$JELLYFIN_FFMPEG:$JELLYFIN_FFMPEG_SHA256"; do
    echo "${f#*:}  $DL/${f%%:*}" | sha256sum -c --quiet || die "${f%%:*}: checksum doesn't match"
done
rm -rf /opt/jellyfin /opt/jellyfin-ffmpeg && mkdir -p /opt/jellyfin-ffmpeg
tar -xJf "$DL/jellyfin_$JELLYFIN_VERSION-arm64.tar.xz" -C /opt --no-same-owner
tar -xJf "$DL/$JELLYFIN_FFMPEG" -C /opt/jellyfin-ffmpeg --no-same-owner
cat > /etc/systemd/system/jellyfin.service <<EOF
[Unit]
Description=Jellyfin media server (Car Jarvis music library)
After=network-online.target

[Service]
User=jellyfin
Group=jellyfin
Environment=JELLYFIN_DATA_DIR=/var/lib/jellyfin JELLYFIN_CONFIG_DIR=/etc/jellyfin JELLYFIN_LOG_DIR=/var/log/jellyfin
Environment=JELLYFIN_CACHE_DIR=/var/cache/jellyfin JELLYFIN_WEB_DIR=/opt/jellyfin/jellyfin-web
Environment=JELLYFIN_FFMPEG=/opt/jellyfin-ffmpeg/ffmpeg DOTNET_SYSTEM_GLOBALIZATION_INVARIANT=0
ExecStart=/opt/jellyfin/jellyfin
Restart=on-failure
TimeoutSec=60

[Install]
WantedBy=multi-user.target
EOF

# ---------------------------------------------------------------- Ollama (unpacked by customize-image.sh)
if [ "$LLM_MODE" != off ]; then
    [ -x /usr/local/bin/ollama ] || die "Ollama wasn't unpacked into the image"
    chown -R ollama:ollama /var/lib/ollama
fi

# ---------------------------------------------------------------- app
step "Car Jarvis services and settings"
rm -rf "$APP/carjarvis" "$APP/web"
cp -r --no-preserve=mode,ownership,timestamps "$HERE/overlay/." /
rm -f /etc/systemd/system/kuksa-databroker.service           # AGL's own databroker stays in charge
rm -rf /etc/systemd/system/bluealsa.service.d
chmod 755 /usr/local/sbin/jarvis-* /usr/local/bin/jarvis
# AGL-specific service settings (PipeWire socket, no bluez-alsa).
for s in jarvis-output jarvis-player jarvis-listen jarvis-tts; do
    install -d "/etc/systemd/system/$s.service.d"
    printf '[Unit]\nWants=\nAfter=jarvis-audio-setup.service pipewire.socket\n[Service]\nEnvironment=PIPEWIRE_RUNTIME_DIR=/run/pipewire\n%s\n' \
        "${PW_GROUP:+SupplementaryGroups=$PW_GROUP}" > "/etc/systemd/system/$s.service.d/agl.conf"
done
install -d -m 2755 -g systemd-journal /var/log/journal

{
    echo "# Car Jarvis live settings (AGL card), written by setup-agl.sh from car-jarvis.conf."
    echo "# Edit here and run 'jarvis restart' to apply."
    grep -E '^[[:space:]]*[A-Z0-9_]+[[:space:]]*=' "$HERE/car-jarvis.conf" |
        grep -vE '^[[:space:]]*(PI_PASSWORD|WIFI_PASSWORD|JELLYFIN_PASSWORD|HOTSPOT_PASSWORD|WIFI2_PASSWORD|WIFI3_PASSWORD|SAMBA_PASSWORD|AUDIO_OUTPUT|KUKSA[A-Z_]*)[[:space:]]*='
    echo
    echo "# ---- AGL ----"
    echo "# Sound goes through AGL's PipeWire, which picks the speaker (HDMI, USB, Bluetooth)."
    echo "AUDIO_OUTPUT=alsa:pipewire"
    echo "# Car data is published to AGL's KUKSA databroker, so the home screen gauges show it."
    echo "KUKSA=on"
    echo "KUKSA_ADDRESS=127.0.0.1:55555"
    echo "KUKSA_TLS_CA=/etc/kuksa-val/CA.pem"
    echo "KUKSA_TLS_NAME=localhost"
    echo "KUKSA_TOKEN=$ETC/kuksa-provider.token"
} > "$ETC/jarvis.conf"
chown root:jarvis "$ETC/jarvis.conf" && chmod 640 "$ETC/jarvis.conf"
# AGL's demo token that may "provide" (publish) vehicle signals, as its CAN provider uses.
install -m 640 -g jarvis "$HERE/agl/files/kuksa-provider.token" "$ETC/kuksa-provider.token"
[ -f /etc/kuksa-val/CA.pem ] || info "WARNING: /etc/kuksa-val/CA.pem missing; car data won't reach the home screen"

if [ -n "$(cfg JELLYFIN_PASSWORD)" ]; then
    (umask 077; printf 'JELLYFIN_USER=%q\nJELLYFIN_PASSWORD=%q\nCOUNTRY=%q\n' \
        "$(cfg JELLYFIN_USER jarvis)" "$(cfg JELLYFIN_PASSWORD)" "$(cfg WIFI_COUNTRY US)" > "$ETC/jellyfin-setup.env")
fi

SUDO_UNITS=""
for u in $SERVICES jellyfin ollama bluetooth avahi-daemon sshd connman kuksa-databroker; do SUDO_UNITS+=", /usr/bin/systemctl restart $u"; done
printf '# Car Jarvis: what the jarvis service account may do as root.\njarvis ALL=(root) NOPASSWD: /usr/bin/systemctl poweroff, /usr/bin/systemctl reboot%s\n' \
    "$SUDO_UNITS" > /etc/sudoers.d/car-jarvis
chmod 440 /etc/sudoers.d/car-jarvis

# ---------------------------------------------------------------- system
step "Hostname, time zone, Wi-Fi (connman)"
echo "$HOST" > /etc/hostname
sed -i '/car-jarvis host/d' /etc/hosts; printf '127.0.1.1\t%s\t# car-jarvis host\n' "$HOST" >> /etc/hosts
TZ_NAME=$(cfg TIMEZONE)
[ -n "$TZ_NAME" ] && [ -f "/usr/share/zoneinfo/$TZ_NAME" ] && ln -sfn "/usr/share/zoneinfo/$TZ_NAME" /etc/localtime

# connman reads provisioning files from /var/lib/connman and joins these networks itself.
CM=/var/lib/connman
install -d -m 700 "$CM"
{
    echo "[global]"
    echo "Name = Car Jarvis"
    echo "Description = Wi-Fi networks from car-jarvis.conf"
    for n in WIFI WIFI2 WIFI3; do
        ssid=$(cfg "${n}_SSID"); [ -n "$ssid" ] || continue
        echo
        echo "[service_${n,,}]"
        echo "Type = wifi"
        echo "Name = $ssid"
        echo "Passphrase = $(cfg "${n}_PASSWORD")"
        ip=$(cfg "${n}_STATIC_IP")
        if [ -n "$ip" ]; then
            ip=${ip%/*}
            echo "IPv4 = $ip/255.255.255.0/${ip%.*}.1"
            echo "Nameservers = ${ip%.*}.1,1.1.1.1"
        fi
    done
} > "$CM/car-jarvis.config"
chmod 600 "$CM/car-jarvis.config"
# Wi-Fi switched on (connman keeps it off on a fresh AGL card until told).
if [ -f "$CM/settings" ] && grep -q '^\[WiFi\]' "$CM/settings"; then
    sed -i '/^\[WiFi\]/,/^\[/{s/^Enable=.*/Enable=true/}' "$CM/settings"
else
    printf '\n[WiFi]\nEnable=true\nTethering=false\n' >> "$CM/settings"
fi
info "Wi-Fi: $(for n in WIFI WIFI2 WIFI3; do cfg "${n}_SSID"; echo -n ' '; done)"

# ---------------------------------------------------------------- services
step "Enabling services"
ENABLE="$SERVICES jarvis-jellyfin-setup jellyfin avahi-daemon"
[ "$LLM_MODE" != off ] && ENABLE+=" ollama"
# shellcheck disable=SC2086
systemctl enable $ENABLE >/dev/null 2>&1 || info "WARNING: couldn't enable all of: $ENABLE"
systemctl enable sshd.socket >/dev/null 2>&1 || systemctl enable sshd >/dev/null 2>&1 || true
info "enabled: $ENABLE"
