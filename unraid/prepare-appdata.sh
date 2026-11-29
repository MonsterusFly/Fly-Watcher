#!/bin/sh
# Fresh directory preparation only; never recursively alter existing data.
set -eu
dir="${1:-/mnt/user/appdata/fly-watcher-data}"
case "$dir" in /mnt/user/appdata/fly-watcher-*) ;; *) echo "Use a dedicated /mnt/user/appdata/fly-watcher-* directory"; exit 1;; esac
case "$dir" in *..*|*/../*|*/./*|*/ ) echo "Invalid path"; exit 1;; esac
[ "$(dirname "$dir")" = /mnt/user/appdata ] || exit 1
[ "$(id -u)" = 0 ] || { echo "Run on the Unraid host as root"; exit 1; }
[ ! -L "$dir" ] || { echo "Refusing symlink directory"; exit 1; }
if [ -e "$dir" ]; then
    [ -d "$dir" ] && [ -z "$(find "$dir" -mindepth 1 -maxdepth 1 -print -quit)" ] || { echo "Refusing existing nonempty appdata; stop service and review offline backup before manual repair"; exit 1; }
fi
install -d -m 0700 -o 10001 -g 10001 "$dir"
stat -c 'Prepared %n owner=%u:%g mode=%a' "$dir"
