#!/usr/bin/env bash
# lib.sh — shared helpers for replaying WC3 menu behaviours on a headless
# Xvfb display. Source this from each behaviour script.
#
# Every behaviour is ONE process: opening a dropdown and clicking its item
# happen without a tool-call boundary in between, so the lobby popups (which
# auto-close in ~1s) stay open long enough to click. Do NOT split an
# open+select across two script invocations.
#
# Env knobs:
#   DISP      X display the game is on            (default :2)
#   SHOTDIR   where screenshots land              (default /tmp/wc3-replay)
#   WINDOW    expected window title for sanity     (default "Warcraft III")
#   STEP      seconds between move and click       (default 0.3)
set -euo pipefail

: "${DISP:=:2}"
: "${SHOTDIR:=/tmp/wc3-replay}"
: "${WINDOW:=Warcraft III}"
: "${STEP:=0.3}"

mkdir -p "$SHOTDIR"

# repo venv python (has cv2/numpy); falls back to system python3
PYBIN="${PYBIN:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)/.venv/bin/python}"
[ -x "$PYBIN" ] || PYBIN=python3

log() { printf '>> %s\n' "$*" >&2; }
die() { printf '!! %s\n' "$*" >&2; exit 1; }

# screenshot root of $DISP into $SHOTDIR/<name>.png ; echoes the path
shot() {
  local name="${1:-shot}" out="$SHOTDIR/${1:-shot}.png"
  DISPLAY="$DISP" import -window root "$out" 2>/dev/null \
    || DISPLAY="$DISP" scrot "$out" 2>/dev/null \
    || die "no screenshot tool (need imagemagick 'import' or 'scrot')"
  echo "$out"
}

# my_row_y — echo the screen-y of MY editable slot row. Lobby columns are at
# fixed x; only WHICH row is mine shifts with player count / chosen team. My
# slot is the only one with ENABLED bright-blue dropdowns (others are grayed
# because I'm not host), so detect the slot-list row with the most blue in the
# race-dropdown column. Behaviours that act on my slot MUST use this instead of
# a hardcoded y. Env: RACE_COL_X0/X1 (dropdown column), ROW_Y0/Y1 (slot band).
my_row_y() {
  local src; src="$(shot _rowscan)"
  "$PYBIN" - "$src" "${RACE_COL_X0:-205}" "${RACE_COL_X1:-285}" \
                    "${ROW_Y0:-60}" "${ROW_Y1:-280}" <<'PY'
import sys, cv2, numpy as np
img = cv2.imread(sys.argv[1])
x0,x1,y0,y1 = map(int, sys.argv[2:6])
B,G,R = (img[:,:,i].astype(int) for i in (0,1,2))
blue = ((B>R+25)&(B>G+15)&(B>60)).astype(np.uint8)
col = blue[y0:y1, x0:x1].sum(axis=1)
s = np.convolve(col, np.ones(9), 'same')
y = y0 + int(s.argmax())
if s.max() < 100:                       # no clearly-enabled slot row
    sys.stderr.write("my_row_y: no enabled slot row found (in lobby? am I a player slot?)\n")
    sys.exit(3)
print(y)
PY
}

# click X Y — move (synced) then left-click on $DISP
click() {
  local x="$1" y="$2"
  DISPLAY="$DISP" xdotool mousemove --sync "$x" "$y"
  sleep "$STEP"
  DISPLAY="$DISP" xdotool click 1
}

# pick OPEN_X OPEN_Y ITEM_X ITEM_Y — open a dropdown then click an item while
# it is still open. The sleep between is the whole point; keep it in one call.
# NOTE: a fixed ITEM_Y offset is FRAGILE — the popup position is not a constant
# offset from the cell (worked at one slot, missed at another). Prefer
# pick_list_item, which detects the popup rows.
pick() {
  click "$1" "$2"
  sleep 0.7
  click "$3" "$4"
}

# pick_list_item OPEN_X OPEN_Y COL_X INDEX — open a dropdown, DETECT its popup
# item rows (light-gray text below the cell, in the column), click the INDEX-th
# (0-based, render order). Robust to row position. Item order is the dropdown's
# fixed order, e.g. race popup = Random,Human,Orc,Undead,NightElf (Human=1).
# Detect+click must beat the ~1s auto-close, so the shot+detect is fast and it
# retries once if the popup closed too quick.
pick_list_item() {
  local ox="$1" oy="$2" colx="$3" idx="$4" item_y src
  # MEASURE: open, capture, close. Detecting while open is too slow (cv2 startup
  # ~1s > popup lifetime), so we never click during this open — just measure.
  click "$ox" "$oy"; sleep 0.4
  src="$(shot _popup)"
  DISPLAY="$DISP" xdotool key Escape 2>/dev/null
  item_y="$("$PYBIN" - "$src" "$colx" "$oy" "$idx" <<'PY'
import sys, cv2, numpy as np
img = cv2.imread(sys.argv[1]); colx,oy,idx = map(int, sys.argv[2:5])
B,G,R = (img[:,:,i].astype(int) for i in (0,1,2))
gray = ((R>140)&(G>140)&(B>140)).astype(np.uint8)        # light-gray/white text
# Popup starts ~+30 below the cell; the cell's own text + the blue highlight
# bar in between (oy+10..oy+28) produce weak NOISE bands — skip that zone and
# require a STRONG row (>9) to start a band, so noise (~3-7 px) is ignored.
START, END = oy+24, oy+24+13*7                           # room for up to ~7 items
col = gray[START:END, colx-22:colx+34].sum(axis=1)
bands, y = [], 0
while y < len(col):
    if col[y] > 9:
        y0 = y
        while y < len(col) and col[y] > 4: y += 1
        if y-y0 >= 2: bands.append(START+(y0+y)//2)
    else: y += 1
if idx < len(bands): print(bands[idx])
else: sys.stderr.write(f"only {len(bands)} popup bands {bands}, no index {idx}\n"); sys.exit(4)
PY
  )" || die "pick_list_item: could not find popup item index $idx"
  sleep 0.3
  # ACT: reopen and click the measured row FAST (open->click within the ~1s window)
  pick "$ox" "$oy" "$colx" "$item_y"
}

# require the expected window to exist, else bail with a clear message
need_window() {
  DISPLAY="$DISP" xdotool search --name "$WINDOW" >/dev/null 2>&1 \
    || die "window '$WINDOW' not found on $DISP — is the game up? (run 00-launch.sh)"
}
