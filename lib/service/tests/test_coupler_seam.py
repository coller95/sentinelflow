#!/usr/bin/env python3
"""Phase-D seam tests: the engine is app-agnostic, and the coupler binds it.

Two complementary proofs:

  1. TestEngineSeam — drives core.affordance.read_situation with LITERAL data
     tables (a made-up toy app, NOT WC3) and asserts the resulting move-set. It
     imports NO apps/ module and touches NO device — proving the perception
     engine carries zero game knowledge: hand it any app's tables and it yields
     that app's Situation.

  2. TestWC3Coupler — load_coupler("wc3") returns a WC3Coupler whose perceive,
     run on a literal Found (no live frame), produces the expected phase tag +
     a WC3 decision (proving the wc3 coupler actually binds the wc3 tables to
     the engine). This still touches no device: we monkeypatch find_anchors so
     the (cv2) frame read is bypassed and the coupler is fed a literal Found.

    .venv/bin/python -m unittest discover -s lib/service/tests
"""
from __future__ import annotations

import os
import sys
import unittest
from typing import ClassVar

# package root = lib/service (so `core.*` / `apps.*` resolve).
_SVC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SVC not in sys.path:
    sys.path.insert(0, _SVC)

from core.coupler import load_coupler  # noqa: E402
from core.engine import detect  # noqa: E402
from core.engine.affordance import KeySpec, by_intent, read_situation  # noqa: E402
from core.engine.detect import Anchor, Found  # noqa: E402

SCREEN = (640, 480)


def anchor(score: float, cx: int = 100, cy: int = 100) -> Anchor:
    # cx/cy given in 640x480 pixels for readability; stored NORMALIZED [0,1].
    return {"score": score, "nx": round(cx / 640, 4), "ny": round(cy / 480, 4),
            "nw": round(40 / 640, 4), "nh": round(20 / 480, 4)}


# ---- 1. engine seam: a TOY app's tables, no WC3, no device -------------------
class TestEngineSeam(unittest.TestCase):
    """read_situation is app-agnostic: a literal Found + literal intent_map/
    hotkeys/key_specs (a fictional app) yields exactly that app's move-set, with
    NO import of apps/ and NO device call."""

    # a toy app vocabulary — deliberately NOT WC3's anchor names.
    INTENT_MAP: ClassVar[dict[str, str]] = {"btn_alpha": "alpha", "btn_beta": "beta", "panel_strip": "noop"}
    HOTKEYS: ClassVar[dict[str, str]] = {"alpha": "a"}
    KEY_SPECS: ClassVar[list[KeySpec]] = [
        # gated on a present anchor (perceived evidence)
        {"intent": "menu", "key": "M", "gate_anchor": "panel_strip", "gate_tags": ()},
        # gated on the advisory tag
        {"intent": "go", "key": "g", "gate_anchor": None, "gate_tags": ("ready",)},
    ]

    def _read(self, found: Found, tag: str):
        return read_situation(found, SCREEN, tag, 1.0,
                              intent_map=self.INTENT_MAP, hotkeys=self.HOTKEYS,
                              key_specs=self.KEY_SPECS)

    def test_anchored_intents_and_hotkey(self) -> None:
        found: Found = {
            "btn_alpha": anchor(0.97, 320, 200),
            "btn_beta": anchor(0.90, 320, 240),
            "title_screen": anchor(0.99, 320, 40),   # title_* excluded
        }
        s = self._read(found, "ready")
        intents = [a["intent"] for a in s["affordances"]]
        # both anchored decisions present; title_* never a decision.
        self.assertIn("alpha", intents)
        self.assertIn("beta", intents)
        self.assertNotIn("screen", intents)
        # alpha carries its 'a' hotkey from the toy HOTKEYS table.
        a = by_intent(s, "alpha")
        assert a is not None
        self.assertEqual(a["kind"], "anchor")
        self.assertEqual(a["key"], "a")
        self.assertEqual((a["nx"], a["ny"]), (round(320 / 640, 4), round(200 / 480, 4)))
        # beta has no hotkey mapping.
        b = by_intent(s, "beta")
        assert b is not None
        self.assertIsNone(b["key"])

    def test_anchored_sorted_desc_then_keys(self) -> None:
        found: Found = {"btn_beta": anchor(0.90), "btn_alpha": anchor(0.97),
                        "panel_strip": anchor(0.95)}  # panel maps to "noop"
        s = self._read(found, "ready")
        anchored = [a for a in s["affordances"] if a["kind"] == "anchor"]
        scores = [a["score"] for a in anchored]
        self.assertEqual(scores, sorted(scores, reverse=True))
        kinds = [a["kind"] for a in s["affordances"]]
        # anchored come before key affordances.
        self.assertLessEqual(kinds.index("anchor"),
                             kinds.index("key") if "key" in kinds else len(kinds))

    def test_key_gated_on_present_anchor(self) -> None:
        # panel_strip present -> the "menu"/M key affordance is emitted.
        s = self._read({"panel_strip": anchor(0.95)}, "anything")
        m = by_intent(s, "menu")
        assert m is not None
        self.assertEqual(m["kind"], "key")
        self.assertEqual(m["key"], "M")
        # ...and absent when its gate anchor is gone.
        s2 = self._read({"btn_alpha": anchor(0.97)}, "anything")
        self.assertIsNone(by_intent(s2, "menu"))

    def test_key_gated_on_tag(self) -> None:
        # "go"/g is gated on tag=="ready".
        self.assertIsNotNone(by_intent(self._read({}, "ready"), "go"))
        self.assertIsNone(by_intent(self._read({}, "idle"), "go"))

    def test_below_action_threshold_dropped(self) -> None:
        weak: Found = {"btn_alpha": anchor(0.50)}
        s = self._read(weak, "ready")
        self.assertIsNone(by_intent(s, "alpha"))

    def test_unmapped_anchor_excluded(self) -> None:
        # an anchor with no intent_map entry is never a target.
        s = self._read({"btn_unknown": anchor(0.99)}, "ready")
        self.assertEqual([a for a in s["affordances"] if a["kind"] == "anchor"], [])


# ---- 2. the wc3 coupler binds the wc3 tables to the engine -------------------
class TestWC3Coupler(unittest.TestCase):
    """load_coupler('wc3') -> a WC3Coupler whose perceive on a literal Found
    derives the wc3 phase tag + the wc3 decision move-set. No device: we patch
    detect.find_anchors so the coupler is fed our literal Found instead of
    reading a frame via cv2."""

    def setUp(self) -> None:
        self._orig = detect.find_anchors

    def tearDown(self) -> None:
        detect.find_anchors = self._orig

    def _patch_found(self, found: Found) -> None:
        def fake_find_anchors(frame: str, anchors: object, *,
                              threshold: float = 0.0,
                              canon: tuple[int, int] = (0, 0)) -> Found:
            return found
        detect.find_anchors = fake_find_anchors

    def test_load_coupler_returns_wc3_coupler(self) -> None:
        c = load_coupler("wc3")
        self.assertEqual(type(c).__name__, "WC3Coupler")
        # default arg resolves to wc3 too.
        self.assertEqual(type(load_coupler()).__name__, "WC3Coupler")

    def test_unknown_app_rejected(self) -> None:
        with self.assertRaises(ValueError):
            load_coupler("nope")

    def test_perceive_derives_main_menu_tag(self) -> None:
        main_menu: Found = {
            "btn_single_player": anchor(0.97, 320, 200),
            "btn_local_area_network": anchor(0.95, 320, 240),
            "btn_quit": anchor(0.90, 320, 380),
        }
        self._patch_found(main_menu)
        c = load_coupler("wc3")
        s = c.perceive("frame.png", SCREEN)
        self.assertEqual(s["tag"], "main_menu")
        # the wc3 tables bind: single_player is a decision, lan exposes its 'l' key.
        self.assertIsNotNone(by_intent(s, "single_player"))
        lan = by_intent(s, "lan")
        assert lan is not None
        self.assertTrue(any(a["intent"] == "lan" and a["key"] == "l"
                            for a in s["affordances"]))

    def test_phase_returns_tag_score_found(self) -> None:
        in_game: Found = {"hud_menubar": anchor(0.98, 320, 460)}
        self._patch_found(in_game)
        c = load_coupler("wc3")
        tag, score, found = c.phase("frame.png")
        self.assertEqual(tag, "in_game")
        self.assertGreater(score, 0.0)
        self.assertEqual(found, in_game)


if __name__ == "__main__":
    unittest.main()
