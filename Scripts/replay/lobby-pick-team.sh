#!/usr/bin/env bash
# lobby-pick-team.sh — set MY slot's team to "Team 1" (Forces of Light) in
# the LAN game lobby. Modelled on lobby-set-race-human.sh.
#
# Row is detected at runtime (my_row_y) because my slot shifts position with
# player count / chosen team. Only the COLUMN x is fixed.
#
# Dropdown mechanics: same as race. The popup renders BELOW the cell with the
# fixed option order — "Team 1" is the first SELECTABLE (white) item, INDEX 0;
# "Team 2" is a gold non-selectable label (the other force). We DETECT popup
# rows (pick_list_item) rather than a fixed offset, which is not constant across
# slot positions. pick_list_item's white-text detector ignores the gold Team 2.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
source "$(dirname "${BASH_SOURCE[0]}")/phase.sh"

TEAM_X="${TEAM_X:-322}"        # team-dropdown column x (fixed); popup shares it
TEAM1_INDEX="${TEAM1_INDEX:-0}"  # Team 1 = first selectable (white) popup item

need_window
gate_phase lobby
ROW="$(my_row_y)" || die "could not locate my slot row"
log "my slot row y=$ROW — open team dropdown -> Team 1 (popup index $TEAM1_INDEX)"
pick_list_item "$TEAM_X" "$ROW" "$TEAM_X" "$TEAM1_INDEX"
sleep 0.8

# Zoom the team cell relative to detected row
full="$(shot lobby-pick-team)"
out="$SHOTDIR/team-cell.png"
if command -v convert >/dev/null 2>&1; then
  convert "$full" -crop "100x25+285+$((ROW - 12))" -filter point -resize 300% "$out" 2>/dev/null \
    && log "team cell zoom: $out (expect 'Team 1')"
else
  log "shot: $full (crop ~ x285 y$((ROW-12)) 100x25 to read the team cell)"
fi
