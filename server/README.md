# Server move

Scripts to move this server (now a laptop with Ubuntu) to a mini-PC with
Debian 13 without a desktop. They live in the Maps repo on purpose; the map
build does not use them.

| File | What it does |
|---|---|
| `inventory.sh` | Lists what runs here (read-only) into `inventory/` |
| `weekly.sh` | Runs `inventory.sh`, commits and pushes only `server/`, without the map build |
| `systemd/server-inventory.*` | User timer: `weekly.sh` every Sunday |
| `backup.sh` | Packs the data that is not in a git remote into `~/backups/` |
| `restore.sh` | Puts such a backup back on the new machine |
| `install.sh` | Sets up the new machine, repeatable |
| `docker_run.py` | Turns the Docker part of the inventory into `docker run` commands |

## Secrets

No passwords or tokens go into these scripts or into git. The backup does
contain the tokens of home-control and the TV, so it stays out of git
(`~/backups/`, readable by you only). GitHub, Claude and Tailscale are not in
the backup; you log in to them again on the new machine.

The repo is public, so the sensitive part of the inventory (addresses, ports,
Tailscale, the Home Assistant container) goes into git only encrypted:
`inventory/private.tar.gpg`, encrypted to the gpg key `server-inventaris`.
Read it with `server/inventory.sh --show-private`. `backup.sh` puts that key
(protected by its passphrase) into the backup. Also keep a copy of it somewhere
else, or the private part can no longer be read once the laptop is gone.

## The move

1. On the old machine: `bash ~/Python/Maps/server/backup.sh` (add
   `--with-osm` to also take the 18 GB of OSM extracts).
2. Copy `~/backups/server-backup-*.tar.gz` (and the `-docker` file) to the
   new machine.
3. On the new machine:
   ```
   curl -fsSLO https://raw.githubusercontent.com/theamion/Maps/main/server/install.sh
   bash install.sh --backup server-backup-YYYYmmdd-HHMM.tar.gz
   ```
4. Log in to Claude (`claude`) and pair the Frame again
   (`python3 ~/Python/Maps/frame_upload.py`).

Not moved, because the server has no desktop: the desktop apps (Claude Desktop,
ChatGPT, Firefox, Thunderbird, Spotify, VLC, VS Code, DOSBox) and lighttpd/PHP
(left over from a removed Pi-hole).
