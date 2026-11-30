# MonsterusFly Unraid templates
Draft public beta template. Do not publish or submit until the stable image exists and the distribution review is approved.
Fly Watcher: https://github.com/MonsterusFly/Fly-Watcher
Support: https://github.com/MonsterusFly/Fly-Watcher/issues
Before installing, prepare a dedicated empty appdata directory with UID/GID 10001 and mode 0700 using the project's unraid/prepare-appdata.sh. Host networking required; default port 8790. Use the one-time setup code from /data/setup-code. Keep strong unique credentials, restrict access to trusted users on LAN/VPN. Chromium sandbox disabled; no strong room isolation. Restart policy unless-stopped required for automatic restore. Never share appdata.
