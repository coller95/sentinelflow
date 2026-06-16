#!/usr/bin/env bash
# 01-goto-lan.sh — from the WC3 main menu, open the Local Area Network screen.
# Precondition: game sitting on the main menu on $DISP.
# Coords are for the 1024x768 Xvfb root (game anchored top-left). Main-menu
# buttons are gold text; "Local Area Network" is the 3rd button.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
source "$(dirname "${BASH_SOURCE[0]}")/phase.sh"

LAN_X="${LAN_X:-656}"; LAN_Y="${LAN_Y:-265}"   # "Local Area Network" button

need_window
gate_phase menu
log "main menu -> Local Area Network ($LAN_X,$LAN_Y)"
click "$LAN_X" "$LAN_Y"
sleep 3                                          # screen transition + render
shot goto-lan >/dev/null
log "on LAN screen (shot: $SHOTDIR/goto-lan.png)"
