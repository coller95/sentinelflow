#!/usr/bin/env bash
# lobby-set-race-human.sh — set MY slot's race Random -> Human in the lobby, so
# the in-game HUD is the consistent Human layout (matters for CV recon).
# Precondition: in the game lobby, my slot visible.
#
# Row is detected at runtime (my_row_y) — never hardcoded — because my slot's
# row shifts with player count / chosen team. Only the COLUMN x is fixed.
#
# Dropdown mechanics: the race dropdown auto-closes in ~1s, so open + select
# must be one process. The popup renders BELOW the cell with the fixed option
# order Random / Human / Orc / Undead / Night Elf — so Human is item INDEX 1.
# We DETECT the popup rows (pick_list_item) instead of a fixed offset: the
# offset is NOT constant across slot positions (a fixed +38 worked at one row,
# missed at another by landing in the gap above Human).
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
source "$(dirname "${BASH_SOURCE[0]}")/phase.sh"

RACE_X="${RACE_X:-240}"     # race-dropdown column (fixed x); popup items share it
HUMAN_INDEX="${HUMAN_INDEX:-1}"  # Random=0, Human=1, Orc=2, ...

need_window
gate_phase lobby
ROW="$(my_row_y)" || die "could not locate my slot row"
log "my slot row y=$ROW — open race dropdown -> Human (popup index $HUMAN_INDEX)"
pick_list_item "$RACE_X" "$ROW" "$RACE_X" "$HUMAN_INDEX"
sleep 0.8

# zoom the race cell (relative to detected row) so it can be eyeballed
full="$(shot set-race-human)"
out="$SHOTDIR/race-cell.png"
if command -v convert >/dev/null 2>&1; then
  convert "$full" -crop "90x25+200+$((ROW - 10))" -filter point -resize 300% "$out" 2>/dev/null \
    && log "race cell zoom: $out (expect 'Human')"
else
  log "shot: $full (crop ~ x200 y$((ROW-10)) 90x25 to read the race cell)"
fi
