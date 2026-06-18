#!/usr/bin/env python3
"""orchestrate.py — the cross-instance recon orchestrator (Phase B).

This is the ONE flow that cannot live in a per-instance service: it coordinates
TWO services over the `br-sf` bridge, and the host's Start must come AFTER the
joiner is in (recon.sh's ordering spans both instances). A single instance's
service binds its own netns eth0 and knows only itself; it has no handle to the
peer's URL file and no business owning the peer's worker. The host process is the
only place with both URL files. So recon is a CLIENT of N services, owning no
devices.

Per design resolution #9 this is PLAIN SYNCHRONOUS: it owns no event loop and no
devices, it just sequences blocking HTTP to the two per-instance services via
`sfctl.InstanceClient` (the shared HTTP half). It lives ABOVE the per-instance
services — the only component that talks to BOTH instances.

It is a faithful port of `lib/scripts/recon.sh`:

  1. bring up both instances (shell out to `./sf up <name> <octet>` — infra).
  2. gate on each reaching `main_menu` (the boot gate: `sf up` is detached).
  3. drive the HOST to its lobby (the in-service `host` behaviour, goal=lobby).
  4. navigate the JOINER into the host's game (the in-service `join` behaviour;
     the LAN list isn't live, so the join behaviour itself does the bounce).
     Joining is VERIFIED — the joiner must have LEFT the `lan` screen before the
     host starts (recon.sh's `!lan` poll; the joiner lobby has no Start button so
     detect reads `unknown` — "joined" == "left lan").
  5. host STARTS (the in-service `start` behaviour); both load; poll both
     services' /phase until both read `in_game` (with a timeout).

Sequential ordering matters: the joiner must be IN before the host Starts (no
race) — mirrored exactly from recon.sh.

Invoked as `orchestrate.py [recon] [host hoct join joct]` (defaults
`sf1 11 sf2 12`); `sf recon` execs this. Exit 0 == both in_game.
"""
from __future__ import annotations

import os
import sys
import time
import subprocess
from typing import Optional, Protocol, cast

# add lib/service (the package root) so `from core.sfctl import ...` resolves
# whether we are run as a script or imported in a test.
_SVC = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # lib/service
if _SVC not in sys.path:
    sys.path.insert(0, _SVC)

from core.sfctl import InstanceClient, JSON  # noqa: E402

# repo root holds the `sf` entrypoint (lib/service -> ../.. -> repo root).
ROOT = os.path.dirname(os.path.dirname(_SVC))
SF = os.path.join(ROOT, "sf")

# Tunables (env-overridable, mirroring recon.sh's BOOT/JOIN/LOAD timeouts + POLL).
POLL = float(os.environ.get("POLL", "3"))               # seconds between phase polls
BOOT_TIMEOUT = float(os.environ.get("BOOT_TIMEOUT", "45"))   # `sf up` detached; WC3 boots ~18s
JOIN_TIMEOUT = float(os.environ.get("JOIN_TIMEOUT", "20"))   # joiner leaves `lan` within this
LOAD_TIMEOUT = float(os.environ.get("LOAD_TIMEOUT", "60"))   # map load -> in_game after Start

# tags that mean "still on the LAN screen / not joined" (recon.sh's `!lan` skips
# both lan and a transient dialog before counting the joiner as in).
NOT_JOINED = ("lan", "dialog")


class Client(Protocol):
    """The slice of InstanceClient the orchestrator drives — so a test can inject
    a fake without a live service. InstanceClient satisfies this structurally."""
    name: str

    def get_json(self, path: str, timeout: float = ...) -> JSON: ...
    def post(self, path: str, body: JSON, timeout: float = ...) -> JSON: ...


# the client factory is a module attribute so tests can monkeypatch it (replace
# InstanceClient construction with a fake) without a live URL file on disk.
def make_client(name: str) -> Client:
    return InstanceClient(name)


def _log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def sh_up(name: str, octet: int) -> None:
    """Provision + launch one instance — stays SHELL (instance.sh), it is infra.
    `sf up` is idempotent-ish and detached; the boot gate waits for main_menu.
    Module-level (not private) so a test can stub it without reportPrivateUsage."""
    subprocess.run([SF, "up", name, str(octet)], check=True)


def tag_of(c: Client) -> str:
    """The instance's current phase label (the advisory `tag`). '' on error so a
    transient service hiccup reads as 'not yet there' rather than crashing."""
    try:
        return str(c.get_json("/phase").get("phase", ""))
    except Exception:
        return ""


def wait_tag(c: Client, want: str, timeout: float) -> bool:
    """Poll until `c`'s tag == want (or, if want is '!lan', until it is anything
    other than lan/dialog). True on match, False on timeout. Mirrors recon.sh's
    wait_phase, including the `!lan` 'left the screen' semantics."""
    end = time.time() + timeout
    while time.time() < end:
        p = tag_of(c)
        if want == "!lan":
            if p and p not in NOT_JOINED:
                return True
        elif p == want:
            return True
        time.sleep(POLL)
    return False


def run_behaviour(c: Client, name: str, goal: Optional[str] = None,
                  timeout: float = 300) -> Outcome:
    """Kick an in-service behaviour and block until it terminates.

    POST /behaviour {name, goal?} starts the saga and returns 202 {job, name,
    state:"running"} (one behaviour per instance). We then poll the current
    status via GET /behaviour?wait=1 (long-polls server-side, capped) until our
    job leaves 'running'. Returns the Outcome dict (at least {ok: bool})."""
    body: JSON = {"name": name}
    if goal is not None:
        body["goal"] = goal
    resp = c.post("/behaviour", body, timeout=timeout)
    # synchronous-completion shape (a direct Outcome) — accept it if ever returned.
    if "ok" in resp:
        return resp
    job = resp.get("job") or resp.get("id")
    if job is None:
        # unknown shape — treat as failure rather than silently succeeding.
        return {"ok": False, "reason": f"unrecognized /behaviour response: {resp}"}
    # Poll the current/last behaviour status (no per-id route: one per instance).
    end = time.time() + timeout
    while time.time() < end:
        st = c.get_json("/behaviour?wait=1", timeout=timeout)
        if st.get("id") not in (job, None):
            return {"ok": False, "reason": f"behaviour {name} preempted by {st.get('id')}"}
        state = st.get("state")
        if state in ("done", "failed", None):
            outcome = st.get("outcome")
            if isinstance(outcome, dict):
                return cast("Outcome", outcome)
            return {"ok": state == "done", "reason": str(st.get("reason", state))}
        time.sleep(POLL)
    return {"ok": False, "reason": f"behaviour {name} timed out"}


# The behaviour Outcome shape (re-declared locally so orchestrate.py does not
# depend on behaviour.py at import time — it only ever sees the JSON over HTTP).
# We only consume `ok`; the rest are advisory and may be absent on a fake/early
# track-1 route, so this is a loose alias, not the strict TypedDict.
Outcome = JSON


def recon(host: str = "sf1", host_octet: int = 11,
          join: str = "sf2", join_octet: int = 12) -> int:
    """Run the 2-instance LAN recon. Returns a process exit code (0 == both
    in_game). Faithful port of recon.sh; sequential so the joiner is in before
    the host Starts. On success, leaves both instances UP for the caller (matches
    recon.sh); on failure, prints teardown guidance and returns non-zero."""
    _log(f">> recon: {host} (host, @{host_octet}) + {join} (join, @{join_octet})")

    # 1. up both instances (infra; shell).
    sh_up(host, host_octet)
    sh_up(join, join_octet)

    h = make_client(host)
    j = make_client(join)

    # 2. boot gate: capturing/driving before WC3 has rendered the menu crashes
    # the driver (its shot races a not-yet-ready game).
    for c in (h, j):
        _log(f">> {c.name}: waiting for main menu (boot ~18s)")
        if not wait_tag(c, "main_menu", BOOT_TIMEOUT):
            return _fail(host, join, f"{c.name} never reached main_menu")

    # 3. drive HOST -> lobby (host behaviour: drive to lobby, do NOT start).
    _log(f">> {host}: driving to lobby (host, waiting)")
    if not run_behaviour(h, "host", goal="lobby").get("ok"):
        return _fail(host, join, f"{host} not at lobby")
    if tag_of(h) != "lobby":
        return _fail(host, join, f"{host} not at lobby (tag={tag_of(h)})")

    # 4. navigate JOINER into the host's game (join behaviour owns the LAN
    # refresh-bounce). First drive the joiner to LAN (mirrors recon.sh step
    # "drive $JOIN lan" — the join behaviour assumes we start at the LAN screen
    # with the game list visible; it cannot navigate there itself). Then run
    # the join behaviour (JoinGuard handles the refresh-bounce on retry). Then
    # VERIFY the joiner actually left the lan screen before the host Starts.
    _log(f">> {join}: driving to LAN")
    if not run_behaviour(j, "drive", goal="lan").get("ok"):
        return _fail(host, join, f"{join} failed to reach LAN screen")
    _log(f">> {join}: joining the host's game")
    run_behaviour(j, "join")
    if not wait_tag(j, "!lan", JOIN_TIMEOUT):
        return _fail(host, join, f"{join} never left the LAN screen — join failed")
    joined_tag = tag_of(j)
    if joined_tag == "main_menu":
        # The joiner bounced all the way back to main_menu — the join failed
        # (a successful join lands the joiner in a lobby/unknown, not main_menu).
        return _fail(host, join, f"{join} returned to main_menu — join failed (check game list)")
    _log(f">> {join}: joined (now '{joined_tag}', awaiting host start)")

    # 5. host STARTS — only now, with the joiner confirmed in.
    _log(f">> {host}: starting the game")
    run_behaviour(h, "start", goal="in_game")

    # both load -> in_game.
    _log(">> waiting for both to reach in_game (load ~25s)...")
    h_ok = wait_tag(h, "in_game", LOAD_TIMEOUT)
    _log(f"   {host}: {'in_game' if h_ok else '!! not in_game'}")
    j_ok = wait_tag(j, "in_game", LOAD_TIMEOUT)
    _log(f"   {join}: {'in_game' if j_ok else '!! not in_game'}")

    if h_ok and j_ok:
        _log(f">> recon up: {host} + {join} both in_game. Drive them with: "
             f"{SF} phase <name>")
        return 0
    return _fail(host, join, f"recon incomplete — check {SF} phase {host} / {join}")


def _fail(host: str, join: str, reason: str) -> int:
    """Print the error + teardown guidance and return exit code 1. recon.sh
    leaves instances up (so they can be inspected); we point at how to drive or
    tear them down rather than killing them implicitly."""
    _log(f"!! {reason}")
    _log(f"   inspect: {SF} phase {host} / {SF} phase {join}")
    _log(f"   teardown: {SF} down {host} ; {SF} down {join}")
    return 1


def main(argv: list[str]) -> int:
    """`orchestrate.py [recon] [host hoct join joct]` — defaults sf1 11 sf2 12.
    A leading literal `recon` (from `sf recon` dispatch) is accepted + skipped."""
    args = argv[1:]
    if args[:1] == ["recon"]:
        args = args[1:]
    host = args[0] if len(args) > 0 else "sf1"
    host_octet = int(args[1]) if len(args) > 1 else 11
    join = args[2] if len(args) > 2 else "sf2"
    join_octet = int(args[3]) if len(args) > 3 else 12
    return recon(host, host_octet, join, join_octet)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
