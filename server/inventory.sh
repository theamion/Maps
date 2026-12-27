#!/bin/bash
# Inventory of this server for the move to a new machine (see server/README.md).
# Read-only: it changes nothing outside server/inventory/.
#
#   server/inventory.sh
#
# Public part   -> server/inventory/*  (package lists, unit files, crontab, ...)
# Private part  -> server/inventory/private.tar.gpg, encrypted with gpg to the
#                  key named in $INV_KEY (addresses, ports, Tailscale, Docker).
#                  Without that key the private part is skipped, never written
#                  in plain text. Decrypt with:  server/inventory.sh --show-private
# No passwords or tokens go into either part.
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
OUT="$HERE/inventory"
STATE="${XDG_STATE_HOME:-$HOME/.local/state}/server-inventory"
INV_KEY="${INV_KEY:-server-inventaris}"          # gpg key (uid) to encrypt to
export LC_ALL=C

if [ "${1:-}" = "--show-private" ]; then
    dest=$(mktemp -d)
    gpg --quiet --decrypt "$OUT/private.tar.gpg" | tar -x -C "$dest"
    echo "decrypted into $dest (remove it when done)"; ls "$dest"; exit 0
fi

# --private-to DIR: write the private part unencrypted into DIR (to check it)
# instead of encrypting it into git
PLAIN=""
if [ "${1:-}" = "--private-to" ]; then PLAIN=$(realpath "$2"); fi

mkdir -p "$OUT" "$STATE"
chmod 700 "$STATE"
if [ -n "$PLAIN" ]; then
    mkdir -p "$PLAIN"; PRIV="$PLAIN"
else
    PRIV=$(mktemp -d); trap 'rm -rf "$PRIV"' EXIT
fi
chmod 700 "$PRIV"

# ---------- public ----------
{
    . /etc/os-release
    echo "os: $PRETTY_NAME"
    echo "arch: $(dpkg --print-architecture)"
    echo "cpus: $(nproc)"
    echo "ram_gb: $(awk '/MemTotal/ {printf "%.1f", $2/1048576}' /proc/meminfo)"
} > "$OUT/system.txt"

# apt packages marked manual, minus what the OS installer put there
initial=$( (gzip -dc /var/log/installer/initial-status.gz 2>/dev/null ||
            cat /var/log/installer/initial-status 2>/dev/null) | sed -n 's/^Package: //p' | sort -u)
comm -23 <(apt-mark showmanual | sort -u) <(printf '%s\n' "$initial") > "$OUT/apt-manual.txt"

# third-party apt sources (enabled and disabled), keys are not secret
grep -h -E '^(URIs|deb )' /etc/apt/sources.list.d/*.sources /etc/apt/sources.list.d/*.list \
    /etc/apt/sources.list.d/*.distUpgrade 2>/dev/null | grep -v -E 'ubuntu\.com|cdrom:' | sort -u > "$OUT/apt-repos.txt" || true

snap list 2>/dev/null | awk 'NR>1 {print $1, $6}' | grep -v -E '^(core[0-9]*|bare|snapd|gnome-|gtk-common|mesa-|firmware-updater|snapd-desktop|snap-store)' \
    > "$OUT/snaps.txt" || true

# Python packages installed with pip --user (all Python versions)
: > "$OUT/pip-user.txt"
for sp in "$HOME"/.local/lib/python3*/site-packages; do
    [ -d "$sp" ] || continue
    for d in "$sp"/*.dist-info; do
        [ -e "$d" ] || continue
        b=$(basename "$d" .dist-info)
        echo "$(basename "$(dirname "$sp")") ${b%-*} ${b##*-}"
    done
done | sort > "$OUT/pip-user.txt"

crontab -l 2>/dev/null | grep -v -i -E 'pass|token|secret' > "$OUT/crontab.txt" || true
grep -v '^#' /etc/default/earlyoom 2>/dev/null | grep . > "$OUT/earlyoom.txt" || true

# user systemd units and which are enabled
rm -rf "$OUT/systemd-user"; mkdir -p "$OUT/systemd-user"
for f in "$HOME"/.config/systemd/user/*.service "$HOME"/.config/systemd/user/*.timer; do
    [ -f "$f" ] && cp "$f" "$OUT/systemd-user/"
done
# enabled = linked from a *.wants directory (works without a user bus too)
find "$HOME/.config/systemd/user" -path '*.wants/*' -printf '%f %h\n' 2>/dev/null |
    sed "s| .*/| |; s|\.wants$||" | sort -u > "$OUT/systemd-user-enabled.txt"
me=$(id -un)
echo "linger: $([ -e "/var/lib/systemd/linger/$me" ] && echo yes || echo no)" >> "$OUT/system.txt"

# own small scripts (not pip entry points or big binaries)
rm -rf "$OUT/scripts"; mkdir -p "$OUT/scripts"
[ -f "$HOME/start-claude.sh" ] && cp "$HOME/start-claude.sh" "$OUT/scripts/"
for f in "$HOME"/.local/bin/*; do
    [ -f "$f" ] && [ ! -L "$f" ] || continue
    [ "$(stat -c %s "$f")" -lt 20000 ] || continue
    head -c 200 "$f" | grep -q -E 'import re|sys.exit\(main\(\)\)' && continue   # pip entry point
    cp "$f" "$OUT/scripts/"
done

# projects: directory, git remote, branch
{
    for d in "$HOME"/Python/*/; do
        n=$(basename "$d")
        if [ -d "$d/.git" ]; then
            echo "$n git remote=$(git -C "$d" remote get-url origin 2>/dev/null || echo none) branch=$(git -C "$d" branch --show-current)"
        else
            echo "$n no-git"
        fi
    done
    [ -d "$HOME/Pictures/frame" ] && echo "Pictures/frame no-git"
} > "$OUT/projects.txt"

# ---------- private ----------
ip -brief address 2>/dev/null | grep -v '^lo ' > "$PRIV/addresses.txt" || true
ss -ltnuH 2>/dev/null | awk '{print $1, $5}' | grep -v -E '127\.0\.0\.|\[::1\]|127\.0\.0\.5' | sort -u > "$PRIV/listening.txt" || true
if command -v tailscale >/dev/null; then
    tailscale status --json 2>/dev/null | python3 -c '
import json, sys
d = json.load(sys.stdin)
def node(n): return {k: n.get(k) for k in ("HostName", "DNSName", "OS", "TailscaleIPs")}
print(json.dumps({"self": node(d.get("Self", {})),
                  "peers": sorted((node(p) for p in (d.get("Peer") or {}).values()), key=lambda p: p["HostName"] or "")},
                 indent=1))' > "$PRIV/tailscale.json" || true
    tailscale debug prefs 2>/dev/null | python3 -c '
import json, sys
p = json.load(sys.stdin)
keep = ("RouteAll", "ExitNodeID", "CorpDNS", "RunSSH", "ShieldsUp", "Hostname", "AdvertiseRoutes", "AdvertiseTags", "OperatorUser")
print(json.dumps({k: p.get(k) for k in keep}, indent=1))' > "$PRIV/tailscale-prefs.json" || true
fi

# Docker: straight from the daemon if allowed, else from a file made with sudo
# (see README: docker-inspect.json). Environment values are dropped except a few
# harmless ones; only what is needed to start the container again is kept.
dock=""
if docker info >/dev/null 2>&1; then
    ids=$(docker ps -aq); [ -n "$ids" ] && dock=$(docker inspect $ids)
elif [ -f "$STATE/docker-inspect.json" ]; then
    dock=$(cat "$STATE/docker-inspect.json")
fi
if [ -n "$dock" ]; then
    printf '%s' "$dock" | python3 -c '
import json, sys
SAFE = {"TZ", "PUID", "PGID", "UMASK", "LANG"}
out = []
for c in json.load(sys.stdin):
    cfg, hc = c.get("Config", {}), c.get("HostConfig", {})
    env = []
    for e in cfg.get("Env") or []:
        k, _, v = e.partition("=")
        if k in SAFE: env.append(e)
    labels = {k: v for k, v in (cfg.get("Labels") or {}).items() if k.startswith("com.docker.compose")}
    out.append({
        "name": c.get("Name", "").lstrip("/"), "image": cfg.get("Image"),
        "env_kept": env,
        "env_names_dropped": sorted(e.partition("=")[0] for e in cfg.get("Env") or [] if e.partition("=")[0] not in SAFE),
        "network_mode": hc.get("NetworkMode"), "restart": (hc.get("RestartPolicy") or {}).get("Name"),
        "privileged": hc.get("Privileged"), "devices": hc.get("Devices"),
        "ports": hc.get("PortBindings"), "binds": hc.get("Binds"),
        "mounts": [{k: m.get(k) for k in ("Type", "Name", "Source", "Destination", "RW")} for m in c.get("Mounts") or []],
        "compose": labels,
    })
print(json.dumps(out, indent=1, sort_keys=True))' > "$PRIV/docker.json"
else
    echo "docker: not readable without sudo and no $STATE/docker-inspect.json" > "$PRIV/docker.json"
fi

# lighttpd: only which configs are enabled (a Pi-hole leftover lives there)
ls /etc/lighttpd/conf-enabled 2>/dev/null > "$PRIV/lighttpd-enabled.txt" || true
# names (not contents) of the secret files the projects need
for d in "$HOME/.config/home-control" "$HOME/.config/holiday-map"; do
    [ -d "$d" ] && ls "$d" | sed "s|^|${d/#$HOME/~}/|"
done > "$PRIV/secret-file-names.txt"

# encrypt only when the content changed (gpg output differs every run)
sum=$(cd "$PRIV" && find . -type f | sort | xargs sha256sum | sha256sum | cut -d' ' -f1)
if [ -n "$PLAIN" ]; then
    echo "inventory: private part NOT encrypted, in $PLAIN (remove it when done)" >&2
elif ! gpg --list-keys "$INV_KEY" >/dev/null 2>&1; then
    echo "inventory: no gpg key '$INV_KEY', private part skipped (see server/README.md)" >&2
elif [ "$sum" != "$(cat "$STATE/private.sha256" 2>/dev/null)" ] || [ ! -f "$OUT/private.tar.gpg" ]; then
    tar -C "$PRIV" --sort=name --mtime=@0 --owner=0 --group=0 --numeric-owner -c . |
        gpg --batch --yes --trust-model always --encrypt --recipient "$INV_KEY" -o "$OUT/private.tar.gpg"
    echo "$sum" > "$STATE/private.sha256"
    echo "inventory: private part encrypted" >&2
fi
echo "inventory: written to $OUT" >&2
