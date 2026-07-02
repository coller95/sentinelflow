#!/usr/bin/env python3
"""fleet.py — FleetClient: the multi-instance fan-out client (app-agnostic).

The control tier already has per-flow clients (orchestrate.py for recon, play.py
for the single-instance autopilot). A fleet dashboard needs the same thing one
level wider: read + drive N per-instance services AT ONCE. FleetClient is that
primitive — it discovers the live instances (the URL files each service writes),
holds one InstanceClient each, and fans out reads CONCURRENTLY (a slow/own service
must not stall the others) so a dashboard can render the whole fleet in one tick.

App-agnostic: it speaks only the generic service endpoints (/health, /phase,
/behaviour, /shot) — no WC3 knowledge. Control actions that ARE app-specific
(e.g. `sf play`) are invoked by the dashboard via the `sf` entrypoint, not here.
"""
from __future__ import annotations

import glob
import os
import time
from concurrent.futures import ThreadPoolExecutor

from core.sfctl import JSON, URL_DIR, InstanceClient

# STALE URL-FILE PRUNE. The url file is the ONLY signal discover() has that an
# instance exists; the sole code that ever removed one used to be launch.sh's
# graceful teardown trap (`cleanup()`, EXIT/INT/TERM) — a `kill -9`, an OOM, or a
# host crash skips that trap and leaves the file forever, so a dead instance
# stays a "live" fleet member until someone manually rm's it. _prune_if_dead
# below is a best-effort self-heal: on a probe failure that looks like the
# instance is DEFINITELY gone (see _is_refused) AND the file is older than this
# grace window, unlink it so the next discover() stops listing the corpse.
#
# Why a generous grace window is safe: the only two writers of a url file both
# give it a FRESH mtime exactly when an instance is legitimately transitioning —
# service.py (_serve) writes it once, early in boot, before it starts listening
# (so a boot-time "connection refused" always lands on a just-written, sub-second
# -old file); reload.sh unlinks-then-rewrites it on every `sf reload` (a hot-load
# that intentionally kills the service while the game stays up). Either case is
# well inside the window below, so only a file that has been refusing connections
# for the WHOLE window is pruned — never a booting or reloading instance.
STALE_SECS = float(os.environ.get("SF_URL_STALE_SECS", "240"))


def _is_refused(exc: Exception) -> bool:
    """PRUNE-ELIGIBLE classification: True only for a "definitely not there"
    transport failure (connection refused/reset, no route, host unreachable) —
    NEVER for a timeout. A timeout means the instance may simply be slow (the
    single device-worker thread can stall a response well past a short client
    timeout under heavy cv2/i3ipc work), so treating it as evidence of death
    would prune a live-but-busy instance — the one failure mode this function
    must never classify as prune-eligible. `urllib.error.URLError` (itself an
    OSError subclass) wraps the real socket error in `.reason`; unwrap it before
    checking (a bare OSError, e.g. from a FakeClient in tests, has no `.reason`
    and falls back to itself). An `HTTPError` (service reachable, replied with a
    real HTTP status) has a string `.reason`, not an OSError — correctly never
    prune-eligible."""
    reason = getattr(exc, "reason", exc)
    if isinstance(reason, TimeoutError):   # socket.timeout is TimeoutError since 3.10
        return False
    return isinstance(reason, OSError)     # refused/reset/no-route/unreachable/...


def _prune_if_dead(name: str, exc: Exception, now: float | None = None) -> None:
    """Best-effort: unlink `name`'s URL file so future discover() calls stop
    listing it, but ONLY when _is_refused(exc) AND the file's mtime is older
    than STALE_SECS (see the module comment above for why that combination is
    safe). Swallows every filesystem error (missing file, permission, race with
    another pruner) — this is a nicety layered on top of the existing status
    fan-out, never allowed to raise or slow it down for sibling instances.
    `now` is an injectable clock (tests only); production always reads the real
    wall clock at call time."""
    if not _is_refused(exc):
        return
    f = os.path.join(URL_DIR, f"sf-{name}.url")
    try:
        clock = now if now is not None else time.time()
        if clock - os.stat(f).st_mtime >= STALE_SECS:
            os.unlink(f)
    except OSError:
        pass


def discover() -> list[str]:
    """The names of UP instances — those whose service wrote a URL file to
    $XDG_RUNTIME_DIR/sf-<name>.url. Sorted. (Down/provisioned-but-not-running
    instances have no URL file; the dashboard can merge `sf list` if it wants
    those, but the live fleet is exactly the ones answering.)"""
    out: list[str] = []
    prefix, suffix = "sf-", ".url"
    for f in sorted(glob.glob(os.path.join(URL_DIR, f"{prefix}*{suffix}"))):
        b = os.path.basename(f)
        out.append(b[len(prefix):-len(suffix)])
    return out


class FleetClient:
    """N InstanceClients with concurrent fan-out. `names` pins a fixed set; None
    re-discovers the live instances on every call (so newly-booted ones appear and
    torn-down ones drop without restarting the dashboard)."""

    def __init__(self, names: list[str] | None = None) -> None:
        self._names = names
        self._clients: dict[str, InstanceClient] = {}

    def names(self) -> list[str]:
        return list(self._names) if self._names is not None else discover()

    def client(self, name: str) -> InstanceClient:
        c = self._clients.get(name)
        if c is None:
            c = InstanceClient(name)
            self._clients[name] = c
        return c

    def status(self, timeout: float = 5.0) -> list[JSON]:
        """One status row per live instance, gathered CONCURRENTLY: phase + current
        behaviour. An unreachable instance yields {up: False, error}. Ordered by
        name (stable display)."""
        names = self.names()
        if not names:
            return []

        def one(n: str) -> JSON:
            return self._one_status(n, timeout)

        with ThreadPoolExecutor(max_workers=len(names)) as ex:
            return list(ex.map(one, names))

    def _one_status(self, name: str, timeout: float) -> JSON:
        c = self.client(name)
        try:
            ph = c.get_json("/phase", timeout=timeout)
        except Exception as e:                       # service down / not yet up
            _prune_if_dead(name, e)      # best-effort self-heal; never raises
            return {"name": name, "up": False, "error": str(e)}
        beh_name: object = None
        beh_state: object = None
        try:
            beh = c.get_json("/behaviour", timeout=timeout)
            beh_name, beh_state = beh.get("name"), beh.get("state")
        except Exception:
            pass                                     # no behaviour yet — fine
        return {"name": name, "up": True,
                "phase": ph.get("phase"), "score": ph.get("score"),
                "behaviour": beh_name, "behaviour_state": beh_state}

    def shot(self, name: str, timeout: float = 10.0) -> bytes:
        """Proxy one instance's current frame (PNG bytes)."""
        return self.client(name).req("GET", "/shot", timeout=timeout).read()
