#!/bin/sh
# Explicit host-side preparation: no privileged application container.
set -eu
dir=/mnt/user/appdata/fly-watcher-data
[ "$(id -u)" = 0 ] || { echo "Run as root on Unraid"; exit 1; }
[ ! -L "$dir" ] || { echo "Refusing symlink data directory"; exit 1; }
if [ -e "$dir" ]; then
    [ -d "$dir" ] || exit 1
    echo "Existing directory retained. Stop Fly Watcher before changing ownership."
    printf 'Repair ownership of %s? Type REPAIR: ' "$dir"
    read answer
    [ "$answer" = REPAIR ] || exit 1
    find "$dir" -xdev ! -type l -exec chown 10001:10001 {} +
    find "$dir" -xdev -type d -exec chmod u+rwx {} +
    find "$dir" -xdev -type f -exec chmod u+rw {} +
else
    install -d -m 0700 -o 10001 -g 10001 "$dir"
fi
echo "Appdata prepared: $dir"
