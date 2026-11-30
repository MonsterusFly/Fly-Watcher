# Fly Watcher — final Community Applications candidate

Candidate image: `ghcr.io/monsterusfly/fly-watcher:rc-final`. Existing :rc and :unraid channels remain separate. This is not a stable release.

## Fresh installation
1. Use host networking on Unraid; direct WebRTC requires reachable UDP candidates. Do not use bridge networking with only a web port mapping.
2. On the Unraid host, as root, run the reviewed `unraid/prepare-appdata.sh` with a dedicated empty /mnt/user/appdata/fly-watcher-* path. Default /mnt/user/appdata/fly-watcher-data is for fresh installations only; never share appdata with another container.
3. Install using unraid/fly-watcher.xml. Mount the chosen directory at /data. Container UID/GID 10001, 1 GiB shared memory, no privileged mode or Docker socket, restart unless-stopped. GPU optional. Web port FW_WEB_PORT defaults to 8790; if changed, open the new port manually.
4. Retrieve the one-time code with docker exec Fly-Watcher cat /data/setup-code (substitute your container name). Keep it private. Use /setup and a nonempty password of 1–128 characters (a strong unique password is recommended; short passwords are allowed but unsafe for exposed services). Leave TURN disabled for local testing.
5. For remote viewing use a trusted VPN or configured HTTPS proxy; TURN requires valid assigned local IP, public hostname and public IPv4, TCP/UDP listener and UDP relay ports. Verify remote media from another network. Do not expose plaintext credentials.
6. Automatic restore disconnects all viewers and restarts through Docker restart policy; login again after restart. Keep external offline backups. Archive downloads over 512 MiB require secure host file access to /data/server-backups. Archives contain private profiles and secrets; never publish them.

## Security and troubleshooting
- Host networking and shared browser processes are not security boundaries. Chromium runs without its sandbox. Only trusted controllers; browser access to private services is possible. Not suitable for unrestricted Internet access.
- Appdata lock protects concurrent instances of this release on local filesystems supporting flock; older releases do not honor this lock. Never run old and new containers against the same appdata.
- TURN status includes a local TCP check, not a WAN relay proof. Check assigned address, ports and container logs. JPEG fallback means no audio and lower frame rate; check ICE logs and host networking.
- If restore fails at startup, stop the container, preserve appdata and journal, and seek support before modifying files. Do not delete volumes.
- Report problems at https://github.com/MonsterusFly/Fly-Watcher/issues with redacted logs, version, network mode, browser and steps.

## Release gates
Before stable promotion: fresh native install, both browsers and multi-viewer playback, remote TURN, permissions and duplicate appdata protection, alternate web port, backup/restore/retention/import, dependency vulnerability scan, source ownership and third-party redistribution review, official CA template validation. No automatic stable promotion.

Previous documentation follows for migration reference (historical version tags):

# Fly Watcher — dev.6.1

Single-container trusted-viewer shared browser with integrated coturn. AMD64 image: `ghcr.io/monsterusfly/fly-watcher:0.1.0-dev.6.1`. Check the Actions publish job before pulling. Private packages require registry authentication; package visibility is controlled by the owner. No Docker socket is required.

## New Unraid installation

Download unraid/fly-watcher.xml from dev.6.1, copy to /boot/config/plugins/dockerMan/templates-user/my-Fly-Watcher.xml, create /mnt/user/appdata/fly-watcher-data owned by UID/GID 10001 (check the image user group with id), then select the template in Docker > Add Container. Host networking, TCP 8790, persistent /data, 1 GiB shared memory. Optionally pass /dev/dri and its render group or NVIDIA runtime devices. Initial admin password is optional; otherwise retrieve the one-time code with docker exec Fly-Watcher cat /data/setup-code. Finish setup on a trusted LAN.

## Existing Compose installations

Keep the old volume. From the same repository directory and Compose project name:

```sh
git fetch origin
git switch dev.6.1
git pull --ff-only origin dev.6.1
docker compose -f compose.registry.yaml -f compose.intel.yaml pull
docker compose -f compose.registry.yaml -f compose.intel.yaml up -d --remove-orphans
```

Use only the base registry file for CPU-only hosts. Retain the same GPU overlay and FW_RENDER_GID setting where applicable. Existing /data/deployment.json supplies network and admin configuration. Back up the volume with the old container stopped before migration. Never use down -v.

For native Unraid GUI migration, use sh unraid/migrate-to-template.sh after reviewing it. It stops the old container, copies rather than moves the named volume, and installs the template. Original data and container remain available for rollback. Do not start both containers concurrently.

## Updates

Use Unraid Check for Updates / Update for the registry-installed container, or docker compose -f compose.registry.yaml -f compose.intel.yaml pull followed by up -d for Compose. Version tags track the named development branch; sha-<commit> tags identify exact builds. Review release changes and back up before updating. Do not grant Fly Watcher access to the Docker socket.

## Networking and security

Host networking; TCP 8790 web, TCP/UDP 3478 TURN and UDP 49160–49200 default relay range. Router forwarding and GPU passthrough remain external. Use a trusted LAN/VPN or configured HTTPS proxy; plain HTTP exposes credentials. Browser rooms are not security boundaries, Chromium uses --no-sandbox, and controlling users can navigate private network resources. Do not offer unrestricted public access. The TURN local listener test does not prove WAN media connectivity.

## Rollback

For native GUI migration, stop Fly-Watcher, then docker update --restart=unless-stopped fly-watcher-fly-watcher-1 and docker start fly-watcher-fly-watcher-1. Original volume retains pre-migration data; changes made to the new copy are not merged. For Compose, switch to dev.6.0 and rebuild with compose.yaml and the existing GPU overlay. Previous branches remain intact. Never delete data volumes to update.

