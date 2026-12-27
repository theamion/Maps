#!/bin/bash
# Backup of everything the new server needs that is NOT in a git remote.
#
#   bash backup.sh [--with-osm] [--dest DIR]
#
# Writes DIR/server-backup-YYYYmmdd-HHMM.tar.gz (default DIR: ~/backups),
# readable by you only. It holds tokens of home-control and the TV, so never
# put it in git or anywhere public. Left out on purpose (log in again on the
# new machine): GitHub (gh), Claude (~/.claude/.credentials.json), Tailscale.
# --with-osm adds Maps/osm_extracts (18 GB); without it they are downloaded
# again on the new machine (python3 osm_local.py refresh).
# The Home Assistant configuration is owned by root: that part asks for sudo.
set -euo pipefail

DEST="$HOME/backups"; OSM=0
while [ $# -gt 0 ]; do
    case "$1" in
        --with-osm) OSM=1; shift ;;
        --dest) DEST="$2"; shift 2 ;;
        -h|--help) sed -n '2,14p' "$0"; exit 0 ;;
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

# Home Assistant: the host folders of the container mounts (root-owned)
mounts=$(docker inspect --format '{{range .Mounts}}{{if eq .Type "bind"}}{{.Source}} {{end}}{{end}}' $(docker ps -q 2>/dev/null) 2>/dev/null ||
         sudo docker inspect --format '{{range .Mounts}}{{if eq .Type "bind"}}{{.Source}} {{end}}{{end}}' $(sudo docker ps -q) 2>/dev/null || true)
mounts=$(printf '%s\n' $mounts | grep -v -E '^/(etc|run|dev|sys|proc)(/|$)' | sort -u || true)
if [ -n "$mounts" ]; then
    HA="$DEST/server-backup-$STAMP-docker.tar.gz"
    echo "packing the Docker folders ($(echo $mounts)) with sudo to $HA ..."
    sudo tar -c -z -f "$HA" $mounts && sudo chown "$(id -u):$(id -g)" "$HA" && chmod 600 "$HA"
else
    echo "no Docker folders found (or no sudo): Home Assistant not in this backup"
fi

chmod 600 "$OUT"
ls -lh "$DEST"/server-backup-"$STAMP"*
echo "copy these files to the new machine and run: bash restore.sh FILE"
