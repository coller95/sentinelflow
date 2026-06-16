#!/usr/bin/env bash
# phase.sh — game-phase detector for the WC3 replay stack. Source me AFTER lib.sh
# (uses its $DISP, shot, log, $PYBIN).
#
# The trigger-point problem: a relative signal (pixel-diff vs a baseline) can't
# tell "still loading" from "already there" — a mistimed baseline silently never
# fires. This uses a POSITIVE per-phase signal instead: match a small distinctive
# UI anchor crop (anchors/<phase>.png) against the live frame, and only fire after
# the phase holds for PHASE_SETTLE consecutive frames (debounce).
#
# PROTOTYPE scope: this is the "confirm" stage (multi-scale template match of each
# anchor). A cheap histogram/region pre-filter to pick a candidate first can be
# layered on later for speed; with ~4 tiny anchors the match is already a few ms.
#
# Anchors (1024x768 root, game top-left): anchors/{menu,lobby,loading,ingame}.png
#   menu    -> "Local Area Network" button text
#   lobby   -> "Forces of Light" header text
#   loading -> "LOADING" bar text
#   ingame  -> "First boss comes" boss-timer text (present in hero-pick AND play)
#
# Env knobs:
#   ANCHOR_DIR    where the anchor crops live   (default: this dir/anchors)
#   PHASE_THRESH  min TM_CCOEFF_NORMED to accept (default: 0.70)
#   PHASE_SETTLE  consecutive agreeing frames    (default: 2)
#   PHASE_POLL    seconds between polls           (default: 1.0)

: "${ANCHOR_DIR:=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/anchors}"
: "${PHASE_THRESH:=0.70}"
: "${PHASE_SETTLE:=2}"
: "${PHASE_POLL:=1.0}"
: "${PHASE_GATE:=1}"

# detect_phase [frame.png] — echo "<phase> <score>". With no frame arg it
# screenshots $DISP. Scores every anchor (multi-scale, mimicking the repo's
# resolution-independent match) and takes the best; below PHASE_THRESH -> unknown.
detect_phase() {
  local frame="${1:-}"
  [ -n "$frame" ] || frame="$(shot _phasescan)"
  "$PYBIN" - "$frame" "$ANCHOR_DIR" "$PHASE_THRESH" <<'PY'
import sys, os, glob, cv2
frame_p, adir, thr = sys.argv[1], sys.argv[2], float(sys.argv[3])
img = cv2.imread(frame_p, cv2.IMREAD_GRAYSCALE)
if img is None:
    print("unknown 0.000"); sys.exit(0)
best_phase, best_score = "unknown", 0.0
for ap in sorted(glob.glob(os.path.join(adir, "*.png"))):
    name = os.path.splitext(os.path.basename(ap))[0]
    tpl0 = cv2.imread(ap, cv2.IMREAD_GRAYSCALE)
    if tpl0 is None:
        continue
    sc = 0.0
    for s in (0.85, 0.9, 0.95, 1.0, 1.05, 1.1, 1.15):
        interp = cv2.INTER_AREA if s < 1.0 else cv2.INTER_LINEAR
        tpl = cv2.resize(tpl0, None, fx=s, fy=s, interpolation=interp)
        if tpl.shape[0] > img.shape[0] or tpl.shape[1] > img.shape[1]:
            continue
        res = cv2.matchTemplate(img, tpl, cv2.TM_CCOEFF_NORMED)
        sc = max(sc, float(res.max()))
    if sc > best_score:
        best_phase, best_score = name, sc
if best_score < thr:
    best_phase = "unknown"
print(f"{best_phase} {best_score:.3f}")
PY
}

# wait_for_phase PHASE [timeout_s] — poll until PHASE is detected on PHASE_SETTLE
# consecutive frames, or timeout. Returns 0 on success, 1 on timeout.
wait_for_phase() {
  local want="$1" timeout="${2:-60}" t0 streak=0 res phase
  t0=$SECONDS
  log "wait_for_phase '$want' (<=${timeout}s, settle=$PHASE_SETTLE, thresh=$PHASE_THRESH)"
  while (( SECONDS - t0 < timeout )); do
    res="$(detect_phase || echo "unknown 0.000")"
    phase="${res%% *}"
    if [ "$phase" = "$want" ]; then
      streak=$((streak + 1))
      if (( streak >= PHASE_SETTLE )); then
        log "phase '$want' reached ($res)"
        return 0
      fi
    else
      streak=0
    fi
    sleep "$PHASE_POLL"
  done
  log "TIMEOUT waiting for '$want' (last: ${res:-none})"
  return 1
}

# gate_phase PHASE [timeout] — abort the script unless PHASE is detected (debounced).
# Set PHASE_GATE=0 to bypass for manual runs where you KNOW the phase is right.
gate_phase() {
  (( PHASE_GATE )) || { log "PHASE_GATE=0 — skipping '$1' phase gate"; return 0; }
  wait_for_phase "$1" "${2:-60}" \
    || die "expected phase '$1' not on screen — aborting (set PHASE_GATE=0 to bypass)"
}
