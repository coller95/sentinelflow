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

from typing import cast  # noqa: E402

from core.fleet import FleetClient  # noqa: E402
from core.sfctl import JSON, InstanceClient  # noqa: E402


class FakeClient:
    """Structurally an InstanceClient: name + get_json. Serves scripted /phase and
    /behaviour; raising on /phase simulates a down service."""

    def __init__(self, name: str, phase: str | None, behaviour: str | None = None,
                 down: bool = False) -> None:
        self.name = name
        self._phase = phase
        self._beh = behaviour
        self._down = down

    def get_json(self, path: str, timeout: float = 90) -> JSON:
        if self._down:
            raise ConnectionError("service down")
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


if __name__ == "__main__":
    unittest.main()
