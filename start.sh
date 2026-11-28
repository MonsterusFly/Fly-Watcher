#!/bin/sh
set -eu
export XDG_RUNTIME_DIR=/tmp/fw-runtime
mkdir -p "$XDG_RUNTIME_DIR"
chmod 700 "$XDG_RUNTIME_DIR"
pulseaudio --start --exit-idle-time=-1 --log-target=stderr
pactl info
exec uvicorn app:app --host 0.0.0.0 --port 8790
