# Fly Watcher roadmap

## Required first usable release
- Single Docker deployment on Unraid; persistent data; configurable port (default 8790).
- Room creator chooses Firefox or Chromium. Each room owns its browser profile, display and audio sink.
- Join with username and either user or admin password; hash passwords, rate-limit login, use secure session tokens.
- Server-authorized input: one controller by default; admins can seize, grant, revoke and lock control; optional simultaneous control.
- Text chat and participant presence, no voice chat.
- Low-latency WebRTC audio/video; prefer hardware encoding when available, software fallback.
- Reconnect without killing browser; restore session and state; release held keys on disconnect.
- Diagnostics, versioned images, rollback, no Docker socket or privileged container.
- No mandatory external services.

## Milestones
1. Persistent room and authentication API, chat, control state, local UI.
2. Isolated browser runtime and real input enforcement.
3. Streaming adapter (evaluate Selkies/GStreamer), audio and reconnect.
4. Integration tests, latency measurements and security review; only then label v0.1.0 stable.

## Acceptance
Two clients in the same room see the same browser and audio, chat in real time, and can transfer control. Admin override must reject unauthorized input on the server. Separate rooms must not share cookies, display or sound. Refresh/reconnect retains the browser. Both browsers must work. Test CPU and GPU paths, LAN and WAN. Never publish room passwords or private deployment settings.
