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
pip install -q --root-user-action=ignore --cache-dir /cache/pip numpy==2.5.4 onnxruntime==1.31.1 piper-tts==1.8.0 vosk==0.3.45
eval "$(sed -n "/^OLLAMA_VERSION=/,/^STEPS=/p" /src/setup.sh | grep -v "^STEPS")"
get() { [ -f "$2" ] && echo "$3  $2" | sha256sum -c --status || curl -fsSL -o "$2" "$1"; echo "$3  $2" | sha256sum -c --quiet; }
get "$VOSK_URL" /cache/vosk.zip "$VOSK_SHA256"
get "$PIPER_URL.onnx" /cache/voice.onnx "$PIPER_SHA256"
get "$PIPER_URL.onnx.json" /cache/voice.onnx.json "$PIPER_JSON_SHA256"
mkdir -p /models/piper /models/openwakeword
while IFS=: read -r f sum; do get "$OWW_URL/$f" "/cache/$f" "$sum"; cp "/cache/$f" /models/openwakeword/; done <<<"$OWW_FILES"
unzip -q /cache/vosk.zip -d /tmp/v && mv /tmp/v/vosk-model-small-en-us-0.15 /models/vosk
cp /cache/voice.onnx /cache/voice.onnx.json /models/piper/
mkdir -p /tmp/run /tmp/state /tmp/fake
printf "WEB_PORT=8080\nLLM=off\n" > /tmp/jarvis.conf
export APP=/src/overlay/opt/car-jarvis JARVIS_MODELS=/models JARVIS_RUN=/tmp/run JARVIS_STATE=/tmp/state \
       JARVIS_CONF=/tmp/jarvis.conf JARVIS_FAKE_AUDIO=/tmp/fake PYTHONDONTWRITEBYTECODE=1
python /src/test/test_pipeline.py && python /src/test/test_car.py'
