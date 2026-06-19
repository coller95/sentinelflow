#!/usr/bin/env python3
"""geometry.py — minimap <-> screen geometry (app-agnostic, pure functions).

The minimap (a fixed HUD rectangle) is a compressed top-down view of the whole
playfield. Clicking a point INSIDE that rectangle recentres the camera on the
corresponding world location — a CAMERA-INDEPENDENT operation: you do not need to
know where the camera currently looks to send it somewhere, you just click the
minimap. That is the lever this module gives the decision layer to KILL the
camera-sensitivity of fixed-screen blind coords (pick/cast/retreat): instead of
hoping the camera happens to frame the target, recentre it deterministically
first.

Two coordinate spaces, both NORMALIZED [0,1] (the whole control plane is):
  * SCREEN space   — a point on the captured frame (nx=px/W, ny=py/H).
  * MINIMAP space  — a point WITHIN the minimap rectangle (0,0 = its top-left
    corner, 1,1 = its bottom-right). This is the same space MinimapState.camera
    is reported in (the viewport-box centre, normalized within the minimap).

`region` is the minimap's SCREEN bounding box (nx0,ny0,nx1,ny1) — the app owns
its value (apps/wc3/coupler._MINIMAP_REGION); the engine only does the affine.

Pure: no device, no app import — core/ stays reusable by any app.
"""
from __future__ import annotations

Region = tuple[float, float, float, float]   # (nx0, ny0, nx1, ny1) SCREEN-normalized
Point = tuple[float, float]                   # a normalized (x, y) in either space


def minimap_point_to_screen(region: Region, point: Point) -> Point:
    """A MINIMAP-space point [0,1]^2 -> the SCREEN coord of that spot on the
    minimap HUD. Affine: lerp each axis across the region box. Clamped to the
    minimap interior so a target outside [0,1] still yields a click that lands ON
    the minimap (the camera just pins to the nearest edge), never off it."""
    nx0, ny0, nx1, ny1 = region
    mx = min(1.0, max(0.0, point[0]))
    my = min(1.0, max(0.0, point[1]))
    return (nx0 + mx * (nx1 - nx0), ny0 + my * (ny1 - ny0))


def screen_to_minimap_point(region: Region, screen: Point) -> Point:
    """Inverse of minimap_point_to_screen: a SCREEN coord -> its MINIMAP-space
    position. Exact inverse for points inside the region (degenerate axes -> 0).
    Used to read where a detected screen feature sits in minimap space + to prove
    the affine is a bijection (round-trip tests)."""
    nx0, ny0, nx1, ny1 = region
    w = nx1 - nx0
    h = ny1 - ny0
    mx = (screen[0] - nx0) / w if w else 0.0
    my = (screen[1] - ny0) / h if h else 0.0
    return (mx, my)


def recenter_click(region: Region, target: Point) -> Point:
    """The SCREEN coord to click to recentre the camera on `target` (a MINIMAP-
    space point). Camera-INDEPENDENT: the click moves the camera to `target`
    regardless of where it currently looks (left-click on the minimap pans the
    view; it does not issue unit orders — that is right-click). This is the single
    primitive the decision layer uses to defeat camera drift before a blind act."""
    return minimap_point_to_screen(region, target)


def camera_drift(camera: Point, target: Point) -> float:
    """How far the CURRENT camera (MinimapState.camera, in minimap space) sits from
    a desired `target` (minimap space) — Euclidean distance [0, ~1.41]. The
    decision layer uses minimap.camera HERE: above a small threshold a recentre is
    worth a click; below it the view already frames the target and a blind act
    lands, so the recentre click is skipped (fewer clicks, no needless camera
    jumps)."""
    dx = camera[0] - target[0]
    dy = camera[1] - target[1]
    return (dx * dx + dy * dy) ** 0.5
