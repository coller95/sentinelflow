#!/usr/bin/env python3
"""sway.py — i3ipc control of one instance's headless sway: find the WC3 window
and read/set the output res. A thin, stable window/output handle for the control
service (health, window info, the `sf res` utility), replacing swaymsg-shell
calls. gpu mode only.

i3ipc's Connection is NOT thread-safe, so the async service only ever drives a
Sway() from inside the single device-worker thread (see worker.py) — one owner,
no concurrent IPC. The i3ipc reply objects (Con/OutputReply/CommandReply) are
loosely typed by the stubs (dynamic attributes read back as Unknown); window()
projects the handful of fields we need into a typed `Win`, isolating that
boundary so the rest of the service stays fully typed.

NOTE: WC3 renders in-game at the 640 NATIVE res (the registry res) — the same as
the menu. Do NOT bump the output to "match" the in-game frame: bumping desyncs
the DXVK present swapchain (it sticks at the bumped size) so the game shows as a
magnified top-left quarter — the "in-game cursor scale" saga was that bump,
self-inflicted. Clicks land fine at 640. `set_mode` stays as a deliberate
utility, not a click fix.

CLI (debug only — normal use is via control.py / `sf`):
    sway.py window        print the WC3 window (name/class/xid/rect)
    sway.py mode          print the output's current WxH
    sway.py res WxH       set the output mode
"""
from __future__ import annotations

import os
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass
from typing import cast

from i3ipc import Connection

STATE_DIR = os.environ.get("SF_STATE_DIR",
                           os.path.expanduser("~/.local/state/sentinelflow"))


@dataclass(frozen=True)
class WindowMatch:
    """How to identify the app's window in the sway tree — supplied by the app
    layer (e.g. apps/wc3 passes WC3's class/title). core/ carries no app window
    identity; window() matches a con whose X11 class == `window_class` OR whose
    title == `window_name` (either may be None to match on the other alone)."""
    window_class: str | None = None
    window_name: str | None = None


@dataclass(frozen=True)
class Win:
    """The app window, projected from an i3ipc Con into typed fields (the i3ipc
    reply attributes are Unknown in the stubs, so we read them once here)."""
    name: str
    window_class: str | None
    window: int
    x: int
    y: int
    width: int
    height: int


def load_state(name: str | None = None) -> str:
    """Populate os.environ from the instance's session env (written by launch.sh).

    The state file is plain KEY=value lines and is AUTHORITATIVE — its values
    override the ambient env (like control.sh's `. state` did). This matters for
    WAYLAND_DISPLAY/SWAYSOCK/XDG_RUNTIME_DIR: a stale ambient WAYLAND_DISPLAY
    (e.g. the host's wayland-0) would otherwise make grim talk to the wrong
    compositor. CLI tunables (IG_RES, CLICK_SETTLE, SVC_PORT, …) aren't in the
    file, so they stay overridable. Returns the state file path.
    """
    name = name or os.environ.get("SF_NAME", "sf")
    path = os.path.join(STATE_DIR, f"{name}.env")
    if not os.path.exists(path):
        raise SystemExit(f"!! no session state at {path} (run launch.sh?)")
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ[k] = v
    os.environ.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    return path


class Sway:
    """A thin i3ipc handle to the per-instance sway: find the WC3 window, read /
    set the output mode. Construct after load_state() (needs SWAYSOCK/OUTPUT)."""

    def __init__(self, sock: str | None = None, output: str | None = None,
                 match: WindowMatch | None = None) -> None:
        self.conn = Connection(socket_path=sock or os.environ["SWAYSOCK"])
        self.output = output or os.environ.get("OUTPUT", "HEADLESS-1")
        # The app supplies the window identity (class/title); core/ holds none.
        self.match = match or WindowMatch()

    def _walk(self, con: object) -> Iterator[object]:
        yield con
        children = cast(list[object], getattr(con, "nodes", []) + getattr(con, "floating_nodes", []))
        for ch in children:
            yield from self._walk(ch)

    def window(self) -> Win | None:
        """The app con projected into a typed Win (or None). Match by X11 class
        (stable) then title, per the app-supplied WindowMatch."""
        m = self.match
        for n in self._walk(self.conn.get_tree()):
            wclass = cast(str | None, getattr(n, "window_class", None))
            wname = cast(str | None, getattr(n, "name", None))
            if ((m.window_class is not None and wclass == m.window_class)
                    or (m.window_name is not None and wname == m.window_name)):
                rect = getattr(n, "rect")  # noqa: B009 - i3ipc con is object/Any; getattr keeps pyright strict happy
                return Win(
                    name=cast(str, wname),
                    window_class=wclass,
                    window=int(cast(int, getattr(n, "window"))),  # noqa: B009
                    x=int(cast(int, getattr(rect, "x"))),  # noqa: B009
                    y=int(cast(int, getattr(rect, "y"))),  # noqa: B009
                    width=int(cast(int, getattr(rect, "width"))),  # noqa: B009
                    height=int(cast(int, getattr(rect, "height"))),  # noqa: B009
                )
        return None

    def wait_window(self, timeout: float = 45.0, interval: float = 0.5) -> Win | None:
        """Block until the WC3 window exists (boot gate). Returns the Win or None."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            w = self.window()
            if w:
                return w
            time.sleep(interval)
        return None

    def _output_rect(self) -> tuple[int, int]:
        for o in self.conn.get_outputs():
            if cast(str | None, getattr(o, "name", None)) == self.output:
                rect = getattr(o, "rect")  # noqa: B009 - OutputReply.rect untyped; getattr keeps pyright strict happy
                return int(cast(int, getattr(rect, "width"))), int(cast(int, getattr(rect, "height")))  # noqa: B009
        raise RuntimeError(f"output {self.output} not found")

    def get_mode(self) -> tuple[int, int]:
        """Current output mode as (w, h)."""
        return self._output_rect()

    def set_mode(self, w: int, h: int) -> None:
        # NOTE: WC3 renders in-game at 640 NATIVE (the registry res) — do NOT bump
        # the output to "match" an imagined in-game res. Bumping desyncs the DXVK
        # present swapchain (it sticks at the bumped size) and the game frame then
        # shows as a magnified top-left quarter. Clicks land fine at 640. This is
        # a plain utility (sf res) for deliberate res changes, not a click fix.
        for r in self.conn.command(f"output {self.output} mode {w}x{h}"):
            if not cast(bool, getattr(r, "success")):  # noqa: B009 - CommandReply.success untyped
                raise RuntimeError(f"set_mode {w}x{h} failed: {cast(object, getattr(r, 'error', None))}")


def _main(argv: list[str]) -> int:
    load_state()
    # Debug CLI: app window identity comes from env (core/ holds no app data).
    sw = Sway(match=WindowMatch(
        window_class=os.environ.get("SF_WIN_CLASS") or None,
        window_name=os.environ.get("SF_WIN_NAME") or None))
    cmd = argv[1] if len(argv) > 1 else ""
    if cmd == "window":
        w = sw.window()
        if not w:
            print("(no WC3 window)")
            return 1
        print(f"name={w.name!r} class={w.window_class} xid={w.window} "
              f"rect={w.x},{w.y} {w.width}x{w.height}")
    elif cmd == "mode":
        mw, mh = sw.get_mode()
        print(f"{mw}x{mh}")
    elif cmd == "res":
        w_, h_ = argv[2].split("x")
        sw.set_mode(int(w_), int(h_))
    else:
        print("usage: sway.py {window|mode|res WxH}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv))
