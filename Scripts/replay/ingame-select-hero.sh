#!/usr/bin/env bash
# ingame-select-hero.sh — select my hero ("Clawed") via the top-left hero
# portrait quick-select icon in the in-game HUD.
#
# Precondition: in-game, HUD visible, hero alive.
#
# The hero portrait icon is HUD-FIXED (camera-independent) — clicking it
# always selects my hero regardless of camera position.  A second click (or
# pressing F1 twice) re-centers the camera on the hero.
#
# Hotkey alternative: `DISPLAY="$DISP" xdotool key F1`
# F1 is the in-game hero-select hotkey, but synthetic xdotool key presses are
# UNVERIFIED on wine/Xvfb for in-game input.  The portrait click below is the
# live-verified path.
#
# Coords verified live 2026-06-16 (1024x768 root, game 800x600 top-left).
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
source "$(dirname "${BASH_SOURCE[0]}")/phase.sh"

: "${HERO_ICON_X:=26}"   # top-left hero portrait quick-select (HUD-fixed)
: "${HERO_ICON_Y:=66}"

need_window
gate_phase ingame
log "ingame-select-hero: click hero portrait icon ($HERO_ICON_X,$HERO_ICON_Y)"
click "$HERO_ICON_X" "$HERO_ICON_Y"
sleep 0.5
shot ingame-select-hero >/dev/null
log "done — hero selected; second click / F1 twice centers camera"
