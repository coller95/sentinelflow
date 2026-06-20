#!/usr/bin/env python3
"""Unit tests for the deviceless affordance + behaviour core (Phase A).

Runs with NO live game: affordance.read_situation is pure (literal Found
fixtures), and the behaviour engine is driven through FakeSensor / FakeEffector.

    .venv/bin/python -m unittest discover -s lib/service/tests
    .venv/bin/python -m pytest lib/service/tests           # if pytest present
"""
from __future__ import annotations

import asyncio
import os
import sys
import unittest
from collections.abc import Coroutine
from typing import Any

# the service modules import each other by bare name (sys.path.insert(0, LIB));
# add lib/service so `import affordance/behaviour/detect` resolve here too.
_SVC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SVC not in sys.path:
    sys.path.insert(0, _SVC)

from apps.wc3 import flows  # noqa: E402
from apps.wc3.intents import (  # noqa: E402
    ANCHOR_INTENT,
    INTENT_HOTKEY,
    KEY_AFFORDANCES,
    WAIT_TAGS,
)
from core.engine import behaviour  # noqa: E402
from core.engine.affordance import Found, Situation, by_intent  # noqa: E402
from core.engine.affordance import read_situation as _read_situation  # noqa: E402
from core.engine.behaviour import (  # noqa: E402
    Effector,
    GuardFn,
    Outcome,
    Planner,
    Sensor,
)
from core.engine.detect import Anchor  # noqa: E402

SCREEN = (640, 480)


def norm(px: float, py: float) -> tuple[float, float]:
    """Native 640x480 px -> normalized [0,1] (mirrors flows._norm) — for asserting
    the now-normalized blind targets without reaching the app's private helper."""
    return (px / SCREEN[0], py / SCREEN[1])


def read_situation(found: Found, screen: tuple[int, int], tag: str,
                   score: float = 1.0) -> Situation:
    """Test wrapper binding the WC3 perception tables to the engine's
    read_situation (the engine now takes the data tables as params)."""
    return _read_situation(found, screen, tag, score,
                           intent_map=ANCHOR_INTENT, hotkeys=INTENT_HOTKEY,
                           key_specs=KEY_AFFORDANCES)


def run_wc3(sensor: Sensor, effector: Effector, planner: Planner,
            goal: str = "", guard_fn: GuardFn = flows.guard) -> Outcome:
    """Drive run_behaviour with the WC3 guard + wait_tags wired in (the engine
    defaults to no guard / empty wait_tags now). guard_fn defaults to the menu-safe
    guard; pass guard_in_game for in-game/join flows that act on the `unknown` tag."""
    return run(behaviour.run_behaviour(sensor, effector, planner, goal=goal,
                                       guard_fn=guard_fn, wait_tags=WAIT_TAGS))


def anchor(name_score: float, cx: int = 100, cy: int = 100) -> Anchor:
    # cx/cy given in 640x480 pixels for readability; stored NORMALIZED [0,1].
    return {"score": name_score, "nx": round(cx / 640, 4), "ny": round(cy / 480, 4),
            "nw": round(40 / 640, 4), "nh": round(20 / 480, 4)}


# literal Found fixtures (a real /phase?json capture's shape).
MAIN_MENU: Found = {
    "btn_single_player": anchor(0.97, 320, 200),
    "btn_local_area_network": anchor(0.95, 320, 240),
    "btn_quit": anchor(0.90, 320, 380),
}
LAN: Found = {
    "btn_create_game": anchor(0.96, 320, 300),
    "btn_cancel": anchor(0.93, 80, 440),
    "title_lan": anchor(0.99, 320, 40),
}
LOBBY: Found = {
    "btn_start_game": anchor(0.97, 500, 440),
    "btn_cancel": anchor(0.92, 80, 440),
}
IN_GAME: Found = {
    "hud_menubar": anchor(0.98, 320, 460),
}


# ---- FakeSensor / FakeEffector ----------------------------------------------
class FakeSensor:
    """Returns a scripted list of (found, tag) pairs as Situations, holding the
    last one once exhausted (so guards/wait loops terminate sanely)."""
    def __init__(self, script: list[tuple[Found, str]]) -> None:
        self._script = script
        self._i = 0
        self.reads = 0

    async def situation(self) -> Situation:
        self.reads += 1
        idx = min(self._i, len(self._script) - 1)
        found, tag = self._script[idx]
        if self._i < len(self._script) - 1:
            self._i += 1
        return read_situation(found, SCREEN, tag)


class FakeEffector:
    def __init__(self) -> None:
        self.calls: list[tuple[str, object]] = []

    async def click(self, nx: float, ny: float) -> None:
        # coords are NORMALIZED [0,1] now (the single denorm seam is the service
        # Effector / _job_click); the engine passes normalized straight through.
        self.calls.append(("click", (nx, ny)))

    async def rclick(self, nx: float, ny: float) -> None:
        self.calls.append(("rclick", (nx, ny)))

    async def key(self, k: str) -> None:
        self.calls.append(("key", k))

    async def wait(self, seconds: float) -> None:
        self.calls.append(("wait", seconds))

    def acts(self) -> list[tuple[str, object]]:
        return [c for c in self.calls if c[0] in ("click", "key")]


def run(coro: Coroutine[Any, Any, Outcome]) -> Outcome:
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


# ---- affordance.py tests ----------------------------------------------------
class TestAffordance(unittest.TestCase):
    def test_main_menu_intents(self) -> None:
        s = read_situation(MAIN_MENU, SCREEN, "main_menu")
        intents = [a["intent"] for a in s["affordances"]]
        # anchored decisions present, sorted by score desc, plus the lan/l key.
        self.assertIn("single_player", intents)
        self.assertIn("lan", intents)
        self.assertIn("quit", intents)
        # lan/'l' key affordance gated on main_menu tag (menu-domain debt).
        keys = [a for a in s["affordances"] if a["kind"] == "key"]
        self.assertTrue(any(a["intent"] == "lan" and a["key"] == "l" for a in keys))

    def test_anchored_sorted_desc(self) -> None:
        s = read_situation(MAIN_MENU, SCREEN, "main_menu")
        anchored = [a for a in s["affordances"] if a["kind"] == "anchor"]
        scores = [a["score"] for a in anchored]
        self.assertEqual(scores, sorted(scores, reverse=True))
        # anchored come before key affordances.
        kinds = [a["kind"] for a in s["affordances"]]
        if "key" in kinds:
            self.assertLessEqual(kinds.index("anchor"), kinds.index("key"))

    def test_title_excluded(self) -> None:
        s = read_situation(LAN, SCREEN, "lan")
        self.assertNotIn("title_lan", [a["source"].split(":")[-1] for a in s["affordances"]])
        self.assertIsNotNone(by_intent(s, "create_game"))
        self.assertIsNotNone(by_intent(s, "back"))  # btn_cancel -> back

    def test_hud_menubar_gates_open_allies_not_a_target(self) -> None:
        s = read_situation(IN_GAME, SCREEN, "in_game")
        # hud_menubar is NOT promoted as an anchored target...
        self.assertTrue(all(a["kind"] != "anchor" for a in s["affordances"]))
        # ...but open_allies/F11 is emitted, gated on the hud_menubar anchor.
        oa = by_intent(s, "open_allies")
        self.assertIsNotNone(oa)
        assert oa is not None
        self.assertEqual(oa["key"], "F11")
        self.assertEqual(oa["kind"], "key")

    def test_open_allies_not_emitted_without_hud(self) -> None:
        s = read_situation(MAIN_MENU, SCREEN, "main_menu")
        self.assertIsNone(by_intent(s, "open_allies"))

    def test_below_threshold_dropped(self) -> None:
        weak: Found = {"btn_start_game": anchor(0.50, 1, 1)}
        s = read_situation(weak, SCREEN, "unknown")
        self.assertIsNone(by_intent(s, "start_game"))


# ---- behaviour engine tests -------------------------------------------------
class TestDrive(unittest.TestCase):
    def test_drive_reaches_goal_via_affordances(self) -> None:
        planner, goal = flows.make_drive("in_game")
        sensor = FakeSensor([
            (MAIN_MENU, "main_menu"),
            (LAN, "lan"),
            (LOBBY, "lobby"),
            (IN_GAME, "in_game"),
        ])
        eff = FakeEffector()
        out = run_wc3(sensor, eff, planner, goal=goal)
        assert isinstance(out, dict)
        self.assertTrue(out["ok"])
        self.assertEqual(out["tag"], "in_game")
        # affordance-keyed advance lan -> create_game -> start_game (never a coord
        # table). lan prefers its 'l' hotkey (via=auto); the other two click.
        acts = eff.acts()
        self.assertEqual(acts[0], ("key", "l"))             # lan via hotkey
        self.assertEqual(len([c for c in acts if c[0] == "click"]), 2)

    def test_host_reaches_lobby(self) -> None:
        planner, goal = flows.make_host()
        sensor = FakeSensor([(MAIN_MENU, "main_menu"), (LAN, "lan"), (LOBBY, "lobby")])
        eff = FakeEffector()
        out = run_wc3(sensor, eff, planner, goal=goal)
        assert isinstance(out, dict)
        self.assertTrue(out["ok"])
        self.assertEqual(out["tag"], "lobby")


class TestGuards(unittest.TestCase):
    def test_dialog_guard_confirms(self) -> None:
        dialog: Found = {"btn_ok": anchor(0.97, 320, 300)}
        planner, goal = flows.make_drive("in_game")
        sensor = FakeSensor([
            (dialog, "dialog"),
            (MAIN_MENU, "main_menu"),
            (LAN, "lan"),
            (LOBBY, "lobby"),
            (IN_GAME, "in_game"),
        ])
        eff = FakeEffector()
        out = run_wc3(sensor, eff, planner, goal=goal)
        assert isinstance(out, dict)
        self.assertTrue(out["ok"])
        # the dialog frame -> confirm: prefer the Escape hotkey for btn_ok? No —
        # confirm has hotkey Escape, so via=auto sends key Escape.
        self.assertIn(("key", "Escape"), eff.acts())

    def test_stuck_bail(self) -> None:
        planner, goal = flows.make_drive("in_game")
        # main_menu forever: lan click "doesn't land", same actionable tag recurs.
        sensor = FakeSensor([(MAIN_MENU, "main_menu")])
        eff = FakeEffector()
        out = run_wc3(sensor, eff, planner, goal=goal)
        assert isinstance(out, dict)
        self.assertFalse(out["ok"])
        self.assertIn("stuck", out["reason"])


class TestShare(unittest.TestCase):
    def test_share_all_rows_blind_sequence(self) -> None:
        planner, _ = flows.make_share()
        # F11 + 9 Share-Units rows + Accept = 11 steps; panel reads unknown after F11.
        # Ample unknown frames (one per step + slack); the planner ends when its steps
        # exhaust, so extra frames are harmless.
        frames = [(IN_GAME, "in_game")] + [({}, "unknown")] * 20 + [(IN_GAME, "in_game")]
        sensor = FakeSensor(frames)
        eff = FakeEffector()
        # share runs under guard_in_game in production (make_planner): it does NOT
        # wait on `unknown` (the open panel reads unknown), so the blind clicks land.
        out = run_wc3(sensor, eff, planner, guard_fn=flows.guard_in_game)
        assert isinstance(out, dict)
        acts = eff.acts()
        self.assertEqual(acts[0], ("key", "F11"))         # open Alliances
        clicks = [c for c in acts if c[0] == "click"]
        self.assertEqual(len(clicks), 10)                 # 9 ally rows + Accept
        # all 9 rows live-calibrated at x=384 (full lobby), then Accept (257,378).
        self.assertEqual(clicks[0], ("click", norm(384, 105)))    # Light Forces
        self.assertEqual(clicks[8], ("click", norm(384, 276)))    # Player 10
        self.assertEqual(clicks[9], ("click", norm(257, 378)))    # Accept
        self.assertNotIn(("key", "Escape"), acts)         # NEVER Escape (resolution #7)


class TestJoin(unittest.TestCase):
    def test_join_done_on_leaving_lan_then_sets_race(self) -> None:
        row_pre: Found = {"btn_cancel": anchor(0.9, 80, 440), "title_lan": anchor(0.99)}
        join_btn: Found = dict(row_pre)
        join_btn["btn_join_game"] = anchor(0.95, 300, 300)
        planner, _ = flows.make_join()
        race = (norm(200, 87), norm(195, 117))
        wrapped = flows.JoinGuard(planner, race=race)
        sensor = FakeSensor([
            (row_pre, "lan"),     # select_row (blind)
            (join_btn, "lan"),    # join_game
            ({}, "unknown"),      # left lan -> joined; JoinGuard injects race-set
        ])
        eff = FakeEffector()
        out = run_wc3(sensor, eff, wrapped, guard_fn=flows.guard_in_game)
        assert isinstance(out, dict)
        self.assertTrue(out["ok"])
        # joined the lobby, then set race to Human as a chained click (open the
        # dropdown, then pick Human — the last two clicks, at the race coords).
        clicks = [c[1] for c in eff.acts() if c[0] == "click"]
        self.assertEqual(clicks[-2], race[0])    # open own race dropdown
        self.assertEqual(clicks[-1], race[1])    # pick Human

    def test_join_race_uses_detected_dropdown_not_blind(self) -> None:
        row_pre: Found = {"btn_cancel": anchor(0.9, 80, 440), "title_lan": anchor(0.99)}
        join_btn: Found = dict(row_pre)
        join_btn["btn_join_game"] = anchor(0.95, 300, 300)
        # joined lobby: the bot's OWN race dropdown is detected at a NON-row-3 spot
        # (lobby_race_dropdown -> set_race affordance via read_situation).
        det = anchor(0.95, 210, 200)
        lobby: Found = {"lobby_race_dropdown": det}
        planner, _ = flows.make_join()
        wrapped = flows.JoinGuard(planner, race=(norm(200, 87), norm(195, 117)))
        sensor = FakeSensor([(row_pre, "lan"), (join_btn, "lan"), (lobby, "unknown")])
        eff = FakeEffector()
        out = run_wc3(sensor, eff, wrapped, guard_fn=flows.guard_in_game)
        assert isinstance(out, dict)
        self.assertTrue(out["ok"])
        clicks = [c[1] for c in eff.acts() if c[0] == "click"]
        # opened the DETECTED dropdown (its live coord), NOT the blind row-3 default.
        self.assertEqual(clicks[-2], (det["nx"], det["ny"]))
        self.assertNotEqual(clicks[-2], norm(200, 87))

    def test_join_bounce_injects_back_then_lan(self) -> None:
        lan: Found = {"btn_cancel": anchor(0.9, 80, 440), "title_lan": anchor(0.99),
                      "btn_join_game": anchor(0.95, 300, 300)}
        planner, _ = flows.make_join()
        wrapped = flows.JoinGuard(planner, max_bounces=2)
        # stays in lan: the join never takes, so JoinGuard injects the refresh-
        # bounce (Escape -> 'l') before the list finally repopulates and joins.
        sensor = FakeSensor([(lan, "lan")] * 8 + [({}, "unknown")])
        eff = FakeEffector()
        out = run_wc3(sensor, eff, wrapped)
        assert isinstance(out, dict)
        keys = [c[1] for c in eff.acts() if c[0] == "key"]
        self.assertIn("Escape", keys)   # back
        self.assertIn("l", keys)        # lan repopulate


class TestSupervisorSaga(unittest.TestCase):
    """The service supervisor pattern (service.py): run_behaviour as an asyncio
    Task whose Effector.wait is asyncio.sleep (loop, not the worker) reaches an
    Outcome, and a concurrent poll observes it WITHOUT blocking. Modelled on
    _run_behaviour_task: a Task drives the engine; another coroutine awaits its
    completion event and reads the result — proving the loop stays responsive."""

    def test_task_reaches_outcome_while_pollable(self) -> None:
        async def saga() -> tuple[Outcome, str]:
            planner, goal = flows.make_drive("in_game")
            sensor = FakeSensor([
                (MAIN_MENU, "main_menu"), (LAN, "lan"),
                (LOBBY, "lobby"), (IN_GAME, "in_game"),
            ])
            eff = FakeEffector()
            box: dict[str, Outcome] = {}
            done = asyncio.Event()

            async def supervisor() -> None:
                box["out"] = await behaviour.run_behaviour(sensor, eff, planner, goal=goal, guard_fn=flows.guard, wait_tags=WAIT_TAGS)
                done.set()

            task = asyncio.create_task(supervisor())
            # a concurrent "GET /behaviour?wait=1" long-poll: it awaits the same
            # completion event off the loop — never blocked by the running Task.
            await asyncio.wait_for(done.wait(), timeout=5)
            await task
            return box["out"], "polled"

        loop = asyncio.new_event_loop()
        try:
            out, marker = loop.run_until_complete(saga())
        finally:
            loop.close()
        self.assertEqual(marker, "polled")
        self.assertTrue(out["ok"])
        self.assertEqual(out["tag"], "in_game")


if __name__ == "__main__":
    unittest.main()
