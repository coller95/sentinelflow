#!/usr/bin/env python3
"""Unit tests for the daemon brain's orchestration spawns (core/controller.py).

The Controller is the daemon's action layer: its play/recon/offline methods each
fire-and-forget a detached `run.py <plan>` via the module-level `_spawn`. No live
game and no real subprocess — we monkeypatch `controller._spawn` to capture the
argv, then assert each method spawns the CORRECT plan name with the roster args in
the right positional order (host ho join jo). offline must spawn `play` (NOT recon),
recon must spawn `recon`, and the single-instance autopilot must spawn `game <name>`
— these are distinct entrypoints and must not collide.

    .venv/bin/python -m unittest discover -s lib/service/tests
"""
from __future__ import annotations

import importlib
import os
import sys
import unittest
import urllib.error
from typing import cast
from unittest import mock

_SVC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SVC not in sys.path:
    sys.path.insert(0, _SVC)

from core import controller as ctl_mod  # noqa: E402
from core.controller import PY, RUN, Controller  # noqa: E402
from core.fleet import FleetClient  # noqa: E402
from core.sfctl import JSON  # noqa: E402


class _FakeClient:
    """A stub InstanceClient: records get_json/post calls. `down` raises OSError on
    every call (a genuine failure — connection refused). `raise_code` instead raises an
    HTTPError with that status (e.g. 409 already-running) so the controller's narrow
    409-tolerance vs propagate-everything-else can be exercised distinctly."""
    def __init__(self, name: str, *, down: bool = False,
                 raise_code: int | None = None) -> None:
        self.name = name
        self.down = down
        self.raise_code = raise_code
        self.posts: list[tuple[str, JSON]] = []
        self.gets: list[str] = []

    def _maybe_raise(self) -> None:
        if self.raise_code is not None:
            raise urllib.error.HTTPError(
                "http://x", self.raise_code, "stub", {}, None)  # type: ignore[arg-type]
        if self.down:
            raise OSError("instance down")

    def get_json(self, path: str, timeout: float = 90) -> JSON:
        self.gets.append(path)
        self._maybe_raise()
        return {"intents": [{"name": "share", "enabled": True, "status": "done"}],
                "running": True, "_name": self.name}

    def post(self, path: str, body: JSON, timeout: float = 90) -> JSON:
        self.posts.append((path, body))
        self._maybe_raise()
        return {"ok": True}


class _FakeFleet:
    """A stub FleetClient: a fixed name list + a memoized _FakeClient each. `down`
    names raise OSError on every call (controller fan-out must swallow them); `codes`
    maps a name -> an HTTPError status it raises instead (e.g. 409)."""
    def __init__(self, names: list[str], down: set[str] | None = None,
                 codes: dict[str, int] | None = None) -> None:
        self._names = names
        self._down = down or set()
        self._codes = codes or {}
        self._clients: dict[str, _FakeClient] = {}

    def names(self) -> list[str]:
        return list(self._names)

    def client(self, name: str) -> _FakeClient:
        c = self._clients.get(name)
        if c is None:
            c = _FakeClient(name, down=name in self._down,
                            raise_code=self._codes.get(name))
            self._clients[name] = c
        return c


class SpawnCaptureTest(unittest.TestCase):
    """Each orchestration method spawns the right detached `run.py <plan> ...`."""

    def setUp(self) -> None:
        self._calls: list[list[str]] = []
        # patch the module-level _spawn by NAME (string) so the private fire-and-
        # forget never launches a real subprocess — capture the argv it was given.
        patcher = mock.patch.object(ctl_mod, "_spawn",
                                    side_effect=self._calls.append)
        patcher.start()
        self.addCleanup(patcher.stop)
        # no FleetClient I/O is exercised by these methods.
        self.ctl = Controller(fleet=None)

    def test_offline_spawns_play_plan(self) -> None:
        self.ctl.offline(["sf1", "11", "sf2", "12"])
        self.assertEqual(self._calls,
                         [[PY, RUN, "play", "sf1", "11", "sf2", "12"]])

    def test_recon_spawns_recon_plan(self) -> None:
        self.ctl.recon(["sf1", "11", "sf2", "12"])
        self.assertEqual(self._calls,
                         [[PY, RUN, "recon", "sf1", "11", "sf2", "12"]])

    def test_recon_omits_missing_trailing_args(self) -> None:
        # a partial (but contiguous) roster prefix is spawned AS GIVEN — no
        # daemon-side sf1/11/sf2/12 defaulting; run.py's own argv defaults fill
        # in whatever's left off.
        self.ctl.recon(["sf1"])
        self.assertEqual(self._calls, [[PY, RUN, "recon", "sf1"]])
        self._calls.clear()
        self.ctl.recon([])
        self.assertEqual(self._calls, [[PY, RUN, "recon"]])

    def test_play_spawns_single_instance_game(self) -> None:
        self.ctl.play("sf3")
        self.assertEqual(self._calls, [[PY, RUN, "game", "sf3"]])

    def test_offline_and_recon_are_distinct_plans(self) -> None:
        # offline (self-host autonomous) must NOT collide with recon (host+join).
        self.ctl.offline(["a", "1", "b", "2"])
        self.ctl.recon(["a", "1", "b", "2"])
        plans = [c[2] for c in self._calls]
        self.assertEqual(plans, ["play", "recon"])


class IntentFanoutTest(unittest.TestCase):
    """The Stage-1 IntentBoard fan-out: intents/toggle proxy ONE instance; toggle_all/
    simple_all fan out to EVERY live instance and SWALLOW per-instance errors (a down
    instance must not fail the fleet-wide call). The fleet + client are stubbed (no
    HTTP); we assert the proxied path + body and the error-swallowing."""

    def _ctl(self, names: list[str], down: set[str] | None = None,
             codes: dict[str, int] | None = None) -> tuple[Controller, _FakeFleet]:
        fleet = _FakeFleet(names, down, codes)
        ctl = Controller(fleet=cast(FleetClient, fleet))
        return ctl, fleet

    def test_intents_proxies_get(self) -> None:
        ctl, fleet = self._ctl(["sf1"])
        out = ctl.intents("sf1")
        self.assertEqual(fleet.client("sf1").gets, ["/intents"])
        self.assertEqual(out["_name"], "sf1")
        self.assertTrue(out["running"])

    def test_toggle_proxies_post_with_name_and_enabled(self) -> None:
        ctl, fleet = self._ctl(["sf1"])
        ctl.toggle("sf1", "send_money", False)
        self.assertEqual(fleet.client("sf1").posts,
                         [("/intents", {"name": "send_money", "enabled": False})])

    def test_toggle_all_fans_out_to_every_instance(self) -> None:
        ctl, fleet = self._ctl(["sf1", "sf2"])
        ctl.toggle_all("share", True)
        for n in ("sf1", "sf2"):
            self.assertEqual(fleet.client(n).posts,
                             [("/intents", {"name": "share", "enabled": True})])

    def test_toggle_all_swallows_a_down_instance(self) -> None:
        # sf2 is down (its post raises) — toggle_all must not propagate; sf1 still gets it.
        ctl, fleet = self._ctl(["sf1", "sf2"], down={"sf2"})
        ctl.toggle_all("pick", False)              # must not raise
        self.assertEqual(fleet.client("sf1").posts,
                         [("/intents", {"name": "pick", "enabled": False})])

    def test_toggle_all_continues_past_a_down_FIRST_instance(self) -> None:
        # the down instance is iterated FIRST (down={"sf1"}, names ["sf1","sf2"]): the
        # fan-out must still reach sf2 (a concurrent/continue fan-out, not an abort on
        # the first failure). sf1's post is ATTEMPTED (recorded) then raises -> swallowed;
        # sf2 still gets the toggle. The bug this guards: a sequential abort on sf1's
        # failure that never reaches sf2.
        ctl, fleet = self._ctl(["sf1", "sf2"], down={"sf1"})
        ctl.toggle_all("share", True)              # must not raise
        # sf1 was attempted (the down raise was swallowed), and crucially sf2 still got it.
        self.assertEqual(fleet.client("sf2").posts,
                         [("/intents", {"name": "share", "enabled": True})])

    def test_set_hero_proxies_post_hero(self) -> None:
        ctl, fleet = self._ctl(["sf1"])
        ctl.set_hero("sf1", "admiral")
        self.assertEqual(fleet.client("sf1").posts, [("/hero", {"hero": "admiral"})])

    def test_simple_proxies_behaviour_simple(self) -> None:
        ctl, fleet = self._ctl(["sf1"])
        ctl.simple("sf1")
        self.assertEqual(fleet.client("sf1").posts, [("/behaviour", {"name": "simple"})])

    def test_simple_tolerates_a_409(self) -> None:
        # a 409 (simple already live) is BENIGN — simple() swallows it, no raise.
        ctl, _ = self._ctl(["sf1"], codes={"sf1": 409})
        ctl.simple("sf1")                           # must not raise

    def test_simple_propagates_a_genuine_failure(self) -> None:
        # a genuine failure (down -> OSError, or a non-409 HTTPError) PROPAGATES from
        # the single-instance simple() so /api/simple?name=N surfaces it (502).
        ctl, _ = self._ctl(["sf1"], down={"sf1"})
        with self.assertRaises(OSError):
            ctl.simple("sf1")
        ctl2, _ = self._ctl(["sf2"], codes={"sf2": 500})
        with self.assertRaises(urllib.error.HTTPError):
            ctl2.simple("sf2")

    def test_simple_all_fires_on_every_instance(self) -> None:
        ctl, fleet = self._ctl(["sf1", "sf2"])
        ctl.simple_all()
        for n in ("sf1", "sf2"):
            self.assertEqual(fleet.client(n).posts, [("/behaviour", {"name": "simple"})])

    def test_simple_all_swallows_a_down_instance(self) -> None:
        # the FLEET-wide fire swallows EVERYTHING (a down instance must not fail the
        # whole "start simple (all)" click) — unlike the single-instance simple().
        ctl, fleet = self._ctl(["sf1", "sf2"], down={"sf1"})
        ctl.simple_all()                             # must not raise
        self.assertEqual(fleet.client("sf2").posts, [("/behaviour", {"name": "simple"})])


class RunPathResolutionTest(unittest.TestCase):
    """RUN resolves the spawned CLI entry off SF_APP (default wc3) — the SAME
    convention service.py's own SF_APP resolution uses — never hardcoded to
    apps/wc3/run.py. RUN is computed at controller.py's import time, so exercising
    a different SF_APP means reloading the module; tearDown always reloads back to
    the unset-SF_APP state so later tests (which import RUN once, at file load)
    keep seeing the module's default-app RUN."""

    def tearDown(self) -> None:
        os.environ.pop("SF_APP", None)
        importlib.reload(ctl_mod)            # restore the default-app RUN

    def test_sf_app_env_selects_the_app_dir(self) -> None:
        os.environ["SF_APP"] = "other"
        importlib.reload(ctl_mod)
        self.assertTrue(
            ctl_mod.RUN.endswith(os.path.join("apps", "other", "run.py")),
            ctl_mod.RUN)

    def test_default_sf_app_is_wc3(self) -> None:
        os.environ.pop("SF_APP", None)
        importlib.reload(ctl_mod)
        self.assertTrue(
            ctl_mod.RUN.endswith(os.path.join("apps", "wc3", "run.py")),
            ctl_mod.RUN)


if __name__ == "__main__":
    unittest.main()
