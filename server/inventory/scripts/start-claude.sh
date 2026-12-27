#!/usr/bin/env bash
# Zoekt de projectmappen in ~/Python en start de Claude Code-sessies in tmux
BASE="$HOME/Python"

start() {   # tmux-naam, sessienaam, zoekpatroon
  local s="$1" title="$2" pattern="$3" hits dir
  if tmux has-session -t "=$s" 2>/dev/null; then
    echo "$title: draait al (tmux attach -t $s)"; return
  fi
  hits=$(find "$BASE" -maxdepth 3 -type d \
           \( -name '.*' -o -name node_modules -o -name venv -o -name site-packages \) -prune \
           -o -type d -print |
         awk -F/ -v p="$pattern" '{n=tolower($NF); gsub(/[ _-]/,"",n); if (n ~ p) print NF "\t" $0}' |
         sort -n | cut -f2-)
  if [ -z "$hits" ]; then
    echo "$title: geen map gevonden in $BASE"; return
  fi
  dir=$(printf '%s\n' "$hits" | head -n 1)
  echo "$title: $dir"
  if [ "$hits" != "$dir" ]; then
    echo "  andere kandidaten:"; printf '%s\n' "$hits" | tail -n +2 | sed 's/^/    /'
  fi
  tmux new-session -d -s "$s" -c "$dir" &&
  tmux send-keys -t "$s" "export PATH=$HOME/.local/bin:\$PATH; claude --continue --remote-control '$title' || claude --remote-control '$title'" Enter
}

start frame "The Frame"    'frame'
start map   "Map-making"   'mapmaking|roadmap|holidaymap|holidaysmap'
start home  "Home Control" 'homecontrol'
tmux ls
