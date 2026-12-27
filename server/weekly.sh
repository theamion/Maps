#!/bin/bash
# Weekly: refresh the inventory and commit + push ONLY server/ in the Maps repo,
# without the map build of the pre-commit hook (--no-verify). Run by
# server-inventory.timer (server/systemd/), or by hand:  server/weekly.sh
#
# It stays away when a map build or another git command is busy, and it only
# pushes when main had nothing unpushed before, so it never publishes your own
# local commits for you.
set -euo pipefail
cd "$(dirname "$0")/.."
log() { echo "weekly: $*"; }

if pgrep -f "[m]apmaking.py --output" >/dev/null; then log "map build running, skipped"; exit 0; fi
if [ -e .git/index.lock ]; then log "git busy, skipped"; exit 0; fi
[ "$(git branch --show-current)" = main ] || { log "not on main, skipped"; exit 0; }

server/inventory.sh

git add -A server/
if git diff --cached --quiet -- server/; then log "no change"; exit 0; fi

git fetch -q origin main || true
ahead=$(git rev-list --count origin/main..HEAD 2>/dev/null || echo 1)
# commit only server/ (other staged work stays staged, untouched)
git commit -q --no-verify -m "Server inventory $(date +%F)

Weekly run of server/weekly.sh (no map build)." -- server/
if [ "$ahead" = 0 ]; then
    git push -q origin main && log "committed and pushed"
else
    log "committed; NOT pushed: main already had $ahead unpushed commit(s) of your own"
fi
