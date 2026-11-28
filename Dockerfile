FROM python:3.12-slim-bookworm
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends chromium firefox-esr xvfb x11-utils x11-xserver-utils dbus-x11 xdotool ffmpeg openbox fonts-liberation ca-certificates pulseaudio pulseaudio-utils && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd --uid 10001 --create-home watcher && mkdir /data && chown watcher:watcher /data
RUN mkdir -p /tmp/.X11-unix && chmod 1777 /tmp/.X11-unix
COPY app.py browser.py streaming.py index.html start.sh ./
USER watcher
ENV DATA_DIR=/data
EXPOSE 8790
CMD ["dbus-run-session","--","sh","/app/start.sh"]
