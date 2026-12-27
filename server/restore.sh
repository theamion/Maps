#!/bin/bash
# Put a backup made by backup.sh back on the new machine.
#
#   bash restore.sh [--force] server-backup-YYYYmmdd-HHMM.tar.gz
#
# Unpacks into your home folder. Files that already exist are kept, unless
# --force (then the backup wins). A -docker.tar.gz next to the backup (the
# Home Assistant folders) is put back with sudo at the same absolute paths.
# Also: crontab (only if you have none yet) and the gpg key of the private
# inventory. Services are switched on by install.sh, not here.
set -euo pipefail

FORCE=0
[ "${1:-}" = "--force" ] && { FORCE=1; shift; }
[ $# -eq 1 ] && [ -f "$1" ] || { sed -n '2,10p' "$0"; exit 1; }
SRC=$(realpath "$1")
[ "$(id -u)" -ne 0 ] || { echo "run as your normal user, not as root" >&2; exit 1; }

keep=--skip-old-files; [ $FORCE = 1 ] && keep=--overwrite
echo "unpacking $SRC into $HOME ($([ $FORCE = 1 ] && echo overwriting || echo keeping existing files))"
umask 077
tar -x -z -f "$SRC" -C "$HOME" $keep

# crontab and gpg key came along as loose files
if [ -f "$HOME/crontab.txt" ]; then
    if crontab -l >/dev/null 2>&1; then
        echo "crontab exists, kept; the old one is in ~/crontab.txt"
    else
        crontab "$HOME/crontab.txt" && rm "$HOME/crontab.txt" && echo "crontab restored"
    fi
fi
if [ -f "$HOME/server-inventaris.key.asc" ]; then
    gpg --import "$HOME/server-inventaris.key.asc" && rm "$HOME/server-inventaris.key.asc"
fi

# secrets: readable by you only
for d in .config/home-control .config/holiday-map; do
    [ -d "$HOME/$d" ] && chmod -R go-rwx "$HOME/$d"
done

# Home Assistant folders (absolute paths, root-owned)
DOCKER="${SRC%.tar.gz}-docker.tar.gz"
if [ -f "$DOCKER" ]; then
    echo "putting the Docker folders back with sudo:"
    tar -t -z -f "$DOCKER" | cut -d/ -f1-3 | sort -u | sed 's|^|  /|'
    sudo tar -x -z -f "$DOCKER" -C / $keep
fi

# home-control: rebuild what the backup left out
if [ -f "$HOME/Python/home-control/eufy/package.json" ] && [ ! -d "$HOME/Python/home-control/eufy/node_modules" ]; then
    (cd "$HOME/Python/home-control/eufy" && npm install --omit=dev) || echo "npm install in home-control/eufy failed"
fi
echo "restore done"
