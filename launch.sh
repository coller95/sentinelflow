#!/usr/bin/env bash
# launch.sh — bring Warcraft III up headless on a per-instance Xvfb, supervise
# it, and tear everything down on exit. (Plan step 1; see CLAUDE.md.)
#
# Honour these env facts when you build it out (each cost real debugging):
#   - Force wine off Wayland or the window is invisible to X11/xdotool:
#       export WINEDLLOVERRIDES='winewayland.drv=d'
#   - Keep Xvfb root size == game res (War3Preferences reswidth/height) ==
#       on-screen window size. 1024x768 is the safe default; 640x480 is the floor.
#   - WC3 lives in ~/.wine and ~/.wineGame{1,2,3,M}. Launch:
#       'C:\Program Files (x86)\Warcraft III\Frozen Throne.exe' -window -opengl
set -euo pipefail

# TODO: start Xvfb -> launch wine -> wait for the window -> supervise ->
#       trap-teardown (kill wine + Xvfb on INT/TERM/EXIT).
echo "launch.sh: not implemented yet" >&2
exit 1
