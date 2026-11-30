#!/bin/sh
set -eu
export HOME=/home/watcher
export XDG_RUNTIME_DIR=/tmp/fw-runtime
export PULSE_RUNTIME_PATH="$XDG_RUNTIME_DIR/pulse"
export PULSE_SERVER="unix:$PULSE_RUNTIME_PATH/native"
mkdir -p "$PULSE_RUNTIME_PATH"
chmod 700 "$XDG_RUNTIME_DIR" "$PULSE_RUNTIME_PATH"
if ! test -w "${DATA_DIR:-/data}" || ! test -x "${DATA_DIR:-/data}" || { test -e "${DATA_DIR:-/data}/rooms.db" && ! test -w "${DATA_DIR:-/data}/rooms.db"; }; then
    echo "ERROR: /data and rooms.db must be writable by UID 10001. Stop the container and run unraid/prepare-appdata.sh on its host data directory." >&2
    exit 1
fi
# Keep the advisory lock open for the lifetime of the application.
exec 9>>"${DATA_DIR:-/data}/.fly-watcher.lock"
if ! flock -n 9; then
    echo "ERROR: another Fly Watcher instance owns this appdata directory" >&2
    exit 1
fi
python /app/recovery.py
if ! pactl info >/dev/null 2>&1; then
    rm -f "$PULSE_RUNTIME_PATH/native" "$PULSE_RUNTIME_PATH/pid"
    env -u PULSE_SERVER pulseaudio --daemonize=no --use-pid-file=no --exit-idle-time=-1 --log-target=stderr -n \
        -L "module-native-protocol-unix socket=$PULSE_RUNTIME_PATH/native auth-anonymous=1" \
        -L "module-null-sink sink_name=fw_default rate=48000 channels=2" &
    pulse_pid=$!
    i=0
    until pactl info >/dev/null 2>&1; do
        if ! kill -0 "$pulse_pid" 2>/dev/null || [ "$i" -ge 50 ]; then
            echo "ERROR: private PulseAudio service failed to become ready" >&2
            kill "$pulse_pid" 2>/dev/null || true
            exit 1
        fi
        i=$((i+1))
        sleep .2
    done
fi
pactl info
exec uvicorn app:app --host "${FW_BIND_HOST:-0.0.0.0}" --port "${FW_WEB_PORT:-8790}" --proxy-headers --forwarded-allow-ips=127.0.0.1 --ws-max-size 16384
