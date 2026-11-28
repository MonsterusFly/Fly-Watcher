# Fly Watcher

**0.1.0-dev.2: experimental shared-browser preview.** The tested dev.1 baseline is preserved on main and baseline/dev.1.

From an existing clone:
```sh
git fetch origin
git switch --track origin/dev.2
docker compose up -d --build
docker compose logs --tail 100
```
Keep your existing .env and Docker volume. Do not use docker compose down -v. Open the server on port 8790, join a room, take control and navigate using the address field.

New installs: copy .env.example to .env and configure CREATE_PASSWORD before building.

This branch uses Xvfb, Firefox ESR or Chromium, FFmpeg JPEG frame capture and xdotool. It supports preliminary clicks, scrolling, ASCII text and keys; it does not yet stream audio or WebRTC. Maximum four active room displays; idle sessions are stopped after ten minutes of no frame requests, with profiles retained. Browser processes share one container and OS user; they are not a security isolation boundary. Chromium sandbox is disabled in this experiment. Use only on a trusted LAN with trusted sites and no sensitive accounts; no public exposure. HTTP credentials are not encrypted. No build or runtime verification has been completed yet.

Rollback: git switch main; docker compose up -d --build. Existing room database is unchanged.
