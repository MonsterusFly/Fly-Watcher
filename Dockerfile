FROM python:3.12-slim-trixie AS builder
RUN apt-get update && apt-get install -y --no-install-recommends build-essential pkg-config libavdevice-dev libavcodec-dev libavformat-dev libavutil-dev libavfilter-dev libswscale-dev libswresample-dev && rm -rf /var/lib/apt/lists/*
COPY requirements.txt /tmp/requirements.txt
RUN python -m venv /opt/fw-venv && /opt/fw-venv/bin/pip install --no-cache-dir --upgrade "pip>=26.2.0,<27" && /opt/fw-venv/bin/pip install --no-cache-dir --no-binary=av -r /tmp/requirements.txt && /opt/fw-venv/bin/pip check

# Build the upstream TURN server on the same Debian ABI as the runtime.
FROM python:3.12-slim-trixie AS turn-builder
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates build-essential pkg-config libssl-dev libevent-dev libsqlite3-dev sqlite3 libmicrohttpd-dev && rm -rf /var/lib/apt/lists/*
WORKDIR /src/coturn
RUN git clone --depth 1 --branch 4.19.2 https://github.com/coturn/coturn.git . \
    && git rev-parse HEAD | grep -E '^32d62f3[0-9a-f]{33}
ENV PATH="/opt/fw-venv/bin:$PATH"
COPY --from=builder /opt/fw-venv /opt/fw-venv
LABEL org.opencontainers.image.source="https://github.com/MonsterusFly/Fly-Watcher"
LABEL org.opencontainers.image.title="Fly Watcher"
LABEL org.opencontainers.image.version="0.1.0-dev.6.2"
ARG FW_BUILD_SHA=local
ARG FW_CHANNEL=security-stage2
ENV FW_CHANNEL=$FW_CHANNEL FW_WEB_PORT=8790
LABEL org.opencontainers.image.revision=$FW_BUILD_SHA
ENV FW_BUILD_SHA=$FW_BUILD_SHA
WORKDIR /app
RUN apt-get update && apt-get upgrade -y && apt-get install -y --no-install-recommends util-linux libevent-core-2.1-7t64 libevent-extra-2.1-7t64 libevent-openssl-2.1-7t64 libevent-pthreads-2.1-7t64 libssl3t64 libsqlite3-0 libmicrohttpd12t64 iproute2 chromium firefox-esr xvfb x11-utils x11-xserver-utils dbus-x11 xdotool xclip ffmpeg openbox fonts-liberation ca-certificates pulseaudio pulseaudio-utils libavdevice61 libavcodec61 libavformat61 libavutil59 libavfilter10 libswscale8 libswresample5 && rm -rf /var/lib/apt/lists/*
COPY --from=turn-builder /turn-out/turnserver /usr/local/bin/turnserver
COPY --from=turn-builder /turn-out/doc/ /usr/share/doc/coturn-upstream/
COPY LICENSE /usr/share/doc/fly-watcher/LICENSE
RUN /usr/local/bin/python -m pip install --no-cache-dir --upgrade "pip>=26.2.0,<27" \
    && ldd /usr/local/bin/turnserver > /tmp/fw-turn-ldd \
    && ! grep -q 'not found' /tmp/fw-turn-ldd \
    && turnserver --version \
    && rm /tmp/fw-turn-ldd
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
 \
    && mkdir -p /turn-out/doc \
    && git rev-parse HEAD > /turn-out/doc/commit.txt \
    && git archive --format=tar.gz --prefix=coturn-4.19.2/ -o /turn-out/doc/coturn-4.19.2-source.tar.gz HEAD \
    && cp LICENSE /turn-out/doc/LICENSE \
    && printf '%s\n' '4.19.2' > /turn-out/doc/version.txt \
    && TURN_NO_PQ=1 TURN_NO_MYSQL=1 TURN_NO_MONGO=1 TURN_NO_HIREDIS=1 TURN_NO_SYSTEMD=1 ./configure --disable-rpath \
    && make -j"$(nproc)" \
    && install -m 0755 bin/turnserver /turn-out/turnserver \
    && sha256sum /turn-out/turnserver > /turn-out/doc/binary-sha256.txt \
    && sha256sum /turn-out/doc/coturn-4.19.2-source.tar.gz > /turn-out/doc/source-sha256.txt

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
