#!/usr/bin/env bash
# ingame-pick-hero-frog.sh — during the in-game hero-pick phase, click the
# "High Intelligence Barracks" altar then pick the Murgul Shadowcaster hero
# (the "frog") from its command card.
#
# Precondition: in-game, camera AUTO-POSITIONED on the walled altar arena
# right at match start.  These coords are CAMERA-FIXED-AT-START — they are
# only valid during the hero-pick phase when the camera has not been moved.
#
# Layout (Dark y0.55b, 3-player LAN, 1024x768 root, game 800x600 top-left):
#   BARRACKS_X/Y — selects the "High Intelligence Barracks", the big obelisk
#     altar immediately LEFT of the host's top-right Book of Summoning Pedestal.
#     Clicking it fills the bottom command card with hero portraits.
#   FROG_X/Y     — command card row2 col2 = "Murgul Shadowcaster" (the frog).
#     One click trains it; the hero spawns at base ~1.5 s later, the camera
#     auto-jumps, and the hero is auto-selected ("Clawed", Lv1 Mur'gul
#     Shadowcaster, costs ~1200 gold).  The game labels this hero
#     "Difficulty to use: Very Hard".
#
# Coords verified live 2026-06-16.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
source "$(dirname "${BASH_SOURCE[0]}")/phase.sh"

: "${BARRACKS_X:=535}"   # High Intelligence Barracks altar (camera-fixed-at-start)
: "${BARRACKS_Y:=218}"
: "${FROG_X:=657}"       # command card row2 col2 — Murgul Shadowcaster (frog)
: "${FROG_Y:=510}"

need_window
gate_phase ingame
log "ingame-pick-hero-frog: click High Intelligence Barracks ($BARRACKS_X,$BARRACKS_Y)"
click "$BARRACKS_X" "$BARRACKS_Y"
sleep 0.6
shot ingame-pick-hero-barracks >/dev/null

log "click Murgul Shadowcaster / frog ($FROG_X,$FROG_Y)"
click "$FROG_X" "$FROG_Y"
sleep 1.5                                # hero spawns + camera auto-jump
shot ingame-pick-hero-frog-done >/dev/null

log "done — frog hero queued; hero spawns at base, camera auto-jumps, hero auto-selected"
