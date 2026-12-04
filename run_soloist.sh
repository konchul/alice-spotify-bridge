#!/bin/bash
export HOME="${HOME:-/root}"
export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:${PATH:-}"

# Find binaries
SOLOIST_BIN="$(command -v soloist 2>/dev/null || echo "/usr/local/bin/soloist")"
PYTHON_BIN="$(command -v python3 2>/dev/null || echo "/usr/bin/python3")"

# Find configuration file
CONFIG_FILE="${CONFIG_PATH:-}"
if [ -z "$CONFIG_FILE" ]; then
    for c in "./config.json" "/root/config.json" "/mnt/usb/config.json" "/etc/alice-spotify-bridge/config.json"; do
        if [ -f "$c" ]; then
            CONFIG_FILE="$c"
            break
        fi
    done
fi

DATA_DIR="${SOLOIST_DATA:-/root/soloist_data}"
[ ! -d "$DATA_DIR" ] && [ -d "./soloist_data" ] && DATA_DIR="./soloist_data"

CACHE_DIR="${SOLOIST_CACHE:-/root/soloist_cache}"
[ ! -d "$CACHE_DIR" ] && [ -d "./soloist_cache" ] && CACHE_DIR="./soloist_cache"

mkdir -p "$DATA_DIR" "$CACHE_DIR"

NAME="Alice 27"
KEY=""

if [ -n "$CONFIG_FILE" ] && [ -f "$CONFIG_FILE" ]; then
    NAME=$("$PYTHON_BIN" -c "import json; print(json.load(open('$CONFIG_FILE')).get('spotify', {}).get('device_name', 'Alice 27'))" 2>/dev/null || echo "Alice 27")
    KEY=$("$PYTHON_BIN" -c "import json; print(json.load(open('$CONFIG_FILE')).get('spotify', {}).get('api_key', ''))" 2>/dev/null || echo "")
fi

if [ -z "$KEY" ]; then
    echo "❌ Ошибка: Spotify Developer API ключ не найден в config.json!" >&2
    echo "Запустите мастер настройки: python3 setup.py" >&2
    exit 1
fi

# --- PulseAudio environment for Soloist / ALSA pulse plugin ---
UID_NUM="$(id -u 2>/dev/null || echo 0)"
if [ -z "${XDG_RUNTIME_DIR:-}" ] && [ -d "/run/user/$UID_NUM" ]; then
    export XDG_RUNTIME_DIR="/run/user/$UID_NUM"
fi
if [ -z "${PULSE_SERVER:-}" ]; then
    for sock in "${XDG_RUNTIME_DIR:-}/pulse/native" "/run/user/$UID_NUM/pulse/native" /run/pulse/native /var/run/pulse/native /tmp/pulse-*/native; do
        if [ -n "$sock" ] && [ -S "$sock" ]; then
            export PULSE_SERVER="unix:$sock"
            break
        fi
    done
fi

# --- Soloist audio output ---
# Soloist uses ALSA PCM name from APULSE_PLAYBACK_DEVICE. Prefer the ALSA
# PulseAudio plugin so audio lands in auto_null and can be captured by bridge.
PULSE_PLUGIN=""
for p in /usr/lib/*/alsa-lib/libasound_module_pcm_pulse.so /usr/lib/alsa-lib/libasound_module_pcm_pulse.so; do
    if [ -f "$p" ]; then
        PULSE_PLUGIN="$p"
        break
    fi
done

if [ -z "${APULSE_PLAYBACK_DEVICE:-}" ]; then
    if [ -n "$PULSE_PLUGIN" ]; then
        APULSE_PLAYBACK_DEVICE="pulse"
        : "${APULSE_EXTERNAL_VOLUME:=0}"
    else
        CARD_NAME=$(awk -F'[][]' '/\[/{gsub(/[[:space:]]/, "", $2); if ($2 != "") {print $2; exit}}' /proc/asound/cards 2>/dev/null || true)
        if [ -n "$CARD_NAME" ]; then
            APULSE_PLAYBACK_DEVICE="sysdefault:CARD=$CARD_NAME"
        else
            APULSE_PLAYBACK_DEVICE="plug:default"
        fi
        : "${APULSE_EXTERNAL_VOLUME:=1}"
        echo "⚠️  ALSA PulseAudio plugin not found (install libasound2-plugins); using $APULSE_PLAYBACK_DEVICE" >&2
    fi
fi
export APULSE_PLAYBACK_DEVICE APULSE_EXTERNAL_VOLUME
export APULSE_DIAG="${APULSE_DIAG:-0}"
export APULSE_YIELD_PATH="${APULSE_YIELD_PATH:-/tmp/soloist.yield}"

echo "Soloist audio: device=$APULSE_PLAYBACK_DEVICE external_volume=$APULSE_EXTERNAL_VOLUME pulse_server=${PULSE_SERVER:-<default>}" >&2

exec "$SOLOIST_BIN" -n "$NAME" -k "$KEY" -D "$DATA_DIR" -C "$CACHE_DIR" -w 127.0.0.1:9090 -v
