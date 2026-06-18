#!/usr/bin/env python3
"""coupler.py — WC3Coupler: binds the core engines to WC3's app data (app layer).

This is the WC3 implementation of core.coupler.Coupler. It owns ALL game
knowledge the service needs: the preloaded anchor templates, the phase rules +
canonical render res (apps/wc3/rules.py), the perception data tables
(apps/wc3/intents.py), and the named-behaviour flow registry (apps/wc3/flows.py).

The service stays app-agnostic — it never imports any of those directly; it
drives this Coupler:
  - load()        -> core.detect.load_anchors(this app's assets/anchors)
  - perceive()    -> derive_phase(PHASE_RULES) then read_situation(wc3 tables)
  - phase()       -> (tag, score, Found) for the /phase payloads
  - flow()        -> the make_*/guard selection (ported from flows.make_planner)
  - wait_tags     -> WC3 WAIT_TAGS
"""
from __future__ import annotations

import os

from core import detect
from core.affordance import Situation, read_situation
from core.behaviour import GuardFn, Planner
from core.detect import Anchors, Found
from core.sway import WindowMatch

from apps.wc3 import flows
from apps.wc3.intents import (ANCHOR_INTENT, INTENT_HOTKEY, KEY_AFFORDANCES,
                              WAIT_TAGS)
from apps.wc3.rules import CANON, PHASE_RULES, WINDOW

# This app's anchor crops live alongside it (apps/wc3/assets/anchors/*.png).
_ANCHOR_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "assets", "anchors")


class WC3Coupler:
    """Coupler implementation for WC3. Holds the preloaded anchor templates (built
    on the worker thread by load()) and binds the core engines to the WC3 data
    tables."""

    wait_tags: frozenset[str] = WAIT_TAGS
    window_match: WindowMatch = WINDOW

    def __init__(self) -> None:
        self._anchors: Anchors = {}

    def load(self) -> None:
        """Preload the WC3 anchor templates. Called inside the worker job (cv2 is
        thread-affine) before any perceive/phase call."""
        self._anchors = detect.load_anchors(_ANCHOR_DIR)

    def perceive(self, frame: str, screen: tuple[int, int]) -> Situation:
        """One frame -> the WC3 Situation: find_anchors, derive_phase, then
        read_situation with the WC3 perception tables."""
        found = detect.find_anchors(frame, self._anchors, canon=CANON)
        tag, score = detect.derive_phase(found, PHASE_RULES)
        return read_situation(
            found, screen, tag, score,
            intent_map=ANCHOR_INTENT, hotkeys=INTENT_HOTKEY,
            key_specs=KEY_AFFORDANCES)

    def phase(self, frame: str) -> tuple[str, float, Found]:
        """One frame -> (phase tag, score, anchor dict). The service rebuilds the
        /phase json|anchor|actions payloads from this Found."""
        found = detect.find_anchors(frame, self._anchors, canon=CANON)
        tag, score = detect.derive_phase(found, PHASE_RULES)
        return tag, score, found

    def flow(self, name: str, goal: str) -> tuple[Planner, str, GuardFn]:
        """A named behaviour -> its (planner, resolved goal, guard_fn) — the WC3
        flow registry (flows.make_planner)."""
        return flows.make_planner(name, goal)
