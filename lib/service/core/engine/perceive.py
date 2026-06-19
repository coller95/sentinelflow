#!/usr/bin/env python3
"""perceive.py — the SEE harness: one frame -> discovered Observations.

The DISCOVERY seam, beside (not inside) the pure Option engine. affordance.py is
deviceless/pure and only ever sees DECLARED evidence (the `found` anchor dict, the
sampled `state`); it cannot DISCOVER anything not pre-authored. A Perceiver fills
that gap: it looks at a live frame and reports what is THERE and WHERE — buttons,
sprites, world objects — as `Observation`s, app-vocabulary-free. A binder then
maps an Observation's `label` onto an app intent and folds it into the same Option
model (the path `state` already takes), so the engine STAYS pure: discovery is
device/IO-side, its product is passed in.

A Perceiver is the pluggable backend; ONE contract, many readers:
  - TemplatePerceiver (here) — multi-scale template match over the frame. No
    training, no network, deterministic; finds a KNOWN sprite/icon anywhere
    (camera-independent), which is exactly what a fixed `blind` world coord cannot
    do. The reference backend.
  - a VLM backend (later) — frame -> claude -p -> Observations (general world
    reading + the auto-labeler that bootstraps the distilled detector).
  - a trained-NN backend (later) — same seam, fed by the VLM auto-labels.

Like the Coupler, a Perceiver MAY touch the device / do IO (the seam is
device-side by design — resolution: keep the engine pure, discovery beside it).
TemplatePerceiver happens to be pure-over-one-frame (just cv2), so it is trivially
unit-testable by handing it a frame path + templates.

Coordinates are NORMALIZED to [0,1] by the frame's own dims (nx/ny/nw/nh), exactly
like detect.py — res-portable; the single denorm seam (core/service.py) recovers
pixels at click time. cv2 runs on the device worker thread (worker.py).
"""
from __future__ import annotations

from typing import Protocol, TypedDict

import cv2
from cv2.typing import MatLike

# Multi-scale match defaults. Camera zoom changes a world sprite's apparent size,
# so we rescale the TEMPLATE across these factors and keep the best hit. The floor
# is deliberately high (template match is a same-art identity check, not a learned
# detector) so a miss reads as "not present" rather than a false placement.
SCALES: tuple[float, ...] = (0.6, 0.75, 0.9, 1.0, 1.1, 1.25, 1.5)
PERCEIVE_THRESHOLD = 0.70


class Observation(TypedDict):
    """One discovered, located thing — the unit a Perceiver emits.

    `label` is the discovered identity in the PERCEIVER's own namespace (a sprite
    filename, a VLM noun) — NOT an app intent; a binder maps label -> intent so the
    engine vocabulary stays in the app layer. nx/ny = NORMALIZED [0,1] centre,
    nw/nh = NORMALIZED size, both divided by the frame's own dims (res-portable).
    `source` is provenance for debugging ("template:<name>", "vlm", ...)."""
    label: str
    nx: float
    ny: float
    nw: float
    nh: float
    score: float
    source: str


class Perceiver(Protocol):
    """The SEE seam: one frame -> the discovered move-set. Implementations MAY do
    device IO (network for a VLM, pointer moves for a hover-sweep). `query`, when
    given, narrows discovery to one label/noun (e.g. a single sprite); None means
    "report everything you can find"."""

    def look(self, frame: str, screen: tuple[int, int], *,
             query: str | None = None) -> list[Observation]:
        ...


class TemplatePerceiver:
    """Reference Perceiver: multi-scale template match. Holds a {label: template}
    map (loaded like anchors) and, for each requested label, slides the template
    over the frame at several scales and keeps the best hit above threshold. Pure
    over one frame (only cv2) — `screen` is accepted for contract symmetry but
    unused (normalization uses the frame's OWN dims, like detect.py).

    MVP returns at most one (best) Observation per label. Multi-instance discovery
    (threshold + non-max suppression to find every barracks) is a later extension
    behind the same `look` contract — no engine change."""

    def __init__(self, sprites: dict[str, MatLike], *,
                 scales: tuple[float, ...] = SCALES,
                 threshold: float = PERCEIVE_THRESHOLD) -> None:
        self._sprites = sprites
        self._scales = scales
        self._threshold = threshold

    def look(self, frame: str, screen: tuple[int, int], *,
             query: str | None = None) -> list[Observation]:
        _ = screen  # accepted for contract symmetry; normalization uses frame dims
        img = cv2.imread(frame)
        if img is None:
            raise SystemExit(f"!! cannot read frame {frame}")
        h = int(img.shape[0])
        w = int(img.shape[1])
        labels = ([query] if query is not None else list(self._sprites))
        out: list[Observation] = []
        for label in labels:
            ref = self._sprites.get(label)
            if ref is None:
                continue
            hit = _best_multiscale(img, ref, self._scales, w, h)
            if hit is None or hit["score"] < self._threshold:
                continue
            hit["label"] = label
            hit["source"] = f"template:{label}"
            out.append(hit)
        out.sort(key=lambda o: -o["score"])
        return out


def _best_multiscale(img: MatLike, ref: MatLike, scales: tuple[float, ...],
                     w: int, h: int) -> Observation | None:
    """Best (score, centre, size) of `ref` over `img` across `scales`, NORMALIZED
    by the frame dims (w,h). None if no scale fits the frame. Scales the TEMPLATE
    (not the frame) so each match runs against the native frame; a scaled template
    larger than the frame is skipped."""
    best: Observation | None = None
    for s in scales:
        rw = max(1, round(ref.shape[1] * s))
        rh = max(1, round(ref.shape[0] * s))
        if rw > w or rh > h:
            continue
        scaled = cv2.resize(ref, (rw, rh))
        res = cv2.matchTemplate(img, scaled, cv2.TM_CCOEFF_NORMED)
        _, score, _, loc = cv2.minMaxLoc(res)
        score = float(score)
        if best is not None and score <= best["score"]:
            continue
        cx = loc[0] + rw / 2
        cy = loc[1] + rh / 2
        best = {
            "label": "",          # filled by the caller (the matched key)
            "nx": round(cx / w, 4),
            "ny": round(cy / h, 4),
            "nw": round(rw / w, 4),
            "nh": round(rh / h, 4),
            "score": round(score, 4),
            "source": "",         # filled by the caller
        }
    return best
