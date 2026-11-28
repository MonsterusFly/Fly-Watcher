# Fly Watcher

Self-hosted shared browsing and watch parties. **0.1.0-dev.1 is a room-services preview, not a streaming release.**

## Local development test
Clone this private repository using an authorized GitHub account. In its directory run:

```sh
cp .env.example .env
# Set CREATE_PASSWORD to a strong unique value in .env
docker compose up -d --build
docker compose logs --tail 50
```

Open http://localhost:8790 (or your trusted LAN server IP on port 8790). Create a room using the creation password and two distinct room passwords. Join from two separate browser sessions to test chat and control arbitration. The browser choice is metadata only; remote browser processes, video, audio and input are not implemented. Use only on a trusted test network; HTTP does not protect credentials in transit. Do not expose publicly.

Room and chat data persist in a Docker volume. Session tokens and control state are in memory and reset on server restart. The client polls every 1.5 seconds and retries after network interruption. See ROADMAP.md for the intended release criteria.
