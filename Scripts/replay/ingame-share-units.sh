#!/usr/bin/env bash
# ingame-share-units.sh — open the Alliance dialog via the "Allies (F11)"
# top-bar button, tick "Share Units" for ally rows, then click ACCEPT.
#
# Precondition: in-game, HUD visible, NO dialog open.
#
# Goal: give allies shared control of my units (Dark map, Forces of Light).
#
# Dialog layout (Dark y0.55b, 3-player LAN, 1024x768 root):
#   The Alliance dialog is a fixed centered modal with three player rows and
#   Accept / Cancel buttons at the bottom.  Changes are NOT live-applied on
#   checkbox click — you MUST click Accept to commit them.  Pressing Escape
#   (or Cancel) REVERTS the checkboxes; do not close with Escape.
#
#   Player rows (absolute y, dialog is modal so rows are fixed):
#     ROW1_Y=142  Light Forces  (computer ally)   — intentionally clicked
#     ROW2_Y=167  Dark Forces   (enemy)           — intentionally SKIPPED
#     ROW3_Y=192  yoyohong      (host ally)       — intentionally clicked
#   ROW3 (yoyohong host) is live-verified; ROW1 (Light Forces computer ally)
#   is assumed by row symmetry.  ROW2 is the enemy team and must not be ticked.
#
#   ALLIES_BTN_X/Y — "Allies (F11)" button in the top bar; click to open dialog.
#     Synthetic `xdotool key F11` is UNVERIFIED on wine/Xvfb — use the click.
#   SHARE_UNITS_X  — "Share Units" checkbox column center x (absolute).
#   ACCEPT_X/Y     — Accept button at the bottom of the dialog.
#
# Coords verified live 2026-06-16.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
source "$(dirname "${BASH_SOURCE[0]}")/phase.sh"

: "${ALLIES_BTN_X:=222}"    # "Allies (F11)" top-bar button
: "${ALLIES_BTN_Y:=37}"
: "${ROW1_Y:=142}"           # Light Forces row  (ally;  Share Units ticked)
# ROW2_Y=167                 # Dark Forces row   (ENEMY; intentionally skipped)
: "${ROW3_Y:=192}"           # yoyohong row      (ally;  Share Units ticked)
: "${SHARE_UNITS_X:=463}"   # Share Units checkbox column center x (absolute)
: "${ACCEPT_X:=320}"         # Accept button
: "${ACCEPT_Y:=458}"
: "${DIALOG_OPEN_SLEEP:=0.8}"

need_window
gate_phase ingame

# --- open Alliance dialog ---
log "opening Alliance dialog (Allies/F11 button at $ALLIES_BTN_X,$ALLIES_BTN_Y)"
click "$ALLIES_BTN_X" "$ALLIES_BTN_Y"
sleep "$DIALOG_OPEN_SLEEP"
shot ingame-share-units-open >/dev/null

# --- tick Share Units for ally rows (enemy row skipped) ---
log "Share Units row1 — Light Forces ($SHARE_UNITS_X,$ROW1_Y)"
click "$SHARE_UNITS_X" "$ROW1_Y"
sleep 0.3

log "Share Units row3 — yoyohong/host ($SHARE_UNITS_X,$ROW3_Y)"
click "$SHARE_UNITS_X" "$ROW3_Y"
sleep 0.3
shot ingame-share-units-checked >/dev/null

# --- commit: Accept (NOT Escape — Escape reverts the checkboxes) ---
log "Accept ($ACCEPT_X,$ACCEPT_Y)"
click "$ACCEPT_X" "$ACCEPT_Y"
sleep 0.6
shot ingame-share-units-done >/dev/null

log "done — Share Units enabled for ally rows; dialog committed via Accept"
