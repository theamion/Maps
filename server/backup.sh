#!/bin/bash
# Backup of everything the new server needs that is NOT in a git remote.
#
#   bash backup.sh [--with-osm] [--stop-docker] [--dest DIR]
#
# Writes DIR/server-backup-YYYYmmdd-HHMM.tar.gz (default DIR: ~/backups),
# readable by you only. It holds tokens of home-control and the TV, so never
# put it in git or anywhere public. Left out on purpose (log in again on the
# new machine): GitHub (gh), Claude (~/.claude/.credentials.json), Tailscale.
# --with-osm adds Maps/osm_extracts (18 GB); without it they are downloaded
# again on the new machine (python3 osm_local.py refresh).
# The Home Assistant folder (~/homeassistant) is partly owned by root: that part
# asks for sudo and goes into a separate -docker.tar.gz. --stop-docker stops the
# containers while it is packed, so its database is consistent (use it for the
# last backup before the move); they are started again right after.
set -euo pipefail

DEST="$HOME/backups"; OSM=0; STOP=0
while [ $# -gt 0 ]; do
    case "$1" in
        --with-osm) OSM=1; shift ;;
        --stop-docker) STOP=1; shift ;;
        --dest) DEST="$2"; shift 2 ;;
        -h|--help) sed -n '2,17p' "$0"; exit 0 ;;
        *) echo "unknown option $1" >&2; exit 1 ;;
    esac
done
umask 077
mkdir -p "$DEST"
STAMP=$(date +%Y%m%d-%H%M)
OUT="$DEST/server-backup-$STAMP.tar.gz"
WORK=$(mktemp -d); trap 'rm -rf "$WORK"' EXIT
cd "$HOME"

LIST="$WORK/files"; : > "$LIST"
add() { for p in "$@"; do [ -e "$p" ] && echo "$p" >> "$LIST" || echo "  (not found: $p)"; done; }

# Maps: the files git ignores (workbook, caches, print output), not the code
for p in $(git -C Python/Maps ls-files --others --ignored --exclude-standard --directory); do
    case "$p" in __pycache__/*|*/__pycache__/) continue ;; osm_extracts/) [ $OSM = 1 ] || continue ;; esac
    add "Python/Maps/${p%/}"
done
# home-control has no git remote: the whole project, with .git, without what can be rebuilt
add Python/home-control Python/StuurpenCalc
add .config/home-control .local/share/home-control .config/holiday-map
add Pictures/frame .cache/maps-work
add start-claude.sh .local/bin/maps-capped .local/bin/claude-sessions
add .config/systemd/user .claude .gitconfig
crontab -l > "$WORK/crontab.txt" 2>/dev/null || true

# the gpg key of the private inventory (protected by its own passphrase)
if gpg --list-secret-keys server-inventaris >/dev/null 2>&1; then
    gpg --export-secret-keys --armor server-inventaris > "$WORK/server-inventaris.key.asc"
fi

echo "packing to $OUT ..."
nice -n 10 tar -c -z -f "$OUT" \
    --exclude='Python/home-control/.venv' --exclude='Python/home-control/.node' \
    --exclude='node_modules' --exclude='__pycache__' \
    --exclude='.claude/.credentials.json' --exclude='*.lock' \
    -T "$LIST" \
    -C "$WORK" crontab.txt $( [ -f "$WORK/server-inventaris.key.asc" ] && echo server-inventaris.key.asc )

# Docker (Home Assistant): the host folders mounted into the containers, from
# the daemon if allowed, else from the inspect file of the inventory
STATE="${XDG_STATE_HOME:-$HOME/.local/state}/server-inventory"
inspect=$(docker inspect $(docker ps -aq 2>/dev/null) 2>/dev/null || cat "$STATE/docker-inspect.json" 2>/dev/null || true)
mounts=$(printf '%s' "$inspect" | python3 -c '
import json, sys
try: d = json.load(sys.stdin)
except ValueError: d = []
for c in d:
    for m in c.get("Mounts") or []:
        if m.get("Type") == "bind" and not m["Source"].startswith(("/run", "/dev", "/sys", "/proc", "/etc")):
            print(m["Source"])' | sort -u)
if [ -n "$mounts" ]; then
    HA="$DEST/server-backup-$STAMP-docker.tar.gz"
    names=$(printf '%s' "$inspect" | python3 -c 'import json,sys; print(" ".join(c["Name"].lstrip("/") for c in json.load(sys.stdin)))')
    echo "packing the Docker folders ($(echo $mounts)) with sudo to $HA ..."
    if [ $STOP = 1 ]; then sudo docker stop $names; fi
    sudo tar -c -z -f "$HA" $mounts && sudo chown "$(id -u):$(id -g)" "$HA" && chmod 600 "$HA" || echo "Docker folders NOT packed"
    if [ $STOP = 1 ]; then sudo docker start $names; fi
else
    echo "no Docker folders known: Home Assistant not in this backup"
fi

chmod 600 "$OUT"
ls -lh "$DEST"/server-backup-"$STAMP"*
echo "copy these files to the new machine and run: bash restore.sh FILE"
