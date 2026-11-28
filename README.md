# Fly Watcher

**0.1.0-dev.3 — experimental LAN WebRTC preview.** The verified dev.2.2 branch remains unchanged.

Upgrade from your existing clone:
```sh
git fetch origin
git switch --track origin/dev.3
docker compose up -d --build
docker compose logs --tail 100
```
Keep .env and the named data volume. Do not use down -v. Join a room, take control, and click Enable audio. The player attempts WebRTC and falls back to JPEG during connection failures. The transport selector allows manual JPEG fallback.

720p/30 fps is the initial capture target; actual frame rate depends on system performance. Audio is captured from a separate PulseAudio null sink per room. Software encoding only, no TURN or public access support yet. Each viewer needs a separate encoder, maximum eight peers per room. Host networking is required for direct LAN ICE candidates in this prototype; port 8790 must be free and UDP connectivity permitted. This reduces container network isolation. No public exposure or sensitive accounts: HTTP and disabled Chromium sandbox remain development limitations. Browser rooms are not security isolation boundaries.

Rollback: git switch dev.2.2; docker compose up -d --build. No database migration.
