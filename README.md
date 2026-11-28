# Fly Watcher — dev.4.3

Private trusted-viewer shared browser. Existing dev.4.2 TURN and media engine are unchanged.

## HTTPS deployment

Use a real DNS hostname (A record pointing to your public IPv4). Check whether TCP 80/443 are already occupied by Unraid or another reverse proxy before starting Caddy. Do not stop an existing management service just to free these ports. If occupied, use your existing HTTPS reverse proxy or a separate proxy host; configure the backend bind and trusted proxy specifically for that deployment.

Set FW_DOMAIN in the existing .env (hostname only, no scheme or path). Keep the existing TURN settings; rotate previously disclosed secrets and use a strong creation password. Restrict access to trusted viewers.

```sh
git fetch origin
git switch dev.4.3
docker compose -f compose.yaml -f compose.turn.yaml -f compose.https.yaml up -d --build
docker compose -f compose.yaml -f compose.turn.yaml -f compose.https.yaml ps
docker compose -f compose.yaml -f compose.turn.yaml -f compose.https.yaml logs --tail 100 caddy
```

Forward WAN TCP 80 and 443 to Caddy (not the Unraid management interface). Keep the working TCP/UDP 3478 and UDP 49160–49200 TURN rules. Remove public TCP 8790 forwarding. HTTPS overlay binds the backend to 127.0.0.1:8790. Local viewers use the same HTTPS hostname, with split DNS or NAT reflection as needed. Caddy persists certificates in its named volumes. No data volume removal.

## LAN-only deployment

Base compose retains direct HTTP port 8790 for trusted LAN use. Do not expose that mode to WAN.

## Limitations

HTTPS does not isolate browser rooms. Chromium still uses --no-sandbox and host networking remains required. A controlling user may navigate to private network resources; do not grant access to untrusted users or use sensitive accounts. TURN remains authenticated with temporary credentials; its existing network configuration is unchanged. Do not expose unrestricted public access. This release requires deployment and regression testing.

## Rollback

Stop the optional Caddy service before switching branches:
```sh
docker compose -f compose.yaml -f compose.turn.yaml -f compose.https.yaml stop caddy
git switch dev.4.2
docker compose -f compose.yaml -f compose.turn.yaml up -d --build
```
Keep the public HTTP forward disabled; rollback is for trusted LAN or VPN testing. Never use down -v.
