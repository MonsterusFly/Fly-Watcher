#!/bin/sh
set -eu
export XDG_RUNTIME_DIR=/tmp/fw-runtime
mkdir -p "$XDG_RUNTIME_DIR"
chmod 700 "$XDG_RUNTIME_DIR"
# PULSE_SERVER must not be set while starting the local daemon.
unset PULSE_SERVER
if pulseaudio --start --exit-idle-time=-1 --log-target=stderr; then
    export PULSE_SERVER=unix:/tmp/fw-runtime/pulse/native
    if ! pactl info; then
        echo "WARNING: explicit PulseAudio socket unavailable; trying default discovery" >&2
        unset PULSE_SERVER
        pactl info || true
    fi
else
    echo "WARNING: PulseAudio startup failed; starting web service anyway" >&2
fi
exec uvicorn app:app --host "${FW_BIND_HOST:-0.0.0.0}" --port 8790 --proxy-headers --forwarded-allow-ips=127.0.0.1 --ws-max-size 16384
