#!/bin/sh
# Run on Unraid from the repository directory. Never deletes original volume.
set -eu
old=fly-watcher-fly-watcher-1
dest=/mnt/user/appdata/fly-watcher-data
template=/boot/config/plugins/dockerMan/templates-user/my-Fly-Watcher.xml
image=ghcr.io/monsterusfly/fly-watcher:0.1.0-dev.6.1
vol=$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/data"}}{{if eq .Type "volume"}}{{.Name}}{{end}}{{end}}{{end}}' "$old")
[ -n "$vol" ] || { echo "Expected existing named data volume"; exit 1; }
[ ! -e "$dest" ] || { echo "Destination already exists; refusing overwrite"; exit 1; }
[ ! -e "$template" ] || { echo "Template already exists; refusing overwrite"; exit 1; }
docker pull "$image"
printf 'Stop old container and copy volume %s to %s? Type MIGRATE: ' "$vol" "$dest"
read answer
[ "$answer" = MIGRATE ] || exit 1
docker stop "$old"
docker update --restart=no "$old"
mkdir -p "$dest"
docker run --rm --user 0 --entrypoint sh -v "$vol":/old:ro -v "$dest":/new "$image" -c 'cp -a /old/. /new/ && chown 10001:10001 /new && test -s /new/rooms.db && test -s /new/deployment.json'
mkdir -p "$(dirname "$template")"
cp unraid/fly-watcher.xml "$template"
echo "Original container and volume retained, stopped. In Unraid Docker > Add Container select Fly-Watcher template, configure optional GPU device, then Apply."
echo "Do not start the old container while the new one is running."
