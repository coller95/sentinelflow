#!/usr/bin/env bash
# control.sh — screenshot the headless game and send input that actually lands.
# (Plan step 2; see CLAUDE.md. Prove this before automating anything.)
#
# Input-landing recipe (raw xdotool clicks miss without it):
#   1. resize the wine window to fill the Xvfb at 0,0
#   2. xdotool windowfocus --sync <wid>
#   3. xdotool mousemove --window <wid> X Y   # position the real pointer
#   4. xdotool click 1                        # fire a REAL XTEST event
#   Wine drops --window event *delivery* (XSendEvent) — position then real-click,
#   never deliver the event to the window. A small/inset window reports the
#   pointer as over root (window:0) and the click goes nowhere.
#
# Screenshot: `import -window root` races the GL blit; fall back to `scrot`.
set -euo pipefail

# TODO: shot() screenshot helper + click()/key() helpers built on the recipe.
echo "control.sh: not implemented yet" >&2
exit 1
