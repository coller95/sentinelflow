#!/usr/bin/env python3
"""Unit tests for FleetClient (core/fleet.py) — the multi-instance fan-out.

No live services: we inject fake InstanceClients (FleetClient.client lazily
caches per name, so pre-seeding _clients bypasses the network) and a pinned name
list, then assert the concurrent status() gathers one row per instance, with an
unreachable instance reported up:False rather than crashing the whole fan-out.

    .venv/bin/python -m unittest discover -s lib/service/tests
"""
from __future__ import annotations

import os
import sys
import unittest

_SVC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SVC not in sys.path:
    sys.path.insert(0, _SVC)

import tempfile  # noqa: E402
import time  # noqa: E402
import urllib.error  # noqa: E402
from typing import cast  # noqa: E402

from core import fleet as fleet_mod  # noqa: E402
from core.fleet import FleetClient  # noqa: E402
from core.sfctl import JSON, InstanceClient  # noqa: E402


class FakeClient:
    """Structurally an InstanceClient: name + get_json. Serves scripted /phase and
    /behaviour; raising on /phase simulates a down service. `down_exc` picks WHICH
    exception the down probe raises (default a plain ConnectionError, itself an
    OSError subclass — a "refused"-shaped failure); pass a TimeoutError to exercise
    the "never prune a slow instance" path."""

    def __init__(self, name: str, phase: str | None, behaviour: str | None = None,
                 down: bool = False, down_exc: Exception | None = None) -> None:
        self.name = name
        self._phase = phase
        self._beh = behaviour
        self._down = down
        self._down_exc = down_exc if down_exc is not None else ConnectionError("service down")

    def get_json(self, path: str, timeout: float = 90) -> JSON:
        if self._down:
            raise self._down_exc
        if path == "/phase":
            return {"phase": self._phase, "score": 0.99}
        if path == "/behaviour":
            return {"name": self._beh, "state": "running" if self._beh else None}
        raise AssertionError(f"unexpected {path}")


def _fleet(*clients: FakeClient) -> FleetClient:
    f = FleetClient(names=[c.name for c in clients])
    for c in clients:
        f._clients[c.name] = cast(InstanceClient, c)  # pyright: ignore[reportPrivateUsage]
    return f


class FleetStatusTest(unittest.TestCase):
    def test_status_one_row_per_instance_in_name_order(self) -> None:
        f = _fleet(FakeClient("sf1", "in_game", "cast"),
                   FakeClient("sf2", "lobby"))
        rows = f.status()
        self.assertEqual([r["name"] for r in rows], ["sf1", "sf2"])
        self.assertEqual(rows[0]["phase"], "in_game")
        self.assertEqual(rows[0]["behaviour"], "cast")
        self.assertEqual(rows[0]["behaviour_state"], "running")
        self.assertTrue(all(r["up"] for r in rows))

    def test_down_instance_reported_not_crashing(self) -> None:
        f = _fleet(FakeClient("sf1", "in_game"),
                   FakeClient("sf2", None, down=True))
        rows = {r["name"]: r for r in f.status()}
        self.assertTrue(rows["sf1"]["up"])
        self.assertFalse(rows["sf2"]["up"])
        self.assertIn("error", rows["sf2"])

    def test_empty_fleet(self) -> None:
        self.assertEqual(FleetClient(names=[]).status(), [])

    def test_names_pinned_vs_discovered(self) -> None:
        # a pinned list is returned verbatim (no filesystem discovery).
        self.assertEqual(FleetClient(names=["a", "b"]).names(), ["a", "b"])

    def test_client_is_cached(self) -> None:
        f = FleetClient(names=["sf1"])
        c1 = f.client("sf1")
        self.assertIs(c1, f.client("sf1"))


class RefusedClassifyTest(unittest.TestCase):
    """_is_refused: the gate deciding which probe failures are prune-eligible —
    "definitely gone" (refused/reset/no-route) yes, a mere timeout never."""

    def test_connection_refused_is_refused(self) -> None:
        self.assertTrue(fleet_mod._is_refused(  # pyright: ignore[reportPrivateUsage]
            ConnectionRefusedError("refused")))

    def test_timeout_is_never_refused(self) -> None:
        self.assertFalse(fleet_mod._is_refused(  # pyright: ignore[reportPrivateUsage]
            TimeoutError("timed out")))

    def test_urlerror_wrapping_refused_is_refused(self) -> None:
        # urllib wraps the real socket error in .reason; the classifier must
        # unwrap it rather than keying off the URLError itself.
        e = urllib.error.URLError(ConnectionRefusedError("refused"))
        self.assertTrue(fleet_mod._is_refused(e))  # pyright: ignore[reportPrivateUsage]

    def test_urlerror_wrapping_timeout_is_never_refused(self) -> None:
        e = urllib.error.URLError(TimeoutError("timed out"))
        self.assertFalse(fleet_mod._is_refused(e))  # pyright: ignore[reportPrivateUsage]

    def test_httperror_is_never_refused(self) -> None:
        # the service replied with a real HTTP status -> definitely reachable.
        e = urllib.error.HTTPError("http://x", 500, "boom", {}, None)  # type: ignore[arg-type]
        self.assertFalse(fleet_mod._is_refused(e))  # pyright: ignore[reportPrivateUsage]


class PruneIfDeadTest(unittest.TestCase):
    """_prune_if_dead: the file-level grace-window decision. Deterministic via an
    injectable clock (`now=`) + os.utime'd mtimes — no real sleeps, no reliance on
    wall-clock timing. URL_DIR is monkeypatched to an isolated tmp dir per test."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_url_dir = fleet_mod.URL_DIR
        fleet_mod.URL_DIR = self._tmp.name

    def tearDown(self) -> None:
        fleet_mod.URL_DIR = self._orig_url_dir
        self._tmp.cleanup()

    def _touch(self, name: str, mtime: float) -> str:
        path = os.path.join(self._tmp.name, f"sf-{name}.url")
        with open(path, "w") as fh:
            fh.write("http://10.0.0.9:8080")
        os.utime(path, (mtime, mtime))
        return path

    def test_stale_file_refused_probe_gets_pruned(self) -> None:
        path = self._touch("sf9", mtime=1_000.0)
        fleet_mod._prune_if_dead(  # pyright: ignore[reportPrivateUsage]
            "sf9", ConnectionRefusedError("refused"),
            now=1_000.0 + fleet_mod.STALE_SECS + 1)
        self.assertFalse(os.path.exists(path))

    def test_fresh_file_refused_probe_survives(self) -> None:
        # well within the grace window (a booting/reloading instance) -> kept.
        path = self._touch("sf9", mtime=1_000.0)
        fleet_mod._prune_if_dead(  # pyright: ignore[reportPrivateUsage]
            "sf9", ConnectionRefusedError("refused"), now=1_000.0 + 5)
        self.assertTrue(os.path.exists(path))

    def test_stale_file_timeout_probe_never_pruned(self) -> None:
        # however stale, a timeout alone must never prune a busy-but-alive instance.
        path = self._touch("sf9", mtime=0.0)
        fleet_mod._prune_if_dead(  # pyright: ignore[reportPrivateUsage]
            "sf9", TimeoutError("timed out"), now=fleet_mod.STALE_SECS * 100)
        self.assertTrue(os.path.exists(path))

    def test_missing_file_swallowed_no_crash(self) -> None:
        # os.stat on a nonexistent file raises FileNotFoundError; must not propagate.
        fleet_mod._prune_if_dead(  # pyright: ignore[reportPrivateUsage]
            "ghost", ConnectionRefusedError("refused"), now=10 ** 9)

    def test_status_end_to_end_prunes_stale_dead_instance(self) -> None:
        # the real path: status() on a refused+stale instance removes its file too
        # (epoch-0 mtime is stale under any sane grace window vs the real clock —
        # deterministic without mocking time.time).
        path = self._touch("sf9", mtime=0.0)
        f = _fleet(FakeClient("sf9", None, down=True,
                               down_exc=ConnectionRefusedError("refused")))
        rows = f.status()
        self.assertFalse(rows[0]["up"])
        self.assertFalse(os.path.exists(path))

    def test_status_end_to_end_survives_fresh_file(self) -> None:
        path = self._touch("sf9", mtime=time.time())
        f = _fleet(FakeClient("sf9", None, down=True,
                               down_exc=ConnectionRefusedError("refused")))
        rows = f.status()
        self.assertFalse(rows[0]["up"])
        self.assertTrue(os.path.exists(path))


if __name__ == "__main__":
    unittest.main()
