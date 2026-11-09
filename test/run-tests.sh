#!/bin/bash
# Laptop test of the Car Jarvis voice pipeline (x86 Docker, no Pi needed):
#   bash test/run-tests.sh
# Downloads the same pinned models as setup.sh (~110 MB, once, kept in a Docker volume).
set -euo pipefail
HERE=$(cd "$(dirname "$0")/.." && pwd)
# Model downloads are cached in the Docker volume car-jarvis-test-cache.
MSYS_NO_PATHCONV=1 docker run --rm --name car-jarvis-test \
    -v "$HERE:/src:ro" -v car-jarvis-test-cache:/cache \
    python:3.13-slim bash -c '
set -e
apt-get -qq update >/dev/null && apt-get -qq install -y curl unzip >/dev/null
pip install -q --root-user-action=ignore --cache-dir /cache/pip numpy==2.5.4 onnxruntime==1.31.1 piper-tts==1.8.0 vosk==0.3.45 kuksa-client==0.6.0 dbus-fast==5.2.0
eval "$(sed -n "/^OLLAMA_VERSION=/,/^STEPS=/p" /src/setup.sh | grep -v "^STEPS")"
get() { [ -f "$2" ] && echo "$3  $2" | sha256sum -c --status || curl -fsSL -o "$2" "$1"; echo "$3  $2" | sha256sum -c --quiet; }
get "$VOSK_URL" /cache/vosk.zip "$VOSK_SHA256"
get "$PIPER_URL.onnx" /cache/voice.onnx "$PIPER_SHA256"
get "$PIPER_URL.onnx.json" /cache/voice.onnx.json "$PIPER_JSON_SHA256"
mkdir -p /models/piper /models/openwakeword
while IFS=: read -r f sum; do get "$OWW_URL/$f" "/cache/$f" "$sum"; cp "/cache/$f" /models/openwakeword/; done <<<"$OWW_FILES"
unzip -q /cache/vosk.zip -d /tmp/v && mv /tmp/v/vosk-model-small-en-us-0.15 /models/vosk
cp /cache/voice.onnx /cache/voice.onnx.json /models/piper/
# A real KUKSA databroker (same version as AGL unagi) for the car data publishing test.
get "https://github.com/eclipse-kuksa/kuksa-databroker/releases/download/$KUKSA_VERSION/databroker-amd64-$KUKSA_VERSION.tar.gz"     /cache/databroker.tar.gz 6dc0f2af1b6db0b4d9f288b583495873d9399666211a7f57518978a9f0efcba8
get "$VSS_JSON_URL" /cache/vss.json "$VSS_JSON_SHA256"
mkdir -p /opt/kuksa && tar xzf /cache/databroker.tar.gz -C /opt/kuksa
/opt/kuksa/databroker --vss /cache/vss.json --insecure >/tmp/databroker.log 2>&1 &
mkdir -p /tmp/run /tmp/state /tmp/fake
printf "WEB_PORT=8080\nLLM=off\nKUKSA=on\n" > /tmp/jarvis.conf
export APP=/src/overlay/opt/car-jarvis JARVIS_MODELS=/models JARVIS_RUN=/tmp/run JARVIS_STATE=/tmp/state \
       JARVIS_CONF=/tmp/jarvis.conf JARVIS_FAKE_AUDIO=/tmp/fake PYTHONDONTWRITEBYTECODE=1
python /src/test/test_pipeline.py && python /src/test/test_car.py
# The unit tests: commands, memory, YouTube, dashboard, audio output, music library, headlights,
# HTTP request checks and the updater.
for t in commands memory youtube experience web_experience audio_output music_library headlights http_security; do
    echo "== test_$t"; JARVIS_CONF=/tmp/none.conf python /src/test/test_$t.py
done'
