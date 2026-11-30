FROM python:3.12-slim-trixie AS builder
RUN apt-get update && apt-get install -y --no-install-recommends build-essential pkg-config libavdevice-dev libavcodec-dev libavformat-dev libavutil-dev libavfilter-dev libswscale-dev libswresample-dev && rm -rf /var/lib/apt/lists/*
COPY requirements.txt /tmp/requirements.txt
RUN python -m venv /opt/fw-venv && /opt/fw-venv/bin/pip install --no-cache-dir --no-binary=av -r /tmp/requirements.txt && /opt/fw-venv/bin/pip check

FROM python:3.12-slim-trixie AS runtime
ENV PATH="/opt/fw-venv/bin:$PATH"
COPY --from=builder /opt/fw-venv /opt/fw-venv
LABEL org.opencontainers.image.source="https://github.com/MonsterusFly/Fly-Watcher"
LABEL org.opencontainers.image.title="Fly Watcher"
LABEL org.opencontainers.image.version="0.1.0-dev.6.2"
ARG FW_BUILD_SHA=local
ARG FW_CHANNEL=security-candidate
ENV FW_CHANNEL=$FW_CHANNEL FW_WEB_PORT=8790
LABEL org.opencontainers.image.revision=$FW_BUILD_SHA
ENV FW_BUILD_SHA=$FW_BUILD_SHA
WORKDIR /app
RUN apt-get update && apt-get upgrade -y && apt-get install -y --no-install-recommends util-linux coturn iproute2 chromium firefox-esr xvfb x11-utils x11-xserver-utils dbus-x11 xdotool xclip ffmpeg openbox fonts-liberation ca-certificates pulseaudio pulseaudio-utils libavdevice61 libavcodec61 libavformat61 libavutil59 libavfilter10 libswscale8 libswresample5 && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN python -m pip check && python -c "import av; assert {'x11grab','pulse'} <= av.formats_available, 'Missing capture devices'; import aiortc" && useradd --uid 10001 --create-home watcher && mkdir /data && chown watcher:watcher /data
RUN mkdir -p /var/lib/turn && chown -R watcher:watcher /var/lib/turn
RUN mkdir -p /tmp/.X11-unix /tmp/fw-runtime && chmod 1777 /tmp/.X11-unix && chown watcher:watcher /tmp/fw-runtime && chmod 700 /tmp/fw-runtime
COPY test_recovery.py recovery.py deployment.py setup.html branding.py branding.js administration.html administration.py browser_management.py maintenance.py extensions.py app.py browser.py streaming.py hardware.py diagnostics.py index.html start.sh ./
RUN python -c "from streaming import copy_frame; import av; v=av.VideoFrame(1280,720,'bgr0'); a=av.AudioFrame(format='s16',layout='stereo',samples=960); a.sample_rate=48000; assert copy_frame(v).width==1280; assert copy_frame(a).samples==960"
RUN python -m py_compile recovery.py deployment.py branding.py administration.py browser_management.py maintenance.py extensions.py app.py browser.py streaming.py hardware.py diagnostics.py
USER watcher
RUN python -m unittest -v test_recovery
ENV PYTHONFAULTHANDLER=1 DATA_DIR=/data XDG_RUNTIME_DIR=/tmp/fw-runtime PULSE_SERVER=unix:/tmp/fw-runtime/pulse/native
EXPOSE 8790 3478/tcp 3478/udp
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s CMD pactl info >/dev/null 2>&1 && python -c "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:'+os.environ['FW_WEB_PORT']+'/health',timeout=3)" || exit 1
CMD ["dbus-run-session","--","sh","/app/start.sh"]
