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

cv2 calls run on the device worker thread (see worker.py) — cv2 is the matching
engine for the whole service and stays a single-owner resource.

Usage:
    detect.py <frame.png>                 -> "<phase> <score>"
    detect.py <frame.png> --json          -> {phase, score, anchors:{name:{...}}}
    detect.py <frame.png> --anchor NAME   -> "<cx> <cy>"  (exit 2 if absent)
    detect.py <frame.png> --actions       -> phase + the clickable buttons present
                                             (every decision available on this page)
"""
from __future__ import annotations

import sys
import os
import json
import glob
from typing import TypedDict

import cv2
from cv2.typing import MatLike

CANON: tuple[int, int] = (640, 480)
THRESHOLD = 0.70        # present-anchor floor (phase derivation)
ACTION_THRESHOLD = 0.85  # stricter floor for the `--actions` decision list
_PKGROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # lib/service
ANCHORDIR = os.path.join(_PKGROOT, "apps", "wc3", "assets", "anchors")


class Anchor(TypedDict):
    """One present anchor: its match score and native-pixel centre/size."""
    score: float
    cx: int
    cy: int
    w: int
    h: int


# {anchor name: present-anchor record}. The driver reads click targets off this.
Found = dict[str, Anchor]
# {anchor name: preloaded cv2 template (BGR image)}.
Anchors = dict[str, MatLike]

# First phase whose listed anchors are ALL present wins. Order matters: put the
# more specific screen first when anchors overlap (map_select shares buttons
# with lan, so its unique title is checked first).
PHASE_RULES: list[tuple[str, list[str]]] = [
    ("dialog",     ["btn_ok"]),          # error/confirm popup over any screen — dismiss first
    ("in_game",    ["hud_menubar"]),     # Quests/Menu/Allies/Chat strip — map-independent
    ("lobby",      ["btn_start_game"]),
    ("map_select", ["title_create_settings"]),
    ("lan",        ["title_lan"]),
    ("main_menu",  ["btn_single_player"]),
]


def load_anchors() -> Anchors:
    out: Anchors = {}
    for p in sorted(glob.glob(os.path.join(ANCHORDIR, "*.png"))):
        img = cv2.imread(p)
        if img is None:
            raise SystemExit(f"!! cannot read anchor {p}")
        out[os.path.splitext(os.path.basename(p))[0]] = img
    return out


def find_anchors(frame_path: str, anchors: Anchors | None = None,
                 threshold: float = THRESHOLD) -> Found:
    """Return {name: {score, cx, cy, w, h}} for anchors present, native coords."""
    anchors = anchors if anchors is not None else load_anchors()
    frame = cv2.imread(frame_path)
    if frame is None:
        raise SystemExit(f"!! cannot read frame {frame_path}")
    H = int(frame.shape[0])
    W = int(frame.shape[1])
    sx, sy = W / CANON[0], H / CANON[1]          # canonical -> native scale
    canon = cv2.resize(frame, CANON)
    found: Found = {}
    for name, ref in anchors.items():
        h = int(ref.shape[0])
        w = int(ref.shape[1])
        res = cv2.matchTemplate(canon, ref, cv2.TM_CCOEFF_NORMED)
        _, score, _, loc = cv2.minMaxLoc(res)
        if score >= threshold:
            cx = (loc[0] + w / 2) * sx
            cy = (loc[1] + h / 2) * sy
            found[name] = {"score": round(float(score), 4),
                           "cx": int(round(cx)), "cy": int(round(cy)),
                           "w": int(w * sx), "h": int(h * sy)}
    return found


def derive_phase(found: Found) -> tuple[str, float]:
    for phase, need in PHASE_RULES:
        if all(n in found for n in need):
            return phase, min(found[n]["score"] for n in need)
    return "unknown", 0.0


def main(argv: list[str]) -> None:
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
