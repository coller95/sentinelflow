#!/usr/bin/env python3
"""detect.py — anchor-based UI detection for the headless WC3 driver.

Each assets/anchors/<name>.png is a small, static, distinctive crop of a UI
element (a title or button label — never the animated background). We search
every anchor across the frame (TM_CCOEFF_NORMED) and report which ones are
present and *where* (the match centre), so the driver gets both the situation
and a live click target — no hardcoded coordinates.

The current phase is *derived* from which anchors are present (PHASE_RULES),
since one anchor (e.g. btn_create_game) can appear on several screens.

Matching is done in a canonical 640x480 space (CANON; res-independent); reported
coordinates are scaled back to the frame's native resolution for clicking.

Usage:
    detect.py <frame.png>                 -> "<phase> <score>"
    detect.py <frame.png> --json          -> {phase, score, anchors:{name:{...}}}
    detect.py <frame.png> --anchor NAME   -> "<cx> <cy>"  (exit 2 if absent)
    detect.py <frame.png> --actions       -> phase + the clickable buttons present
                                             (every decision available on this page)
"""
import sys
import os
import json
import glob
import cv2

CANON = (640, 480)
THRESHOLD = 0.70        # present-anchor floor (phase derivation)
ACTION_THRESHOLD = 0.85 # stricter floor for the `--actions` decision list
ANCHORDIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "anchors")

# First phase whose listed anchors are ALL present wins. Order matters: put the
# more specific screen first when anchors overlap (map_select shares buttons
# with lan, so its unique title is checked first).
PHASE_RULES = [
    ("dialog",     ["btn_ok"]),          # error/confirm popup over any screen — dismiss first
    ("in_game",    ["hud_menubar"]),     # Quests/Menu/Allies/Chat strip — map-independent
    ("lobby",      ["btn_start_game"]),
    ("map_select", ["title_create_settings"]),
    ("lan",        ["title_lan"]),
    ("main_menu",  ["btn_single_player"]),
]


def load_anchors():
    out = {}
    for p in sorted(glob.glob(os.path.join(ANCHORDIR, "*.png"))):
        out[os.path.splitext(os.path.basename(p))[0]] = cv2.imread(p)
    return out


def find_anchors(frame_path, anchors=None, threshold=THRESHOLD):
    """Return {name: {score, cx, cy, w, h}} for anchors present, native coords."""
    anchors = anchors if anchors is not None else load_anchors()
    frame = cv2.imread(frame_path)
    if frame is None:
        raise SystemExit(f"!! cannot read frame {frame_path}")
    H, W = frame.shape[:2]
    sx, sy = W / CANON[0], H / CANON[1]          # canonical -> native scale
    canon = cv2.resize(frame, CANON)
    found = {}
    for name, ref in anchors.items():
        h, w = ref.shape[:2]
        res = cv2.matchTemplate(canon, ref, cv2.TM_CCOEFF_NORMED)
        _, score, _, loc = cv2.minMaxLoc(res)
        if score >= threshold:
            cx = (loc[0] + w / 2) * sx
            cy = (loc[1] + h / 2) * sy
            found[name] = {"score": round(float(score), 4),
                           "cx": int(round(cx)), "cy": int(round(cy)),
                           "w": int(w * sx), "h": int(h * sy)}
    return found


def derive_phase(found):
    for phase, need in PHASE_RULES:
        if all(n in found for n in need):
            return phase, min(found[n]["score"] for n in need)
    return "unknown", 0.0


def main(argv):
    if len(argv) < 2:
        raise SystemExit("usage: detect.py <frame.png> [--json | --anchor NAME]")
    found = find_anchors(argv[1])

    if "--anchor" in argv:
        name = argv[argv.index("--anchor") + 1]
        a = found.get(name)
        if not a:
            print(f"!! anchor {name} not present", file=sys.stderr)
            raise SystemExit(2)
        print(f"{a['cx']} {a['cy']}")
        return

    phase, score = derive_phase(found)
    if "--json" in argv:
        print(json.dumps({"phase": phase, "score": round(score, 4), "anchors": found}))
    elif "--actions" in argv:
        # The move-set on this page: the clickable buttons present, each with a
        # live target. `title_*` anchors are phase evidence, not decisions, so
        # they're excluded; a stricter floor (ACTION_THRESHOLD) drops the
        # marginal false matches that sit just over the detection threshold
        # (e.g. btn_quit grazing a Cancel button at ~0.72). Sorted strongest first.
        acts = sorted(((n, a) for n, a in found.items()
                       if not n.startswith("title_") and a["score"] >= ACTION_THRESHOLD),
                      key=lambda kv: -kv[1]["score"])
        print(f"phase: {phase} ({score:.2f})  —  {len(acts)} action(s):")
        for name, a in acts:
            print(f"  {name:<24} click {a['cx']:>4} {a['cy']:>4}  ({a['score']:.2f})")
    else:
        print(f"{phase} {score:.4f}")


if __name__ == "__main__":
    main(sys.argv)
