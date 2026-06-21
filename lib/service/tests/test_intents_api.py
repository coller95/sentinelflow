#!/usr/bin/env python3
"""Service-level IntentBoard API tests (core/service.py) — the GET/POST /intents
handlers + their gating on a LIVE simple routine.

These poke the module-level handlers directly (they are pure dict ops on module
state, not device work), seeding the module globals (`_intent_board` / `_behaviour`)
by hand to model "a simple routine is / isn't running". No HTTP, no asyncio loop, no
device. The module globals are private (`_`-prefixed), so we read/write them via
getattr/setattr (the dynamic seam pyright's reportPrivateUsage does not flag) through
the tiny `_g`/`_s` helpers. Covers the review-confirmed Stage-1 fixes:
  * POST /intents 409s when no LIVE simple routine (a stopped/finished board must not
    silently 'succeed' — the toggle would reach no loop).
  * POST /intents 400s with no board / an unknown intent; 200 + flip when live.
  * GET /intents reflects enabled/status/running and an empty board cleanly.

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


class IntentsApiTest(unittest.TestCase):
    """The /intents handlers gate on a LIVE simple routine + the seeded board."""

    def setUp(self) -> None:
        # snapshot + restore the module globals these handlers read/write.
        self._board = _g("_intent_board")
        self._beh = _g("_behaviour")
        self.addCleanup(lambda: (_s("_intent_board", self._board),
                                 _s("_behaviour", self._beh)))

    def _live(self, names: list[str]) -> IntentBoard:
        board = IntentBoard.seed(names)
        _s("_intent_board", board)
        _s("_behaviour", _job("simple", "running"))
        return board

    # ---- POST /intents -------------------------------------------------------
    def test_post_400_when_no_board(self) -> None:
        _s("_intent_board", None)
        _s("_behaviour", None)
        code, _ = _post({"name": "share", "enabled": False})
        self.assertEqual(code, 400)

    def test_post_409_when_routine_not_live(self) -> None:
        # a board exists (a prior simple run) but the routine has FINISHED -> the toggle
        # reaches no loop, so POST /intents must 409, not silently succeed.
        board = IntentBoard.seed(["share", "pick", "send_money"])
        _s("_intent_board", board)
        _s("_behaviour", _job("simple", "done"))
        code, body = _post({"name": "share", "enabled": False})
        self.assertEqual(code, 409)
        self.assertIn("error", body)
        self.assertTrue(board.enabled["share"])      # NOT flipped (write rejected)

    def test_post_400_unknown_intent(self) -> None:
        self._live(["share", "pick", "send_money"])
        code, _ = _post({"name": "nope", "enabled": False})
        self.assertEqual(code, 400)

    def test_post_flips_enabled_when_live(self) -> None:
        board = self._live(["share", "pick", "send_money"])
        code, body = _post({"name": "send_money", "enabled": False})
        self.assertEqual(code, 200)
        self.assertFalse(board.enabled["send_money"])
        self.assertFalse(body["enabled"])

    # ---- GET /intents --------------------------------------------------------
    def test_get_empty_board_is_200_not_running(self) -> None:
        _s("_intent_board", None)
        _s("_behaviour", None)
        code, body = _get()
        self.assertEqual(code, 200)
        self.assertEqual(body["intents"], [])
        self.assertFalse(body["running"])

    def test_get_reports_rows_and_running(self) -> None:
        self._live(["share", "pick", "send_money"])
        code, body = _get()
        self.assertEqual(code, 200)
        self.assertTrue(body["running"])
        names = [r["name"] for r in cast("list[JSON]", body["intents"])]
        self.assertEqual(names, ["share", "pick", "send_money"])

    def test_routine_running_only_for_simple(self) -> None:
        # a DIFFERENT behaviour running (not simple) must read running:false.
        _s("_intent_board", IntentBoard.seed(["share"]))
        _s("_behaviour", _job("routine", "running"))
        self.assertFalse(_running())


if __name__ == "__main__":
    unittest.main()
