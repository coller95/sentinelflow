#!/usr/bin/env python3
"""Unit tests for the dashboard's roster-argv parsing (core/daemon.py).

/api/recon and /api/offline take host/ho/join/jo as an OPTIONAL, CONTIGUOUS
positional prefix — the daemon must not duplicate run.py's own sf1/11/sf2/12
argv defaults, so a query param omitted from the TAIL is simply left out of the
spawned roster; a GAP (a later param set without an earlier one) can't be
expressed positionally and must be rejected with a 400. Exercised over real HTTP
(a ThreadingHTTPServer on an ephemeral port) against the actual Handler, with the
module-level Controller (`daemon._CTL`) monkeypatched so nothing real spawns.

    .venv/bin/python -m unittest discover -s lib/service/tests
"""
from __future__ import annotations

import json
import os
import sys
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from threading import Thread
from unittest import mock

_SVC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SVC not in sys.path:
    sys.path.insert(0, _SVC)

from core import daemon  # noqa: E402


class _FakeController:
    """Records recon/offline roster calls; every other Controller method the
    Handler might touch is unused by these tests."""
    def __init__(self) -> None:
        self.recon_calls: list[list[str]] = []
        self.offline_calls: list[list[str]] = []

    def recon(self, roster: list[str]) -> None:
        self.recon_calls.append(roster)

    def offline(self, roster: list[str]) -> None:
        self.offline_calls.append(roster)


class RosterArgvHttpTest(unittest.TestCase):
    """Drives the real Handler over HTTP so the roster-prefix parsing is verified
    through the actual route, not a reimplementation."""

    def setUp(self) -> None:
        # patch the module-level _CTL by NAME (string), the same discipline
        # test_controller.py uses for controller._spawn, so nothing real spawns.
        self.fake = _FakeController()
        patcher = mock.patch.object(daemon, "_CTL", self.fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), daemon.Handler)
        self.port = self.server.server_address[1]
        self.thread = Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def _post(self, path: str) -> tuple[int, dict[str, object]]:
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", method="POST")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_recon_no_params_spawns_empty_roster(self) -> None:
        code, body = self._post("/api/recon")
        self.assertEqual(code, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(self.fake.recon_calls, [[]])

    def test_recon_full_roster(self) -> None:
        code, _ = self._post("/api/recon?host=sf1&ho=11&join=sf2&jo=12")
        self.assertEqual(code, 200)
        self.assertEqual(self.fake.recon_calls, [["sf1", "11", "sf2", "12"]])

    def test_recon_contiguous_prefix(self) -> None:
        code, _ = self._post("/api/recon?host=sf3&ho=13")
        self.assertEqual(code, 200)
        self.assertEqual(self.fake.recon_calls, [["sf3", "13"]])

    def test_recon_gap_is_400(self) -> None:
        # jo given without host/ho/join — can't be expressed positionally.
        code, body = self._post("/api/recon?jo=12")
        self.assertEqual(code, 400)
        self.assertIn("error", body)
        self.assertEqual(self.fake.recon_calls, [])

    def test_recon_middle_gap_is_400(self) -> None:
        code, _ = self._post("/api/recon?host=sf1&join=sf2")   # ho missing
        self.assertEqual(code, 400)
        self.assertEqual(self.fake.recon_calls, [])

    def test_offline_no_params_spawns_empty_roster(self) -> None:
        code, body = self._post("/api/offline")
        self.assertEqual(code, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(self.fake.offline_calls, [[]])

    def test_offline_gap_is_400(self) -> None:
        code, _ = self._post("/api/offline?ho=11&join=sf2")   # host missing
        self.assertEqual(code, 400)
        self.assertEqual(self.fake.offline_calls, [])


if __name__ == "__main__":
    unittest.main()
