FROM python:3.12-slim-bookworm
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends chromium firefox-esr xvfb x11-utils xdotool ffmpeg openbox fonts-liberation ca-certificates && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd --uid 10001 --create-home watcher && mkdir /data && chown watcher:watcher /data
COPY app.py browser.py index.html ./
USER watcher
ENV DATA_DIR=/data
EXPOSE 8790
CMD ["uvicorn","app:app","--host","0.0.0.0","--port","8790"]
