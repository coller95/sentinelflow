#!/usr/bin/env python3
"""sway.py — i3ipc control of one instance's headless sway: find the WC3 window
and read/set the output res. A thin, stable window/output handle for the control
service (health, window info, the `sf res` utility), replacing swaymsg-shell
calls. gpu mode only.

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
import os
import sys
import time

from i3ipc import Connection

WC3_NAME = "Warcraft III"
WC3_CLASS = "war3.exe"
STATE_DIR = os.environ.get("SF_STATE_DIR",
                           os.path.expanduser("~/.local/state/sentinelflow"))


def load_state(name=None):
    """Populate os.environ from the instance's session env (written by launch.sh).

    The state file is plain KEY=value lines and is AUTHORITATIVE — its values
    override the ambient env (like control.sh's `. state` did). This matters for
    WAYLAND_DISPLAY/SWAYSOCK/XDG_RUNTIME_DIR: a stale ambient WAYLAND_DISPLAY
    (e.g. the host's wayland-0) would otherwise make grim/vptr talk to the wrong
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

    def __init__(self, sock=None, output=None):
        self.conn = Connection(socket_path=sock or os.environ["SWAYSOCK"])
        self.output = output or os.environ.get("OUTPUT", "HEADLESS-1")

    def _walk(self, con):
        yield con
        for ch in con.nodes + con.floating_nodes:
            yield from self._walk(ch)

    def window(self):
        """The WC3 con (or None). Match by X11 class (stable) then title."""
        for n in self._walk(self.conn.get_tree()):
            if n.window_class == WC3_CLASS or n.name == WC3_NAME:
                return n
        return None

    def wait_window(self, timeout=45.0, interval=0.5):
        """Block until the WC3 window exists (boot gate). Returns the con or None."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            w = self.window()
            if w:
                return w
            time.sleep(interval)
        return None

    def _output(self):
        for o in self.conn.get_outputs():
            if o.name == self.output:
                return o
        raise RuntimeError(f"output {self.output} not found")

    def get_mode(self):
        """Current output mode as (w, h)."""
        o = self._output()
        return o.rect.width, o.rect.height

    def set_mode(self, w, h):
        # NOTE: WC3 renders in-game at 640 NATIVE (the registry res) — do NOT bump
        # the output to "match" an imagined in-game res. Bumping desyncs the DXVK
        # present swapchain (it sticks at the bumped size) and the game frame then
        # shows as a magnified top-left quarter. Clicks land fine at 640. This is
        # a plain utility (sf res) for deliberate res changes, not a click fix.
        for r in self.conn.command(f"output {self.output} mode {w}x{h}"):
            if not r.success:
                raise RuntimeError(f"set_mode {w}x{h} failed: {r.error}")


def _main(argv):
    load_state()
    sw = Sway()
    cmd = argv[1] if len(argv) > 1 else ""
    if cmd == "window":
        w = sw.window()
        if not w:
            print("(no WC3 window)")
            return 1
        print(f"name={w.name!r} class={w.window_class} xid={w.window} "
              f"rect={w.rect.x},{w.rect.y} {w.rect.width}x{w.rect.height}")
    elif cmd == "mode":
        print("%dx%d" % sw.get_mode())
    elif cmd == "res":
        w, h = argv[2].split("x")
        sw.set_mode(int(w), int(h))
    else:
        print("usage: sway.py {window|mode|res WxH}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv))
