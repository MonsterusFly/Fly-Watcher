FROM python:3.12-slim-trixie
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends chromium firefox-esr xvfb x11-utils x11-xserver-utils dbus-x11 xdotool ffmpeg openbox fonts-liberation ca-certificates pulseaudio pulseaudio-utils build-essential pkg-config libavdevice-dev libavcodec-dev libavformat-dev libavutil-dev libavfilter-dev libswscale-dev libswresample-dev && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir --no-binary=av -r requirements.txt && python -c "import av; assert {'x11grab','pulse'} <= av.formats_available, 'Missing capture devices'; import aiortc" && useradd --uid 10001 --create-home watcher && mkdir /data && chown watcher:watcher /data
RUN mkdir -p /tmp/.X11-unix /tmp/fw-runtime && chmod 1777 /tmp/.X11-unix && chown watcher:watcher /tmp/fw-runtime && chmod 700 /tmp/fw-runtime
COPY app.py browser.py streaming.py index.html start.sh ./
USER watcher
ENV DATA_DIR=/data XDG_RUNTIME_DIR=/tmp/fw-runtime PULSE_SERVER=unix:/tmp/fw-runtime/pulse/native
EXPOSE 8790
CMD ["dbus-run-session","--","sh","/app/start.sh"]
