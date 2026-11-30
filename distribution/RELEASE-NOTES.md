# Fly Watcher v1.0.0-beta.1 — draft
Proposed public beta for Unraid AMD64. Candidate runtime still reports 0.1.0-dev.6.2 / rc-final; promotion by digest preserves that identity. Do not claim the internal version is v1.0.0-beta.1.
Features: shared Firefox/Chromium browsing, WebRTC audio/video, shared controls, chat, multiple viewers, room passwords, themes and branding, optional GPU encoding, integrated TURN, scheduling and backup/restore with automatic restart.
Reported test history: 12 recovery + 29 final regression + 17 fresh installation + 2 appdata checks + 9 remote connectivity = 69 reported passes across revisions, not 69 independent tests on one image.
Requirements: dedicated writable appdata UID 10001, host networking, 1 GiB shared memory, restart unless-stopped, trusted LAN/VPN; optional GPU. Strong unique credentials recommended. No unrestricted public access. No Chromium sandbox or strong inter-room isolation.
Known limitations: JPEG fallback has no audio, archive downloads above 512 MiB via secure host access, backup archives unencrypted, web port changes require manual URL, automatic restart depends on Docker policy.
Release blocked until security, licensing, native install and official CA validation pass.
