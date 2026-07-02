#!/usr/bin/env python3
"""Service-level IntentBoard API tests (core/service.py) — the GET/POST /intents
handlers over the PERSISTENT per-instance board.

These poke the module-level handlers directly (they are pure dict ops on module
state, not device work), seeding the module globals (`_intent_board` / `_behaviour`)
by hand to model "a simple routine is / isn't running". No HTTP, no asyncio loop, no
device. The module globals are private (`_`-prefixed), so we read/write them via
getattr/setattr (the dynamic seam pyright's reportPrivateUsage does not flag) through
the tiny `_g`/`_s` helpers. Covers the always-visible / settable-anytime contract:
  * the board is seeded EAGERLY at import + NEVER nulled, so GET /intents ALWAYS
    returns the 3 intents (status pending + running:false when no routine is live).
  * POST /intents flips enabled ANYTIME (before/during/after a run) and persists it;
    only an UNKNOWN intent 400s (no None/409 gates anymore).
  * _start_simple PRESERVES a disabled intent across a (re)fire (resets status only,
    not enabled).

    .venv/bin/python -m unittest discover -s lib/service/tests
"""
from __future__ import annotations

import os
import sys
import unittest
from typing import Any, cast

_SVC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SVC not in sys.path:
    sys.path.insert(0, _SVC)

from core import service  # noqa: E402
from core.engine.routine import IntentBoard  # noqa: E402
from core.sfctl import JSON  # noqa: E402


def _g(attr: str) -> Any:
    """Read a (private) module global / handler by name — the getattr seam keeps the
    test pyright-strict clean (reportPrivateUsage doesn't flag dynamic access)."""
    return getattr(service, attr)


def _s(attr: str, value: Any) -> None:
    setattr(service, attr, value)


# The handlers + the running predicate, resolved dynamically (so reportPrivateUsage
# doesn't flag the private names) with their real signatures restored via cast.
def _post(body: JSON) -> tuple[int, JSON]:
    return cast("tuple[int, JSON]", _g("_intents_post")(body))


def _get() -> tuple[int, JSON]:
    return cast("tuple[int, JSON]", _g("_intents_get")())


def _running() -> bool:
    return cast(bool, _g("_routine_running")())


def _job(name: str, state: str) -> dict[str, Any]:
    return {"id": f"{name}-1", "name": name, "state": state, "outcome": None}


_NAMES = ["share", "pick", "send_money"]


class IntentsApiTest(unittest.TestCase):
    """The /intents handlers over the PERSISTENT, always-seeded per-instance board."""

    def setUp(self) -> None:
        # snapshot + restore the module globals these handlers read/write.
        self._board = _g("_intent_board")
        self._beh = _g("_behaviour")
        self.addCleanup(lambda: (_s("_intent_board", self._board),
                                 _s("_behaviour", self._beh)))

    def _seed(self, names: list[str]) -> IntentBoard:
        """A persistent board (no routine live) — the steady state after import."""
        board = IntentBoard.seed(names)
        _s("_intent_board", board)
        _s("_behaviour", None)
        return board

    def _live(self, names: list[str]) -> IntentBoard:
        board = IntentBoard.seed(names)
        _s("_intent_board", board)
        _s("_behaviour", _job("simple", "running"))
        return board

    # ---- POST /intents -------------------------------------------------------
    def test_post_flips_when_no_routine_running(self) -> None:
        # the whole point: a toggle is accepted + persisted even with no live routine.
        board = self._seed(_NAMES)
        code, body = _post({"name": "share", "enabled": False})
        self.assertEqual(code, 200)
        self.assertFalse(board.enabled["share"])     # persisted on the board
        self.assertFalse(body["enabled"])

    def test_post_flips_when_other_behaviour_running(self) -> None:
        # a non-simple driver holds the slot: the per-instance toggle still flips.
        board = self._seed(_NAMES)
        _s("_behaviour", _job("routine", "running"))
        code, _ = _post({"name": "pick", "enabled": False})
        self.assertEqual(code, 200)
        self.assertFalse(board.enabled["pick"])

    def test_post_400_unknown_intent(self) -> None:
        self._live(_NAMES)
        code, _ = _post({"name": "nope", "enabled": False})
        self.assertEqual(code, 400)

    def test_post_flips_enabled_when_live(self) -> None:
        board = self._live(_NAMES)
        code, body = _post({"name": "send_money", "enabled": False})
        self.assertEqual(code, 200)
        self.assertFalse(board.enabled["send_money"])
        self.assertFalse(body["enabled"])

    # ---- GET /intents --------------------------------------------------------
    def test_get_reports_intents_when_not_running(self) -> None:
        # the always-seeded board: GET returns the 3 intents + running:false.
        self._seed(_NAMES)
        code, body = _get()
        self.assertEqual(code, 200)
        self.assertFalse(body["running"])
        rows = cast("list[JSON]", body["intents"])
        self.assertEqual([r["name"] for r in rows], _NAMES)
        self.assertTrue(all(r["status"] == "pending" for r in rows))

    def test_get_reports_rows_and_running(self) -> None:
        self._live(_NAMES)
        code, body = _get()
        self.assertEqual(code, 200)
        self.assertTrue(body["running"])
        names = [r["name"] for r in cast("list[JSON]", body["intents"])]
        self.assertEqual(names, _NAMES)

    def test_routine_running_only_for_simple(self) -> None:
        # a DIFFERENT behaviour running (not simple) must read running:false.
        _s("_intent_board", IntentBoard.seed(["share"]))
        _s("_behaviour", _job("routine", "running"))
        self.assertFalse(_running())

    # ---- _start_simple preserves enabled across a (re)fire -------------------
    def test_reset_status_preserves_disabled(self) -> None:
        # the crux: firing simple resets STATUS but must NOT re-enable a disabled
        # intent. reset_status is exactly what _start_simple calls on the persistent
        # board, so exercise it directly (no asyncio/device needed).
        board = self._seed(_NAMES)
        board.set_enabled("share", False)            # operator disabled it
        board.status["share"] = "disabled"
        board.meta["share"]["count"] = 7             # stale from a prior run
        board.reset_status(_NAMES)
        self.assertFalse(board.enabled["share"])     # PRESERVED, not re-enabled
        self.assertEqual(board.status["share"], "pending")   # status reset
        self.assertEqual(board.meta["share"]["count"], 0)    # meta zeroed
        # the untouched intents stay enabled with fresh status.
        self.assertTrue(board.enabled["pick"])
        self.assertEqual(board.status["pick"], "pending")

    def test_persists_across_start_stop_start(self) -> None:
        # disable -> simulate a run start/stop (reset_status on each start) -> the flag
        # survives both fires (the board object is never replaced).
        board = self._seed(_NAMES)
        _post({"name": "send_money", "enabled": False})
        board.reset_status(_NAMES)                    # start #1
        self.assertFalse(board.enabled["send_money"])
        board.reset_status(_NAMES)                    # start #2
        self.assertFalse(board.enabled["send_money"])


def _hero_post(body: JSON) -> tuple[int, JSON]:
    return cast("tuple[int, JSON]", _g("_hero_post")(body))


class HeroApiTest(unittest.TestCase):
    """POST /hero sets the persistent per-instance SIMPLE hero (validated against the
    coupler's pickable roster); GET /intents reports the selection + the roster."""

    def setUp(self) -> None:
        self._hero = _g("_simple_hero")
        self._board = _g("_intent_board")
        self.addCleanup(lambda: (_s("_simple_hero", self._hero),
                                 _s("_intent_board", self._board)))
        _s("_intent_board", IntentBoard.seed(_NAMES))

    def test_get_reports_hero_and_roster(self) -> None:
        _s("_simple_hero", "frog")
        _, body = _get()
        self.assertEqual(body["hero"], "frog")
        self.assertIn("admiral", body["heroes"])     # the pickable roster is surfaced

    def test_post_sets_a_valid_hero(self) -> None:
        code, body = _hero_post({"hero": "admiral"})
        self.assertEqual(code, 200)
        self.assertEqual(body["hero"], "admiral")
        self.assertEqual(_g("_simple_hero"), "admiral")
        # and it shows on the next GET
        _, view = _get()
        self.assertEqual(view["hero"], "admiral")

    def test_post_rejects_unknown_hero(self) -> None:
        _s("_simple_hero", "frog")
        code, _body = _hero_post({"hero": "nobody"})
        self.assertEqual(code, 400)
        self.assertEqual(_g("_simple_hero"), "frog")  # unchanged on a bad hero


def _resolve_default_hero() -> str:
    return cast(str, _g("_resolve_default_hero")())


class _FakeCoupler:
    """A minimal stand-in exposing only what _resolve_default_hero reads (the
    Coupler Protocol's pickable_heroes) — no anchors/device, so plain data."""

    def __init__(self, heroes: list[str]) -> None:
        self._heroes = heroes

    def pickable_heroes(self) -> list[str]:
        return self._heroes


class DefaultHeroResolutionTest(unittest.TestCase):
    """_resolve_default_hero (SIMPLE_DEFAULT_HERO's source, and the hero threaded
    into /decide + /act now that core.coupler.Coupler.decide dropped its "frog"
    Protocol default): SF_SIMPLE_HERO overrides when set; else the coupler's
    pickable_heroes() first entry; "" (never an invented name) when the app has no
    hero concept (empty roster) — the empty-string sentinel is what lets
    simple_routine_rules("")/policy.decide degrade gracefully (no cast decisions)
    instead of crashing on an unknown hero."""

    def setUp(self) -> None:
        self._coupler = _g("_coupler")
        self._env = os.environ.get("SF_SIMPLE_HERO")
        self.addCleanup(self._restore)

    def _restore(self) -> None:
        _s("_coupler", self._coupler)
        if self._env is None:
            os.environ.pop("SF_SIMPLE_HERO", None)
        else:
            os.environ["SF_SIMPLE_HERO"] = self._env

    def test_first_pickable_hero_is_default(self) -> None:
        os.environ.pop("SF_SIMPLE_HERO", None)
        _s("_coupler", _FakeCoupler(["thief", "frog"]))
        self.assertEqual(_resolve_default_hero(), "thief")

    def test_empty_roster_never_invents_a_hero(self) -> None:
        os.environ.pop("SF_SIMPLE_HERO", None)
        _s("_coupler", _FakeCoupler([]))
        self.assertEqual(_resolve_default_hero(), "")

    def test_env_override_wins_over_roster(self) -> None:
        os.environ["SF_SIMPLE_HERO"] = "admiral"
        _s("_coupler", _FakeCoupler(["thief", "frog"]))
        self.assertEqual(_resolve_default_hero(), "admiral")


if __name__ == "__main__":
    unittest.main()
