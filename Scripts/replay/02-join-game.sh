#!/usr/bin/env bash
# 02-join-game.sh — on the LAN screen, select the first game in the list and
# click Join Game. Precondition: 01-goto-lan.sh ran and a hosted game is
# visible in the list (e.g. yoyohong1's "Local Game").
# Selecting first, then joining, gives the right-panel info a chance to load
# and avoids joining a stale/empty selection.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
source "$(dirname "${BASH_SOURCE[0]}")/phase.sh"

ENTRY_X="${ENTRY_X:-130}"; ENTRY_Y="${ENTRY_Y:-205}"   # first game in list
JOIN_X="${JOIN_X:-690}";   JOIN_Y="${JOIN_Y:-497}"     # "Join Game" button

need_window
gate_phase lan
log "select first game ($ENTRY_X,$ENTRY_Y)"
click "$ENTRY_X" "$ENTRY_Y"
sleep 1.2
log "Join Game ($JOIN_X,$JOIN_Y)"
click "$JOIN_X" "$JOIN_Y"
sleep 2.5
shot join-game >/dev/null
log "joined (shot: $SHOTDIR/join-game.png) — verify you are in the lobby"
