#!/usr/bin/env python3
"""Tests for the UNIFIED OPTION MODEL ("Gibson affordances"): from one frame,
WHAT YOU CAN DO and WHAT YOU CANNOT (and why) — core.affordance.read_options +
the WC3 state-gated ability options.

Deviceless (literal data tables; no live game, no service):

  1. TestStateOption — a state-detector OptionSpec is AVAILABLE when its reading is
     above threshold, UNAVAILABLE+reason when below (the cooldown proof), and is
     OMITTED entirely when its gate_anchor is absent (menus show no ability options).

  2. TestAnchorNegative — an anchor-detector OptionSpec surfaces a NEGATIVE: the
     anchor absent -> an unavailable Option (CANT, reason). Present -> no negative
     (the available row already flows off intent_map).

  3. TestBackwardCompat — affordances stays byte-identical to read_situation (shared
     _available helper), a cannot-option is ABSENT from by_intent/affordances but
     PRESENT in options[], and read_situation leaves options absent (the planners'
     available-only contract is untouched).

  4. TestWC3AbilityOptions — the wc3 coupler tables wire the in-game ability as a
     state option: ready -> CAN, on cooldown -> CANNOT(on cooldown), menu -> omitted.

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

from core.engine.affordance import (  # noqa: E402
    KeySpec,
    OptionSpec,
    by_intent,
    read_options,
    read_situation,
)
from core.engine.detect import Anchor, Found  # noqa: E402

SCREEN = (640, 480)


def anchor(score: float, cx: int = 100, cy: int = 100) -> Anchor:
    return {"score": score, "nx": round(cx / 640, 4), "ny": round(cy / 480, 4),
            "nw": round(40 / 640, 4), "nh": round(20 / 480, 4)}


# a toy app vocabulary (NOT WC3) — proves the engine carries no game knowledge.
_INTENT_MAP: dict[str, str] = {"btn_alpha": "alpha", "hud": "noop"}
_HOTKEYS: dict[str, str] = {}
_KEY_SPECS: list[KeySpec] = [
    {"intent": "menu", "key": "F11", "gate_anchor": "hud", "gate_tags": ()},
]
# a state-detector option, gated on the "hud" anchor (the in-game evidence).
_STATE_SPEC: OptionSpec = {
    "intent": "cast_buff",
    "detector": "state",
    "state_key": "cd_buff",
    "threshold": 44.0,
    "gate_anchor": "hud",
    "activate": (0.833, 0.948),
    "select_key": "F1",
    "unavailable_reason": "on cooldown",
}


def _opts(found: Found, tag: str, state: dict[str, float],
          option_specs: list[OptionSpec]):
    return read_options(found, SCREEN, tag, 1.0, state,
                        intent_map=_INTENT_MAP, hotkeys=_HOTKEYS,
                        key_specs=_KEY_SPECS, option_specs=option_specs)


class TestStateOption(unittest.TestCase):
    def test_available_above_threshold(self) -> None:
        _, options = _opts({"hud": anchor(0.98)}, "in_game",
                           {"cd_buff": 55.0}, [_STATE_SPEC])
        o = next(o for o in options if o["intent"] == "cast_buff")
        self.assertTrue(o["available"])
        self.assertEqual(o["reason"], "")
        self.assertEqual(o["kind"], "state")
        # nx/ny = the declared activate cell (shows WHERE even when castable now).
        self.assertEqual((o["nx"], o["ny"]), (0.833, 0.948))
        self.assertEqual(o["key"], "F1")

    def test_unavailable_below_threshold(self) -> None:
        _, options = _opts({"hud": anchor(0.98)}, "in_game",
                           {"cd_buff": 33.0}, [_STATE_SPEC])
        o = next(o for o in options if o["intent"] == "cast_buff")
        self.assertFalse(o["available"])
        self.assertEqual(o["reason"], "on cooldown")
        # still carries WHERE (the activate cell) so the surface can show it.
        self.assertEqual((o["nx"], o["ny"]), (0.833, 0.948))

    def test_omitted_when_gate_anchor_absent(self) -> None:
        # no "hud" anchor -> a menu frame -> the ability option is OMITTED entirely.
        _, options = _opts({"btn_alpha": anchor(0.97)}, "main_menu",
                           {"cd_buff": 55.0}, [_STATE_SPEC])
        self.assertEqual([o for o in options if o["intent"] == "cast_buff"], [])


class TestAnchorNegative(unittest.TestCase):
    _SPEC: ClassVar[OptionSpec] = {
        "intent": "alpha", "detector": "anchor", "anchor": "btn_alpha",
        "unavailable_reason": "not enough evidence",
    }

    def test_absent_anchor_surfaces_cant(self) -> None:
        _, options = _opts({"hud": anchor(0.98)}, "in_game", {}, [self._SPEC])
        o = next(o for o in options if o["intent"] == "alpha")
        self.assertFalse(o["available"])
        self.assertEqual(o["reason"], "not enough evidence")

    def test_present_anchor_no_negative(self) -> None:
        _, options = _opts({"btn_alpha": anchor(0.97)}, "in_game", {}, [self._SPEC])
        alpha = [o for o in options if o["intent"] == "alpha"]
        self.assertEqual(len(alpha), 1)        # only the AVAILABLE row, no negative dup
        self.assertTrue(alpha[0]["available"])


class TestBackwardCompat(unittest.TestCase):
    def test_affordances_byte_identical_to_read_situation(self) -> None:
        found: Found = {"btn_alpha": anchor(0.97), "hud": anchor(0.98)}
        affs, _ = _opts(found, "in_game", {"cd_buff": 33.0}, [_STATE_SPEC])
        sit = read_situation(found, SCREEN, "in_game", 1.0,
                             intent_map=_INTENT_MAP, hotkeys=_HOTKEYS,
                             key_specs=_KEY_SPECS)
        self.assertEqual(affs, sit["affordances"])

    def test_read_situation_leaves_options_absent(self) -> None:
        sit = read_situation({"hud": anchor(0.98)}, SCREEN, "in_game", 1.0,
                             intent_map=_INTENT_MAP, hotkeys=_HOTKEYS,
                             key_specs=_KEY_SPECS)
        self.assertNotIn("options", sit)

    def test_cannot_option_absent_from_affordances_present_in_options(self) -> None:
        found: Found = {"hud": anchor(0.98)}
        affs, options = _opts(found, "in_game", {"cd_buff": 33.0}, [_STATE_SPEC])
        sit = read_situation(found, SCREEN, "in_game", 1.0,
                             intent_map=_INTENT_MAP, hotkeys=_HOTKEYS,
                             key_specs=_KEY_SPECS)
        sit["affordances"] = affs
        # the cannot-option is NOT in affordances (by_intent stays available-only).
        self.assertIsNone(by_intent(sit, "cast_buff"))
        self.assertNotIn("cast_buff", [a["intent"] for a in affs])
        # ...but IS in the full option set.
        self.assertIn("cast_buff", [o["intent"] for o in options])

    def test_available_options_are_separate_list_not_aliased(self) -> None:
        affs, options = _opts({"hud": anchor(0.98)}, "in_game",
                              {"cd_buff": 55.0}, [_STATE_SPEC])
        self.assertIsNot(affs, options)        # distinct lists (list invariance)
        self.assertEqual(len(affs) + 1, len(options))   # +1 state option


# ---- the WC3 coupler tables wire the in-game ability as a state option -------
from apps.wc3.intents import (  # noqa: E402
    ANCHOR_INTENT,
    INTENT_HOTKEY,
    KEY_AFFORDANCES,
    OPTION_SPECS,
)

_HUD: Found = {"hud_menubar": anchor(0.98, 320, 460)}


def _wc3_opts(found: Found, tag: str, state: dict[str, float]):
    return read_options(found, SCREEN, tag, 0.99, state,
                        intent_map=ANCHOR_INTENT, hotkeys=INTENT_HOTKEY,
                        key_specs=KEY_AFFORDANCES, option_specs=OPTION_SPECS)


class TestWC3AbilityOptions(unittest.TestCase):
    def test_ready_in_game_is_can(self) -> None:
        # clawed stack_buff ready_threshold == 44.0 (heroes.ABILITIES); 55 > 44.
        _, options = _wc3_opts(_HUD, "in_game", {"cd_clawed_stack_buff": 55.0})
        o = next(o for o in options if o["intent"] == "cast_stack_buff")
        self.assertTrue(o["available"])
        self.assertEqual(o["key"], "F1")
        # open_allies (F11) flows as an available key affordance alongside.
        self.assertTrue(any(o["intent"] == "open_allies" and o["available"]
                            for o in options))

    def test_on_cooldown_is_cannot_with_reason(self) -> None:
        _, options = _wc3_opts(_HUD, "in_game", {"cd_clawed_stack_buff": 33.0})
        o = next(o for o in options if o["intent"] == "cast_stack_buff")
        self.assertFalse(o["available"])
        self.assertEqual(o["reason"], "on cooldown")

    def test_menu_frame_omits_ability(self) -> None:
        menu: Found = {"btn_single_player": anchor(0.97, 320, 200)}
        _, options = _wc3_opts(menu, "main_menu", {"cd_clawed_stack_buff": 55.0})
        self.assertEqual([o for o in options if o["intent"] == "cast_stack_buff"], [])


if __name__ == "__main__":
    unittest.main()
