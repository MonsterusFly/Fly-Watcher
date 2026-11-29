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

