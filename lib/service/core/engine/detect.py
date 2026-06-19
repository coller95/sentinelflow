#!/usr/bin/env python3
"""detect.py — the anchor-detection ENGINE (app-agnostic).

Each anchor template is a small, static, distinctive crop of a UI element (a
title or button label — never the animated background). We search every anchor
across the frame (TM_CCOEFF_NORMED) and report which ones are present and *where*
(the match centre), so a caller gets both the situation and a live click target —
no hardcoded coordinates.

This module holds NO app knowledge: the anchor directory, the canonical match
resolution (`canon`), and the phase rules are all PARAMETERS, supplied by the app
layer (see apps/wc3/rules.py + the WC3 coupler). The current phase is *derived*
from which anchors are present via `derive_phase(found, rules)`, since one anchor
(e.g. btn_create_game) can appear on several screens.

Matching runs in a caller-supplied canonical space (`canon`, res-independent);
reported coordinates are NORMALIZED to [0,1] by the frame's own dims (nx/ny/nw/nh)
— res-portable. The single denorm seam (core/service.py) multiplies by the live
screen to recover pixels for xinput at click time; nothing above the metal is pixels.

cv2 calls run on the device worker thread (see worker.py) — cv2 is the matching
engine for the whole service and stays a single-owner resource.
"""
from __future__ import annotations

import glob
import os
from typing import TypedDict

import cv2
from cv2.typing import MatLike

THRESHOLD = 0.70        # present-anchor floor (phase derivation)
ACTION_THRESHOLD = 0.85  # stricter floor for the decision/action list (generic tuning)


class Anchor(TypedDict):
    """One present anchor: its match score and NORMALIZED centre/size.

    nx/ny/nw/nh are floats in [0,1], the centre/size divided by the frame's own
    dims (so res-portable). The single denorm seam (core/service.py) multiplies
    by the live screen to recover pixels for xinput."""
    score: float
    nx: float
    ny: float
    nw: float
    nh: float


# {anchor name: present-anchor record}. The driver reads click targets off this.
Found = dict[str, Anchor]
# {anchor name: preloaded cv2 template (BGR image)}.
Anchors = dict[str, MatLike]


def load_anchors(anchor_dir: str) -> Anchors:
    """Load every <name>.png under `anchor_dir` into a cv2 template map."""
    out: Anchors = {}
    for p in sorted(glob.glob(os.path.join(anchor_dir, "*.png"))):
        img = cv2.imread(p)
        if img is None:
            raise SystemExit(f"!! cannot read anchor {p}")
        out[os.path.splitext(os.path.basename(p))[0]] = img
    return out


def find_anchors(frame_path: str, anchors: Anchors, *,
                 canon: tuple[int, int],
                 threshold: float = THRESHOLD) -> Found:
    """Return {name: {score, nx, ny, nw, nh}} for anchors present, NORMALIZED.

    `anchors` are preloaded templates (load_anchors); `canon` is the canonical
    match resolution the templates were captured at (res-independent matching).
    The native-pixel centre/size are normalized by the frame's own dims (W,H)
    before returning — floats in [0,1], rounded to 4 dp."""
    frame = cv2.imread(frame_path)
    if frame is None:
        raise SystemExit(f"!! cannot read frame {frame_path}")
    H = int(frame.shape[0])
    W = int(frame.shape[1])
    sx, sy = W / canon[0], H / canon[1]          # canonical -> native scale
    resized = cv2.resize(frame, canon)
    found: Found = {}
    for name, ref in anchors.items():
        h = int(ref.shape[0])
        w = int(ref.shape[1])
        res = cv2.matchTemplate(resized, ref, cv2.TM_CCOEFF_NORMED)
        _, score, _, loc = cv2.minMaxLoc(res)
        if score >= threshold:
            cx = (loc[0] + w / 2) * sx       # native pixel centre/size ...
            cy = (loc[1] + h / 2) * sy
            found[name] = {"score": round(float(score), 4),
                           "nx": round(cx / W, 4), "ny": round(cy / H, 4),
                           "nw": round(w * sx / W, 4),  # ... normalized by frame dims
                           "nh": round(h * sy / H, 4)}
    return found


def region_mean(frame_path: str, region: tuple[float, float, float, float]) -> float:
    """Mean grayscale brightness of a NORMALIZED [0,1] region (nx0,ny0,nx1,ny1).

    A generic, app-agnostic state SENSOR: many UI states read off the brightness
    of a fixed region (e.g. a command-card ability icon dims while on cooldown).
    The region is normalized; we multiply by the frame's own dims to recover the
    native-px crop, convert to grayscale, and return its mean. Res-independent.

    Raises SystemExit on a frame-load failure (consistent with find_anchors)."""
    frame = cv2.imread(frame_path)
    if frame is None:
        raise SystemExit(f"!! cannot read frame {frame_path}")
    h = int(frame.shape[0])
    w = int(frame.shape[1])
    nx0, ny0, nx1, ny1 = region
    x0 = max(0, min(w, round(nx0 * w)))
    x1 = max(0, min(w, round(nx1 * w)))
    y0 = max(0, min(h, round(ny0 * h)))
    y1 = max(0, min(h, round(ny1 * h)))
    if x1 <= x0 or y1 <= y0:
        return 0.0
    gray = cv2.cvtColor(frame[y0:y1, x0:x1], cv2.COLOR_BGR2GRAY)
    return round(float(gray.mean()), 4)


def region_color_ratio(frame_path: str, region: tuple[float, float, float, float],
                       color_bgr: tuple[int, int, int], *,
                       tol: int = 60,
                       full_baseline: float = 1.0) -> float:
    """Fraction of pixels in a NORMALIZED [0,1] region matching `color_bgr`.

    A generic, app-agnostic state SENSOR for "how full is this thing" where the
    fill is a distinctive colour (a coloured bar, or — as in WC3 1.26a — coloured
    TEXT whose glyph density tracks the value). We crop the normalized region,
    count pixels within `tol` (per-channel, Chebyshev) of `color_bgr`, and divide
    by the region's pixel count. `full_baseline` rescales that raw density to a
    [0,1] fraction (the matched-pixel density at the FULL value — for glyph text it
    is well below 1.0, so the caller passes the measured full baseline to normalize
    the reading to ~1.0 at full). Result clamped to [0,1].

    Res-independent (normalized region). Raises SystemExit on a frame-load failure
    (consistent with find_anchors)."""
    frame = cv2.imread(frame_path)
    if frame is None:
        raise SystemExit(f"!! cannot read frame {frame_path}")
    h = int(frame.shape[0])
    w = int(frame.shape[1])
    nx0, ny0, nx1, ny1 = region
    x0 = max(0, min(w, round(nx0 * w)))
    x1 = max(0, min(w, round(nx1 * w)))
    y0 = max(0, min(h, round(ny0 * h)))
    y1 = max(0, min(h, round(ny1 * h)))
    if x1 <= x0 or y1 <= y0:
        return 0.0
    crop = frame[y0:y1, x0:x1].astype("int32")
    b, g, r = color_bgr
    matched = (
        (abs(crop[:, :, 0] - b) <= tol)
        & (abs(crop[:, :, 1] - g) <= tol)
        & (abs(crop[:, :, 2] - r) <= tol)
    )
    total = int(crop.shape[0]) * int(crop.shape[1])
    if total == 0:
        return 0.0
    density = float(matched.sum()) / float(total)
    base = full_baseline if full_baseline > 0 else 1.0
    return round(max(0.0, min(1.0, density / base)), 4)


def match_in_region(frame_path: str, template: MatLike,
                    region: tuple[float, float, float, float], *,
                    canon: tuple[int, int]) -> float:
    """Best TM_CCOEFF_NORMED score of `template` searched only inside a NORMALIZED
    [0,1] band (nx0,ny0,nx1,ny1) of the frame.

    A generic, app-agnostic SENSOR for "is THIS small label present in THIS slot
    band" — e.g. a lobby-row name/race column where the same template can appear in
    many rows and the row is the discriminator. The frame is resized to the
    canonical match space the template was captured at (as find_anchors), the
    normalized band cropped from that canonical frame, then matchTemplate run on
    the band. Returns 0.0 if the band is smaller than the template or empty.

    Res-independent (canonical resize + normalized band). Raises SystemExit on a
    frame-load failure (consistent with find_anchors)."""
    frame = cv2.imread(frame_path)
    if frame is None:
        raise SystemExit(f"!! cannot read frame {frame_path}")
    canon_frame = cv2.resize(frame, canon)
    cw, ch = canon
    nx0, ny0, nx1, ny1 = region
    x0 = max(0, min(cw, round(nx0 * cw)))
    x1 = max(0, min(cw, round(nx1 * cw)))
    y0 = max(0, min(ch, round(ny0 * ch)))
    y1 = max(0, min(ch, round(ny1 * ch)))
    if x1 <= x0 or y1 <= y0:
        return 0.0
    band = canon_frame[y0:y1, x0:x1]
    th = int(template.shape[0])
    tw = int(template.shape[1])
    if band.shape[0] < th or band.shape[1] < tw:
        return 0.0
    res = cv2.matchTemplate(band, template, cv2.TM_CCOEFF_NORMED)
    _, score, _, _ = cv2.minMaxLoc(res)
    return round(float(score), 4)


def derive_phase(found: Found, rules: list[tuple[str, list[str]]]) -> tuple[str, float]:
    """First phase in `rules` whose listed anchors are ALL present wins. `rules`
    is ordered: the more specific screen first when anchors overlap (the app
    layer owns this ordering — see apps/wc3/rules.py PHASE_RULES)."""
    for phase, need in rules:
        if all(n in found for n in need):
            return phase, min(found[n]["score"] for n in need)
    return "unknown", 0.0
