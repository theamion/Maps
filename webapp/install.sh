#!/bin/bash
# Installs the map's web app and build on this machine (systemd user units):
#   bash webapp/install.sh          install or update, and start the web app
#   bash webapp/install.sh --weg    stop and remove both
set -e
dir=$(cd "$(dirname "$0")" && pwd)
units=~/.config/systemd/user
if [ "$1" = "--weg" ]; then
    systemctl --user disable --now maps-web.service 2>/dev/null || true
    systemctl --user stop maps-build.service 2>/dev/null || true
    rm -f "$units/maps-web.service" "$units/maps-build.service"
    systemctl --user daemon-reload
    echo "verwijderd (de builds in ~/.local/share/holiday-map blijven staan)"
    exit 0
fi
mkdir -p "$units"
cp "$dir/systemd/maps-build.service" "$dir/systemd/maps-web.service" "$units/"
systemctl --user daemon-reload
systemctl --user enable maps-web.service
systemctl --user restart maps-web.service
git -C "$dir/.." config core.hooksPath githooks
echo "webapp: http://$(tailscale ip -4 | head -1):8771/  (builds: /status)"
tailscale serve status 2>/dev/null | grep -q 8771 || echo "HTTPS: tailscale serve --bg --https=443 http://$(tailscale ip -4 | head -1):8771"
