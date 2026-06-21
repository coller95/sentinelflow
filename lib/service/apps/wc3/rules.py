#!/usr/bin/env python3
"""rules.py — WC3 phase rules + canonical render resolution (app data).

These are the WC3-specific knobs the detect ENGINE (core.detect) is parametrized
with: the canonical match resolution the anchors were captured at, and the
ordered phase-derivation rules. They live in the app layer (apps/wc3) — core/
holds zero game knowledge.
"""
from __future__ import annotations

from core.device.sway import WindowMatch

# WC3 renders at 640x480 and all anchors are captured at that res (the canonical
# match space — res-independent matching scales the frame to this before search).
CANON: tuple[int, int] = (640, 480)

# How the WC3 (war3.exe) window identifies itself in the sway tree — app data,
# passed to the app-agnostic core.sway.Sway via the coupler. Match by X11 class
# (stable) or title.
WINDOW: WindowMatch = WindowMatch(window_class="war3.exe", window_name="Warcraft III")

# First phase whose listed anchors are ALL present wins. Order matters: put the
# more specific screen first when anchors overlap (map_select shares buttons
# with lan, so its unique title is checked first).
# The lobby anchor common to the HOST and JOINER lobby (the joiner has no Start
# button, so btn_start_game can't detect it — this is a lobby-frame element on
# both). CAPTURED: assets/anchors/lobby.png is the "Forces of Light" header text
# (63x7px), present on host AND joiner lobby, absent on main_menu/in_game/lan
# (scores ~0.31 on main_menu, well below THRESHOLD=0.70). Kept in sync with the
# coupler's _LOBBY_ANCHOR.
LOBBY_ANCHOR: str = "lobby"

PHASE_RULES: list[tuple[str, list[str]]] = [
    ("defeat",     ["defeat"]),          # terminal "Defeat!" popup over the game — its "Quit
                                         # Campaign" button (assets/anchors/defeat.png). Checked
                                         # FIRST: the top hud strip still partly shows under it
                                         # (hud_menubar ~0.67), so without this the frame read
                                         # `unknown`; defeat's button is unique to this screen.
    ("score",      ["score"]),           # post-game SCORE/stats screen (defeat -> Quit Campaign
                                         # lands here) — its "Overview" tab (assets/anchors/
                                         # score.png). Its OK only weak-matches btn_ok (~0.64 <
                                         # THRESHOLD) so it read `unknown`; click OK -> the LAN list.
    ("dialog",     ["btn_ok"]),          # error/confirm popup over any screen — dismiss first
    ("in_game",    ["hud_menubar"]),     # Quests/Menu/Allies/Chat strip — map-independent
    ("lobby",      ["btn_start_game"]),  # host lobby (has Start) — Start only shows on the real lobby
    ("map_select", ["title_create_settings"]),  # Create-Game-Settings — its unique title; checked
                                                 # BEFORE the loose lobby header, which weak-matches
                                                 # this screen (~0.75) and would else mis-read it lobby
    ("lobby",      [LOBBY_ANCHOR]),      # joiner lobby (no Start) — loose "Forces of Light" header
    ("lan",        ["title_lan"]),
    ("main_menu",  ["btn_single_player"]),
]
