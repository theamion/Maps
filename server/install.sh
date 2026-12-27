#!/bin/bash
# Set up the new server (Debian 13 "trixie", no desktop) like the old one.
# Repeatable: every step checks first and skips what is already done.
#
#   bash install.sh [--backup FILE.tar.gz]
#
# Run it as your normal user (it asks for sudo where needed), from a clone of
# the Maps repo or on its own (then it clones Maps itself). With --backup it
# also runs restore.sh on that backup before the services are switched on.
# Logins (GitHub, Tailscale, Claude) are interactive: the script waits for you.
# No passwords or tokens are stored in this script or in git.
set -euo pipefail

BACKUP=""
while [ $# -gt 0 ]; do
    case "$1" in
        --backup) BACKUP=$(realpath "$2"); shift 2 ;;
        -h|--help) sed -n '2,12p' "$0"; exit 0 ;;
        *) echo "unknown option $1" >&2; exit 1 ;;
    esac
done
[ "$(id -u)" -ne 0 ] || { echo "run as your normal user, not as root" >&2; exit 1; }
. /etc/os-release
[ "${VERSION_CODENAME:-}" = trixie ] || echo "warning: made for Debian 13 (trixie), this is ${PRETTY_NAME:-?}" >&2

ME=$(id -un)
MAPS="$HOME/Python/Maps"
step() { printf '\n=== %s\n' "$*"; }

# ---------------------------------------------------------------- packages
step "1/10 apt packages"
PKGS=(
    # basics
    git curl ca-certificates gnupg tmux jq dnsutils smartmontools earlyoom
    # Python for Maps and home-control (from Debian, not pip)
    python3 python3-pip python3-venv python3-openpyxl python3-networkx
    python3-cairosvg python3-pil python3-requests python3-websocket
    # rendering the Frame PNGs headless (frame_png.py finds chromium) and fonts
    # that match the old machine (Arial -> Liberation Sans, Georgia -> Noto Serif)
    chromium fonts-liberation fonts-noto-core imagemagick
    # GitHub CLI, Docker (Home Assistant), Node (home-control/eufy)
    gh docker.io nodejs npm
)
missing=()
for p in "${PKGS[@]}"; do dpkg -s "$p" >/dev/null 2>&1 || missing+=("$p"); done
if [ ${#missing[@]} -gt 0 ]; then
    sudo apt-get update
    sudo apt-get install -y "${missing[@]}"
else
    echo "all present"
fi

# ---------------------------------------------------------------- Tailscale
step "2/10 Tailscale (official repo, with Tailscale SSH)"
if ! command -v tailscale >/dev/null; then
    src=https://pkgs.tailscale.com/stable/debian/trixie
    curl -fsSL "$src.noarmor.gpg" | sudo tee /usr/share/keyrings/tailscale-archive-keyring.gpg >/dev/null
    curl -fsSL "$src.tailscale-keyring.list" | sudo tee /etc/apt/sources.list.d/tailscale.list >/dev/null
    sudo apt-get update && sudo apt-get install -y tailscale
fi
sudo systemctl enable --now tailscaled
if ! tailscale status >/dev/null 2>&1; then
    echo "log in with the link below (old machine had: --ssh, operator $ME)"
    sudo tailscale up --ssh --operator="$ME"
fi
tailscale status | head -3

# ---------------------------------------------------------------- Claude Code
step "3/10 Claude Code CLI (native installer, to ~/.local/bin)"
if [ ! -x "$HOME/.local/bin/claude" ]; then
    curl -fsSL https://claude.ai/install.sh | bash
fi
grep -q 'local/bin' "$HOME/.profile" 2>/dev/null || echo 'PATH="$HOME/.local/bin:$PATH"' >> "$HOME/.profile"
export PATH="$HOME/.local/bin:$PATH"
echo "log in later by running: claude"

# ---------------------------------------------------------------- Python extras
step "4/10 Python packages that Debian does not have (pip --user)"
# only samsungtvws (frame_upload.py); the rest comes from apt above
python3 -c 'import samsungtvws' 2>/dev/null ||
    python3 -m pip install --user --break-system-packages samsungtvws

# ---------------------------------------------------------------- system settings
step "5/10 linger (user services run without a login) and earlyoom"
[ -e "/var/lib/systemd/linger/$ME" ] || sudo loginctl enable-linger "$ME"

# ---------------------------------------------------------------- GitHub + Maps
step "6/10 GitHub login and the Maps repo"
gh auth status >/dev/null 2>&1 || gh auth login --git-protocol https --web
gh auth setup-git
if [ ! -d "$MAPS/.git" ]; then
    mkdir -p "$HOME/Python"
    git clone https://github.com/theamion/Maps.git "$MAPS"
fi
git -C "$MAPS" config core.hooksPath githooks
INV="$MAPS/server/inventory"

# earlyoom: same arguments as on the old machine
if [ -s "$INV/earlyoom.txt" ] && ! cmp -s "$INV/earlyoom.txt" <(grep -v '^#' /etc/default/earlyoom | grep .); then
    sudo cp /etc/default/earlyoom /etc/default/earlyoom.orig 2>/dev/null || true
    sudo cp "$INV/earlyoom.txt" /etc/default/earlyoom
    sudo systemctl restart earlyoom
fi

# ---------------------------------------------------------------- data
step "7/10 data from the backup"
if [ -n "$BACKUP" ]; then
    bash "$MAPS/server/restore.sh" "$BACKUP"
else
    echo "no --backup given, skipped (later: bash $MAPS/server/restore.sh FILE)"
fi

# ---------------------------------------------------------------- scripts, units, cron
step "8/10 own scripts, user services and crontab"
mkdir -p "$HOME/.local/bin" "$HOME/.config/systemd/user"
for f in "$INV"/scripts/*; do
    [ -f "$f" ] || continue
    n=$(basename "$f")
    if [ "$n" = start-claude.sh ]; then dst="$HOME/$n"; else dst="$HOME/.local/bin/$n"; fi
    [ -e "$dst" ] || install -m 0755 "$f" "$dst"
done
for f in "$INV"/systemd-user/*; do
    [ -e "$HOME/.config/systemd/user/$(basename "$f")" ] || cp "$f" "$HOME/.config/systemd/user/"
done
export XDG_RUNTIME_DIR="/run/user/$(id -u)"
systemctl --user daemon-reload
while read -r unit _; do
    case "$unit" in snap.*) continue ;; esac            # desktop snaps, not on the server
    [ -f "$HOME/.config/systemd/user/$unit" ] || { echo "skip $unit (no unit file)"; continue; }
    # a service needs its project directory (from the backup)
    wd=$(sed -n 's|^WorkingDirectory=%h/||p' "$HOME/.config/systemd/user/$unit")
    if [ -n "$wd" ] && [ ! -d "$HOME/$wd" ]; then echo "skip $unit ($HOME/$wd missing)"; continue; fi
    systemctl --user enable --now "$unit" && echo "on: $unit"
done < "$INV/systemd-user-enabled.txt"
if [ -s "$INV/crontab.txt" ] && ! crontab -l >/dev/null 2>&1; then
    crontab "$INV/crontab.txt" && echo "crontab installed"
fi

# ---------------------------------------------------------------- Docker
step "9/10 Docker containers (Home Assistant) from the private inventory"
if [ -f "$INV/private.tar.gpg" ] && gpg --list-secret-keys server-inventaris >/dev/null 2>&1; then
    tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
    gpg --quiet --decrypt "$INV/private.tar.gpg" | tar -x -C "$tmp" ./docker.json
    python3 "$MAPS/server/docker_run.py" "$tmp/docker.json" > "$tmp/run.sh" || true
    if [ -s "$tmp/run.sh" ]; then
        echo "these containers would be started:"; cat "$tmp/run.sh"
        read -r -p "start them? [y/N] " ok
        [ "$ok" = y ] && sudo sh "$tmp/run.sh"
    fi
else
    echo "no private inventory or no gpg key 'server-inventaris' imported, skipped"
fi

# ---------------------------------------------------------------- weekly job
step "10/10 weekly inventory timer"
for u in server-inventory.service server-inventory.timer; do
    cp "$MAPS/server/systemd/$u" "$HOME/.config/systemd/user/$u"
done
systemctl --user daemon-reload
systemctl --user enable --now server-inventory.timer

cat <<EOF

Done. Still to do by hand:
  - claude                      log in to Claude Code
  - python3 ~/Python/Maps/frame_upload.py --host <TV-IP>   pair the Frame again
  - check: systemctl --user list-timers; sudo docker ps; tailscale status
EOF
