#!/usr/bin/env python3
"""detect.py — classify the current game phase from a screenshot.

Each assets/phases/<name>.png is a small, static, phase-unique crop (a title or
button label — never the animated menu background). The frame is resized to a
canonical 1024x768 (4:3, res-independent) and every reference is searched across
it (TM_CCOEFF_NORMED, best location). Highest score wins if it clears
THRESHOLD, else "unknown".

Usage:
    detect.py <frame.png>            -> "<phase> <score>"
    detect.py <frame.png> --json     -> {"phase":..., "score":..., "scores":{...}}

Add a phase: drop a small distinctive crop (from a 1024x768 frame) at
assets/phases/<name>.png.
"""
import sys, os, json, glob
import cv2

CANON = (1024, 768)
THRESHOLD = 0.70                     # below this -> unknown
REFDIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "phases")


def load_refs():
    refs = {}
    for p in sorted(glob.glob(os.path.join(REFDIR, "*.png"))):
        name = os.path.splitext(os.path.basename(p))[0]
        refs[name] = cv2.imread(p)
    return refs


def detect(frame_path, refs=None):
    refs = refs if refs is not None else load_refs()
    frame = cv2.imread(frame_path)
    if frame is None:
        raise SystemExit(f"!! cannot read frame {frame_path}")
    frame = cv2.resize(frame, CANON)
    scores = {}
    for name, ref in refs.items():
        # template (ref) is smaller than the frame -> search, take the best peak.
        scores[name] = float(cv2.matchTemplate(frame, ref, cv2.TM_CCOEFF_NORMED).max())
    if not scores:
        return "unknown", 0.0, scores
    best = max(scores, key=scores.get)
    phase = best if scores[best] >= THRESHOLD else "unknown"
    return phase, scores[best], scores


def main(argv):
    if len(argv) < 2:
        raise SystemExit("usage: detect.py <frame.png> [--json]")
    phase, score, scores = detect(argv[1])
    if "--json" in argv:
        print(json.dumps({"phase": phase, "score": round(score, 4),
                          "scores": {k: round(v, 4) for k, v in scores.items()}}))
    else:
        print(f"{phase} {score:.4f}")


if __name__ == "__main__":
    main(sys.argv)
