#!/usr/bin/env python3
"""Geometry tests: core.engine.geometry is the PURE minimap<->screen affine that
lets the decision layer recentre the camera deterministically (camera-independent)
to defeat the camera-sensitivity of fixed-screen blind coords.

Covers: point<->screen round-trips (bijection), the corner/centre mappings,
clamping a minimap-space target outside [0,1] onto the minimap interior,
recenter_click == the affine, and camera_drift distance (the minimap.camera
consumer that gates a recentre).

    .venv/bin/python -m unittest discover -s lib/service/tests
"""
from __future__ import annotations

import os
import sys
import unittest

# package root = lib/service (so `core.*` resolves).
_SVC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SVC not in sys.path:
    sys.path.insert(0, _SVC)

from core.engine import geometry  # noqa: E402

# The live WC3 minimap region (apps/wc3/coupler._MINIMAP_REGION @ 640x480).
REGION = (0.0125, 0.7875, 0.1875, 0.9604)


class TestMinimapAffine(unittest.TestCase):
    def test_centre_maps_to_region_centre(self) -> None:
        nx, ny = geometry.minimap_point_to_screen(REGION, (0.5, 0.5))
        self.assertAlmostEqual(nx, (0.0125 + 0.1875) / 2)
        self.assertAlmostEqual(ny, (0.7875 + 0.9604) / 2)

    def test_corners_map_to_region_corners(self) -> None:
        self.assertEqual(geometry.minimap_point_to_screen(REGION, (0.0, 0.0)),
                         (0.0125, 0.7875))
        self.assertEqual(geometry.minimap_point_to_screen(REGION, (1.0, 1.0)),
                         (0.1875, 0.9604))

    def test_round_trip_is_a_bijection(self) -> None:
        for p in [(0.0, 0.0), (0.5, 0.5), (0.3, 0.7), (1.0, 1.0)]:
            scr = geometry.minimap_point_to_screen(REGION, p)
            back = geometry.screen_to_minimap_point(REGION, scr)
            self.assertAlmostEqual(back[0], p[0])
            self.assertAlmostEqual(back[1], p[1])

    def test_target_outside_unit_square_is_clamped_onto_minimap(self) -> None:
        # a minimap-space target past the edge still yields a click ON the minimap
        nx, ny = geometry.minimap_point_to_screen(REGION, (1.5, -0.2))
        self.assertEqual((nx, ny), (0.1875, 0.7875))   # clamped to (1.0, 0.0)

    def test_degenerate_region_inverse_is_zero(self) -> None:
        flat = (0.1, 0.5, 0.1, 0.5)   # zero width+height
        self.assertEqual(geometry.screen_to_minimap_point(flat, (0.1, 0.5)), (0.0, 0.0))


class TestRecenterAndDrift(unittest.TestCase):
    def test_recenter_click_is_the_affine(self) -> None:
        self.assertEqual(geometry.recenter_click(REGION, (0.5, 0.5)),
                         geometry.minimap_point_to_screen(REGION, (0.5, 0.5)))

    def test_camera_drift_zero_when_on_target(self) -> None:
        self.assertEqual(geometry.camera_drift((0.4, 0.6), (0.4, 0.6)), 0.0)

    def test_camera_drift_is_euclidean(self) -> None:
        # (0,0)->(0.3,0.4) = 0.5
        self.assertAlmostEqual(geometry.camera_drift((0.0, 0.0), (0.3, 0.4)), 0.5)


if __name__ == "__main__":
    unittest.main()
