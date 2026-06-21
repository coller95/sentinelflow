#!/usr/bin/env python3
"""coupler.py — WC3Coupler: binds the core engines to WC3's app data (app layer).

This is the WC3 implementation of core.coupler.Coupler. It owns ALL game
knowledge the service needs: the preloaded anchor templates, the phase rules +
canonical render res (apps/wc3/rules.py), the perception data tables
(apps/wc3/intents.py), and the named-behaviour flow registry (apps/wc3/flows.py).

The service stays app-agnostic — it never imports any of those directly; it
drives this Coupler:
  - load()        -> core.detect.load_anchors(this app's assets/anchors)
  - perceive()    -> derive_phase(PHASE_RULES) then read_situation(wc3 tables)
  - phase()       -> (tag, score, Found) for the /phase payloads
  - flow()        -> the make_*/guard selection (ported from flows.make_planner)
  - wait_tags     -> WC3 WAIT_TAGS
"""
from __future__ import annotations

import os

import cv2
import numpy as np
from core.device.sway import WindowMatch
from core.engine import detect, geometry
from core.engine.affordance import Situation, read_options
from core.engine.behaviour import Effector, GuardFn, Planner
from core.engine.detect import ACTION_THRESHOLD, Anchors, Found
from core.engine.model import (
    Decision,
    GameState,
    LobbySlot,
    LobbyState,
    MinimapState,
    Selection,
    Slot,
)
from core.engine.perceive import Observation, TemplatePerceiver
from core.engine.routine import Rule

from apps.wc3 import flows, heroes, policy, routine
from apps.wc3.intents import (
    ANCHOR_INTENT,
    INTENT_HOTKEY,
    KEY_AFFORDANCES,
    OPTION_SPECS,
    WAIT_TAGS,
    option_state_regions,
)
from apps.wc3.rules import CANON, LOBBY_ANCHOR, PHASE_RULES, WINDOW

# Command-card cell brightness floors for the GameState twin (mean grayscale of a
# cell box). MEASURED LIVE (capture agent, in_game, hero selected): empty row3
# cells read 6.3-20.4; occupied row1 cells 47.9-72.5; a borderline occupied cell
# (row2col2=32.7, neighbour-icon bleed) sits just above the empty floor. So
# EMPTY_FLOOR=25 (above the brightest empty), READY_FLOOR=40 (above the dimmest
# clearly-occupied). Env-overridable for re-tuning without a code change.
EMPTY_FLOOR: float = float(os.environ.get("SF_CARD_EMPTY_FLOOR", "25.0"))
READY_FLOOR: float = float(os.environ.get("SF_CARD_READY_FLOOR", "40.0"))

# Half-extent of a card cell box, NORMALIZED, around the cell centre. Rough — the
# brightness read just needs to sit inside one icon, not span its neighbours. Sourced
# from heroes so the ability cooldown_region (heroes.ability_cooldown_region) samples
# the IDENTICAL box this twin read uses for cell.ready (single source of truth).
_CELL_HALF_W: float = heroes.CELL_HALF_W
_CELL_HALF_H: float = heroes.CELL_HALF_H

# The command-card STOP cell (col,row, 1-based) whose LIT state means the hero is
# in STOP/idle mode (a stop button reads light-on when the unit is idle). Derived
# from the SAME 12-cell card read _read_in_game already computes: stop_idle = this
# cell is occupied AND ready (lit, above READY_FLOOR). Env-overridable
# SF_STOP_CELL="col row".
#
# LIVE-VERIFIED (frog, in_game, idle, hero selected): the basic-command row is card
# row 1 = [Move, STOP, Hold, Attack]; col2/row1 is STOP (tooltip-confirmed). Idle it
# reads the BRIGHTEST cell on the card (87.2) vs <=25.4 for any occupied-not-ready
# cell, so a dedicated STOP_LIT_FLOOR=60 separates it cleanly (the generic
# READY_FLOOR=40 also works, but 60 is a comfortable margin specific to Stop).
# Env-overridable SF_STOP_CELL="col row" / SF_STOP_LIT_FLOOR.
def _stop_cell_env() -> tuple[int, int]:
    raw = os.environ.get("SF_STOP_CELL")
    if not raw:
        return (2, 1)            # LIVE-VERIFIED Stop slot (col2,row1; basic-command row)
    p = raw.split()
    if len(p) != 2:
        raise SystemExit("!! SF_STOP_CELL must be 'col row'")
    return (int(p[0]), int(p[1]))


_STOP_CELL: tuple[int, int] = _stop_cell_env()
_STOP_LIT_FLOOR: float = float(os.environ.get("SF_STOP_LIT_FLOOR", "60.0"))


def _stop_idle(card: list[Slot]) -> bool:
    """Stop-mode (hero idle) from the 12-cell card read: the configured _STOP_CELL
    (LIVE-VERIFIED col2/row1) reads above _STOP_LIT_FLOOR. The Stop button is the
    BRIGHTEST card cell when the hero is idle (87 vs <=25 not-ready), so a dedicated
    floor (60) separates it far more cleanly than the generic READY_FLOOR. Absent
    cell -> False (can't tell -> not idle)."""
    col, row = _STOP_CELL
    slot = next((s for s in card if s["col"] == col and s["row"] == row), None)
    return slot is not None and slot["brightness"] > _STOP_LIT_FLOOR


# The command-card LEARN ("+") cell (col,row, 1-based) whose GLOW means a hero skill
# point is unspent/available. heroes.LEARN_BUTTON == card_cell(4,2): the learn/(+)
# button on the hero command card. In WC3 a hero only gains a skill point at certain
# levels (1/3/5/6...); when one is unspent the (+) button GLOWS bright gold, when
# none is waiting it is dimmer/inert. So the cheap-CV signal is the mean brightness
# of the SAME cell box _read_in_game already samples for cell (4,2) — no new capture.
# Env-overridable SF_LEARN_CELL="col row".
def _learn_cell_env() -> tuple[int, int]:
    raw = os.environ.get("SF_LEARN_CELL")
    if not raw:
        return (4, 2)            # heroes.LEARN_BUTTON cell (col4,row2; the (+) button)
    p = raw.split()
    if len(p) != 2:
        raise SystemExit("!! SF_LEARN_CELL must be 'col row'")
    return (int(p[0]), int(p[1]))


_LEARN_CELL: tuple[int, int] = _learn_cell_env()
# skill_point probe — the point-count BADGE in the learn ("+") button's bottom-right
# corner. When a point waits, a small BLACK tag with a WHITE digit (1/2/3...) + thin
# gold border sits there; with NO point that corner is dark (cell background, no
# badge). The WHITE DIGIT is the signal: detect.region_color_ratio for white reads a
# small-but-nonzero fraction with a badge (~0.03) and ~0.0 without (dark corner) — the
# structured-colour trick (like hero_present's bars) where the old learn-cell
# BRIGHTNESS probe FAILED (the red + cross is permanent). Characterising the NO-point
# state (dark, white~0) and firing when DIFFERENT is robust to the digit value. LIVE
# 2026-06-20: LIVE-VERIFIED both states — a point's white digit reads ~0.034 here, and
# the cleared NO-POINT box (an empty gold-bordered slot, no digit) reads EXACTLY 0.0
# (the gold border + sunburst icon are not white). So white-frac > a small floor ==
# a point waits; floor 0.015 sits cleanly between 0.0 and 0.034. Env-overridable
# (SF_SKILL_POINT_FLOOR). Characterising the NO-POINT state (white==0) and firing when
# DIFFERENT is robust to the digit value (1/2/3...).
# RE-TUNED LIVE 2026-06-21: the old x-window 623-634 was 1px TOO FAR RIGHT — the white
# "1" digit actually sits at x=622 (a "1" is only ~1px wide at 640), so the window
# MISSED it entirely (white-frac 0.0000 -> skill_point False -> upskill never fired
# despite a point waiting). Shifted LEFT to 617-629 (covers x=622 with margin for wider
# digits); now reads ~0.037 with a point, still 0.0 on the no-point box (gold border +
# sunburst aren't white).
_LEARN_BADGE: tuple[float, float, float, float] = (
    617 / 640, 431 / 480, 629 / 640, 440 / 480)               # the badge digit corner
_LEARN_GOLD_BGR: tuple[int, int, int] = (230, 230, 230)       # the WHITE digit (B,G,R)
_SKILL_POINT_TOL: int = int(os.environ.get("SF_SKILL_POINT_TOL", "55"))
_SKILL_POINT_FLOOR: float = float(os.environ.get("SF_SKILL_POINT_FLOOR", "0.015"))


def _skill_point(frame: str) -> bool | None:
    """A hero skill point is unspent/available — from the GOLD point-count BADGE in
    the learn ("+") button's corner (see the const block above). The matched-gold
    FRACTION (detect.region_color_ratio) over _SKILL_POINT_FLOOR -> a point waits
    (True), else False — the structured-colour read that separates the gold tag from
    the permanent red cross where brightness could not. (UNKNOWN/None is supplied by
    the caller off in_game; in-game this is a confident True/False.)"""
    frac = detect.region_color_ratio(frame, _LEARN_BADGE, _LEARN_GOLD_BGR,
                                     tol=_SKILL_POINT_TOL)
    return frac > _SKILL_POINT_FLOOR

# ---- lobby sub-model geometry (CAPTURED LIVE @ 640x480) ----------------------
# The game-lobby player list is a fixed grid; these NORMALIZED rows + column bands
# were MEASURED off a live sf1 lobby frame (capture agent, read-only). Forces of
# Light header @ y=29px, its slot rows on a uniform 20px pitch (y=45..205px);
# Forces of Dark header @ y=220px, its first row @ y=235px. The name column is
# x=0-165px (nx 0-0.258), the race dropdown column x=165-270px (nx 0.258-0.422).
# Env-overridable so re-tuning needs no code change.
#
# Anchor whose presence proves we are on a LOBBY screen (host OR joiner): the
# "Forces of Light" header text (lobby.png), present on both — the joiner lobby
# has no Start button, so btn_start_game can't gate it.
_LOBBY_ANCHOR: str = os.environ.get("SF_LOBBY_ANCHOR", LOBBY_ANCHOR)


def _rows_env(var: str, default: tuple[float, ...]) -> tuple[float, ...]:
    raw = os.environ.get(var)
    if not raw:
        return default
    return tuple(float(x) for x in raw.split(","))


# Per-slot-row vertical centres, NORMALIZED (the 20px-pitch Light rows + the
# visible Dark row). y_px [45,65,84,105,125,145,165,185,205, 235] / 480.
_LOBBY_ROW_Y: tuple[float, ...] = _rows_env(
    "SF_LOBBY_ROW_Y",
    (0.094, 0.135, 0.175, 0.219, 0.260, 0.302, 0.344, 0.385, 0.427, 0.490))
_LOBBY_ROWS: int = len(_LOBBY_ROW_Y)
# Half-height of a row probe band, NORMALIZED (~half the 20px pitch).
_LOBBY_ROW_HALF_H: float = float(os.environ.get("SF_LOBBY_ROW_HALF_H", "0.018"))
# Name column + race column X bands (nx0,nx1), and the map / game-name regions.
_LOBBY_NAME_X: tuple[float, float] = (0.0, 0.258)      # player-name text column
_LOBBY_RACE_X: tuple[float, float] = (0.258, 0.422)    # race dropdown column
_LOBBY_MAP_REGION: tuple[float, float, float, float] = (0.500, 0.042, 0.852, 0.406)
# Template-match floor for the per-row lobby label/race reads (region-scoped match,
# captured at score 1.0 on the source frame — a comfortable floor below that).
_LOBBY_MATCH: float = float(os.environ.get("SF_LOBBY_MATCH", "0.80"))
# The per-slot anchors used to classify a row (loaded via the normal anchor path).
_A_OPEN = "lobby_open"            # "Open" slot label -> kind "open"
_A_COMPUTER = "lobby_computer"    # "Computer (Normal)" label -> kind "computer"
_A_RACE_RANDOM = "race_random"    # "Random" race dropdown text
_A_RACE_HUMAN = "race_human"      # "Human" race dropdown text
_A_SELF = "lobby_race_dropdown"   # the bot's blue editable dropdown -> is_self row

# SELF detection by race-column BLUE-DOMINANCE — race-INDEPENDENT and the robust
# primary signal. MEASURED LIVE: the bot's OWN editable race dropdown is strongly
# blue, so per-row blue-dominance (meanB - max(meanG,meanR)) of the race-column
# band reads ~46.7 on the self row vs <1.5 on every other row; floor 15 separates.
_LOBBY_SELF_BLUE_DOM = float(os.environ.get("SF_LOBBY_SELF_BLUE_DOM", "15.0"))

# Anchor that proves a HERO is the current selection (the bottom stats panel's
# "Intelligence:" stat label — only a hero unit shows the attribute stat block).
# Present (>= ACTION_THRESHOLD) in `found` -> selection.is_hero = True; it also
# gates the HP/mana reads (no hero selected -> no stat bars to read).
_HERO_ANCHOR: str = "hero_selected"

# HP / mana readers (MEASURED LIVE — WC3 1.26a has NO graphical bars; the portrait
# panel shows coloured TEXT "198/198" (green) / "448/448" (cream-white). We count
# the glyph-colour pixel density in the text box and rescale by the full-value
# baseline so a full bar reads ~1.0. Regions/colours/baselines are env-overridable.
def _region_env(var: str, default: tuple[float, float, float, float]
                ) -> tuple[float, float, float, float]:
    raw = os.environ.get(var)
    if not raw:
        return default
    p = tuple(float(x) for x in raw.split(","))
    if len(p) != 4:
        raise SystemExit(f"!! {var} must be nx0,ny0,nx1,ny1")
    return (p[0], p[1], p[2], p[3])


def _color_env(var: str, default: tuple[int, int, int]) -> tuple[int, int, int]:
    raw = os.environ.get(var)
    if not raw:
        return default
    p = tuple(int(x) for x in raw.split(","))
    if len(p) != 3:
        raise SystemExit(f"!! {var} must be b,g,r")
    return (p[0], p[1], p[2])


def _coord_env(var: str, default: tuple[float, float]) -> tuple[float, float]:
    raw = os.environ.get(var)
    if not raw:
        return default
    p = tuple(float(x) for x in raw.split(","))
    if len(p) != 2:
        raise SystemExit(f"!! {var} must be nx,ny")
    return (p[0], p[1])


# LAN game-list availability (resolution: the LAN list is NOT anchored, so a host
# game is detected by region BRIGHTNESS — a present game's FIRST-ROW text lights a
# tight band just below the "Games:" label). MEASURED LIVE against a TRUE host-down
# empty list (not a proxy): first host row present -> region_mean ~41.7; genuinely
# empty list ~21.5; floor 28 separates with ~7 margin each side. The band is tight
# on the first row ONLY (ny 0.300-0.322) — an earlier wider region (0.04,0.25..0.32)
# included the bright "Games:" label, so empty read ~34 > floor (false positive); the
# label is now excluded.
_LAN_GAME_REGION = _region_env("SF_LAN_GAME_REGION", (0.05, 0.300, 0.42, 0.322))  # the first game-list row's text band
_LAN_GAME_FLOOR = float(os.environ.get("SF_LAN_GAME_FLOOR", "28.0"))

_HP_REGION = _region_env("SF_HP_REGION", (0.275, 0.9437, 0.3625, 0.9708))
_MANA_REGION = _region_env("SF_MANA_REGION", (0.275, 0.9792, 0.3625, 0.9958))
_HP_COLOR_BGR = _color_env("SF_HP_COLOR", (0, 162, 0))            # pure-green glyphs
_MANA_COLOR_BGR = _color_env("SF_MANA_COLOR", (241, 208, 187))    # cream-white glyphs
# Glyph-density at the FULL value (text, not a fill bar — peaks well below 1.0).
_HP_FULL_BASELINE = float(os.environ.get("SF_HP_FULL_BASELINE", "0.135"))
_MANA_FULL_BASELINE = float(os.environ.get("SF_MANA_FULL_BASELINE", "0.147"))

# ---- minimap sub-model geometry + colours (MEASURED LIVE @ 640x480) ----------
# The minimap is the bottom-left HUD region. Read with cheap CV only: enemy/own
# colour density + the white viewport-box centroid. Region + colours below were
# MEASURED LIVE off /dev/shm/sentinelflow/ingame_ref.png AND a fresh sf1 frame
# (capture agent; both read identically). The TIGHT content box (px 8-120, 378-461
# at 640x480) EXCLUDES the dark HUD strip (x<8) and the right panel border (x>=120),
# so the yellow-green outer PANEL border [225,255,0] and the dark HUD frame don't
# pollute the colour densities. All env-overridable (re-tune without a code change).
#
# _MINIMAP_REGION (nx0,ny0,nx1,ny1) — the minimap content box (px 8,378 -> 120,461).
_MINIMAP_REGION = _region_env("SF_MINIMAP_REGION", (0.0125, 0.7875, 0.1875, 0.9604))
# Enemy blips = pure RED [0,0,255] BGR (player-1, very stable across frames). Own
# (Forces of Light) blips = dark indigo-blue [0,20,112] BGR (sparser). MEASURED.
_ENEMY_COLOR_BGR = _color_env("SF_MINIMAP_ENEMY_COLOR", (0, 0, 255))     # pure-red blips
_OWN_COLOR_BGR = _color_env("SF_MINIMAP_OWN_COLOR", (0, 20, 112))        # dark-indigo blips
# Per-channel colour tolerance (Chebyshev). 40 reproduced the measured enemy
# density (0.1026 on ref) exactly while excluding the dark-blue [58,0,0] terrain.
_MINIMAP_COLOR_TOL = int(os.environ.get("SF_MINIMAP_COLOR_TOL", "40"))
# The white viewport box is PURE WHITE [255,255,255] — isolated via HSV (V high,
# S low) so the saturated yellow-green panel border (HSV S=255) never counts. These
# are the HSV value floor / saturation ceiling for a "pure white" pixel.
_MINIMAP_WHITE_V = int(os.environ.get("SF_MINIMAP_WHITE_V", "220"))
_MINIMAP_WHITE_S = int(os.environ.get("SF_MINIMAP_WHITE_S", "30"))
# enemy_strength above this within the minimap -> enemy_near_base True. The
# measured near-base sample read enemy_strength ~0.10; threshold = half of that
# (0.05), per the capture note. None when no enemy signal at all (honestly unknown).
_MINIMAP_THREAT = float(os.environ.get("SF_MINIMAP_ENEMY_NEAR", "0.05"))

# --- actor enact config -------------------------------------------------------
# The retreat base (MINIMAP space) lives in policy (policy.RETREAT_BASE) — the
# decision layer gates retreat on the camera's drift from it, and enact clicks
# geometry.recenter_click(_MINIMAP_REGION, policy.RETREAT_BASE) to pan there.
_SELECT_HERO_KEY = os.environ.get("SF_SELECT_HERO_KEY", "F1")   # first-hero hotkey
# HUD hero-control click targets (NORMALIZED [0,1], MEASURED-LIVE @640x480).
# _HERO_PORTRAIT — the bottom-HUD hero portrait: clicking it CENTRES the camera on
# the hero (a LOCATE, not a select) — camera-independent, unlike a 2nd select-key.
_HERO_PORTRAIT = _coord_env("SF_HERO_PORTRAIT", (0.284, 0.900))
# _HERO_ICON — the top-left hero icon: clicking it reselects the hero. A documented
# reselect target; ALSO the cell read for the hero_present twin signal (below): WC3
# shows a PERSISTENT portrait button here for EVERY hero you own, ALWAYS — camera-
# and selection-independent. So this ONE coord doubles as the reselect target and the
# owned-hero presence probe.
_HERO_ICON = _coord_env("SF_HERO_ICON", (0.017, 0.069))

# hero_present probe — the HP(green)+mana(blue) BAR PAIR under the left-edge hero
# icon (MEASURED-LIVE @640x480, env-overridable). Each OWNED hero shows a thin
# PURE-GREEN HP bar directly above a PURE-BLUE mana bar at a fixed HUD spot. The
# terrain behind an EMPTY left edge is MUDDY (no saturated channel — grass reads
# ~(18,43,4)) so it matches NEITHER pure-colour bar. We read each bar row's
# matched-colour FRACTION (detect.region_color_ratio) and require BOTH over their
# floors. This is terrain-PROOF + fast (two thin rows) and beats the old brightness
# probe (terrain false-positived True) and selection.is_hero (a starting unit
# false-positives). LIVE-MEASURED 2026-06-20: a hero reads green~0.5 / blue~0.86;
# empty terrain ~0 / ~0. NOTE: the green HP bar shifts colour as HP drops, so this
# signal gates the ONE-TIME pick latch (read at spawn/full HP), NEVER a per-cycle
# combat rule.
_HP_BAR: tuple[float, float, float, float] = _region_env(
    "SF_HP_BAR", (6 / 640, 52 / 480, 28 / 640, 56 / 480))      # green HP bar row
_MANA_BAR: tuple[float, float, float, float] = _region_env(
    "SF_MANA_BAR", (6 / 640, 56 / 480, 28 / 640, 59 / 480))    # blue mana bar row
_HP_GREEN_BGR: tuple[int, int, int] = (0, 150, 0)              # pure green (B,G,R)
_MANA_BLUE_BGR: tuple[int, int, int] = (200, 30, 30)          # pure blue (B,G,R)
_HERO_BAR_TOL: int = int(os.environ.get("SF_HERO_BAR_TOL", "70"))
_HERO_BAR_GREEN_FLOOR: float = float(os.environ.get("SF_HERO_BAR_GREEN_FLOOR", "0.25"))
_HERO_BAR_BLUE_FLOOR: float = float(os.environ.get("SF_HERO_BAR_BLUE_FLOOR", "0.4"))


def _hero_present(frame: str) -> bool | None:
    """Whether we OWN a hero — from the HP(green)+mana(blue) BAR PAIR under the
    left-edge hero icon (camera/selection-independent + terrain-proof; see the const
    block above). Both bars' matched-colour fractions over their floors -> True, else
    False. (UNKNOWN/None is supplied by the caller off in_game; in-game this is a
    confident True/False.)"""
    green = detect.region_color_ratio(frame, _HP_BAR, _HP_GREEN_BGR, tol=_HERO_BAR_TOL)
    blue = detect.region_color_ratio(frame, _MANA_BAR, _MANA_BLUE_BGR, tol=_HERO_BAR_TOL)
    return green > _HERO_BAR_GREEN_FLOOR and blue > _HERO_BAR_BLUE_FLOOR

# This app's anchor crops live alongside it (apps/wc3/assets/anchors/*.png).
_ANCHOR_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "assets", "anchors")

# gold_zero probe — an ANCHOR CV-COMPARE (template match, NOT a brightness read) of
# the in-game GOLD-NUMBER field against gold_zero.png (a native-640x480 crop of that
# field when gold == 0: a single "0", the rest dark). When gold reads 0 the band
# matches the anchor at a high score (it self-matches 1.0); any OTHER number fills the
# box differently so the TM_CCOEFF_NORMED score drops. So match > _GOLD_ZERO_FLOOR ==
# gold is 0. _GOLD_REGION is the gold-number band (px 388,0 -> 452,17 at 640x480).
# NEEDS-LIVE-VERIFY: the non-zero (a real number in the box) score wasn't captured yet,
# so 0.9 is provisional (gold=0 self-matches 1.0; env-tunable SF_GOLD_ZERO_FLOOR).
_GOLD_REGION: tuple[float, float, float, float] = _region_env(
    "SF_GOLD_REGION", (388 / 640, 0 / 480, 452 / 640, 17 / 480))  # the gold-number band
_GOLD_ZERO_FLOOR: float = float(os.environ.get("SF_GOLD_ZERO_FLOOR", "0.9"))
# Loaded once at import (like the other cv2 assets) — the gold==0 number-field template.
_GOLD_ZERO_TEMPLATE = cv2.imread(os.path.join(_ANCHOR_DIR, "gold_zero.png"))


def _gold_zero(frame: str) -> bool | None:
    """Whether the player gold is ZERO — an ANCHOR CV-COMPARE (template match of the
    gold==0 number field, gold_zero.png) over the gold-number band (_GOLD_REGION), NOT
    a brightness read. The match score over _GOLD_ZERO_FLOOR -> the box matches the
    all-zero anchor -> gold is 0 (True); a non-zero number fills the box differently so
    the score drops below the floor -> False. None when the template never loaded (the
    asset is missing) — honest UNKNOWN. (Off in_game, None is supplied by the caller.)"""
    if _GOLD_ZERO_TEMPLATE is None:
        return None
    return (detect.match_in_region(frame, _GOLD_ZERO_TEMPLATE, _GOLD_REGION,
                                   canon=CANON) > _GOLD_ZERO_FLOOR)

# Discovery sprites for the SEE harness (apps/wc3/assets/sprites/*.png): static
# crops of WORLD objects to self-locate by multi-scale template match (e.g. a
# barracks), camera-independent — what a fixed `blind` coord cannot do. Empty dir
# -> sf see returns []. Distinct from anchors (HUD-fixed) on purpose.
_SPRITE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "assets", "sprites")


def _empty_selection() -> Selection:
    """An all-empty Selection (nothing selected; every phase-2 field UNKNOWN). Used
    on every non-in_game screen so the in-game extractors never run off-game."""
    return {"present": False, "is_hero": None, "name": None,
            "hp_frac": None, "mana_frac": None}


class WC3Coupler:
    """Coupler implementation for WC3. Holds the preloaded anchor templates (built
    on the worker thread by load()) and binds the core engines to the WC3 data
    tables."""

    wait_tags: frozenset[str] = WAIT_TAGS
    window_match: WindowMatch = WINDOW

    def __init__(self) -> None:
        self._anchors: Anchors = {}
        self._perceiver: TemplatePerceiver = TemplatePerceiver({})

    def load(self) -> None:
        """Preload the WC3 anchor templates AND the discovery sprites. Called inside
        the worker job (cv2 is thread-affine) before any perceive/phase/see call.
        load_anchors is the generic png->template loader; sprites reuse it. A
        missing/empty sprites dir yields an empty Perceiver (sf see -> [])."""
        self._anchors = detect.load_anchors(_ANCHOR_DIR)
        sprites = detect.load_anchors(_SPRITE_DIR) if os.path.isdir(_SPRITE_DIR) else {}
        self._perceiver = TemplatePerceiver(sprites)

    def perceive(self, frame: str, screen: tuple[int, int]) -> Situation:
        """One frame -> the WC3 Situation carrying the UNIFIED Option model:
        find_anchors, derive_phase, sample the option state-regions off the SAME
        frame, then read_options with the WC3 perception + option tables. The
        returned Situation has BOTH the available-only `affordances` (unchanged
        contract — by_intent reads this) AND the full can+cannot `options`.

        State sampling happens HERE (the coupler owns the WC3 region data) so
        /situation shows ability can/cannot even with no planner running; on a menu
        frame the gate_anchor (hud_menubar) is absent so nothing extra is computed
        beyond the cheap region reads, and no bogus ability option appears."""
        found = detect.find_anchors(frame, self._anchors, canon=CANON)
        tag, score = detect.derive_phase(found, PHASE_RULES)
        # Sample the state-option regions only when the in-game HUD is present —
        # every state option gates on hud_menubar, so on a menu frame there is
        # nothing to read (RISK 6: empty on menu frames, no extra capture work).
        state = ({name: detect.region_mean(frame, r)
                  for name, r in option_state_regions().items()}
                 if "hud_menubar" in found else {})
        # On the LAN screen, sample ONE cheap brightness read: the top game-list
        # rows (a present host game lights them). This lets the watch_join planner
        # see host availability via Situation["state"]["lan_game"] without an anchor
        # for the (un-anchored) game list. Only on `lan` frames -> no extra work
        # elsewhere (the in-game state above is gated on hud_menubar, disjoint).
        if tag == "lan":
            state["lan_game"] = detect.region_mean(frame, _LAN_GAME_REGION)
        affs, options = read_options(
            found, screen, tag, score, state,
            intent_map=ANCHOR_INTENT, hotkeys=INTENT_HOTKEY,
            key_specs=KEY_AFFORDANCES, option_specs=OPTION_SPECS)
        # On a lobby SCREEN, carry the lobby twin (per-row act coords + self) into
        # the Situation so the join flow can drive the race-set off the twin (the
        # COUPLER populates it — read_situation/read_options are pure + frameless).
        # Gated on the lobby ANCHOR, NOT the tag: the JOINER lobby has no Start
        # button so derive_phase reads `unknown` (not `lobby`) — yet that is exactly
        # the flow that needs the twin, so tag-gating would make it dead code.
        lobby = (self._read_lobby(frame, found)
                 if tag == "lobby" or self._on_lobby(found) else None)
        return {"tag": tag, "score": round(score, 4), "affordances": affs,
                "raw": found, "state": state, "options": options, "lobby": lobby}

    def see(self, frame: str, screen: tuple[int, int],
            query: str | None) -> list[Observation]:
        """One frame -> DISCOVERED Observations via the WC3 TemplatePerceiver
        (multi-scale match over the loaded sprites). `query` narrows to one sprite
        label; None reports every sprite found. No sprites loaded -> []."""
        return self._perceiver.look(frame, screen, query=query)

    def option_state_regions(self) -> dict[str, tuple[float, float, float, float]]:
        """The coupler-owned state regions /situation samples so the STATE-detector
        options have evidence with no planner running (the ability cooldown
        regions). The engine never knows what a region means."""
        return option_state_regions()

    def phase(self, frame: str) -> tuple[str, float, Found]:
        """One frame -> (phase tag, score, anchor dict). The service rebuilds the
        /phase json|anchor|actions payloads from this Found."""
        found = detect.find_anchors(frame, self._anchors, canon=CANON)
        tag, score = detect.derive_phase(found, PHASE_RULES)
        return tag, score, found

    def read_state(self, frame: str, screen: tuple[int, int]) -> GameState:
        """One frame -> the PHASE-AWARE GameState twin (phase 1b, cheap CV only).

        tag reuses the phase derivation (find_anchors + derive_phase, as phase()).
        The extractors are then GATED on tag so the in-game card/selection readers
        never run on a non-game screen (a lobby would otherwise yield a garbage
        card from lobby pixels + spurious ability events):

          - tag == "in_game": fill the command card + selection from cheap CV (as
            before), lobby = None.
          - a lobby SCREEN (_on_lobby: the lobby anchor present — host `lobby` tag
            OR joiner `unknown` tag): read the lobby sub-model (_read_lobby); card =
            [] and selection all-empty (no in-game extraction).
          - anything else (menu/loading/dialog/non-lobby unknown): card = [],
            selection all-empty, lobby = None.

        `screen` is unused (cheap CV is res-independent via normalized boxes) but
        kept for the read_state contract / phase 2."""
        _ = screen
        found = detect.find_anchors(frame, self._anchors, canon=CANON)
        tag, _score = detect.derive_phase(found, PHASE_RULES)

        if tag == "in_game":
            card, selection = self._read_in_game(frame, found)
            # stop_idle: derived from the SAME card read — the configured Stop cell
            # is occupied AND lit (ready). NEEDS-LIVE-VERIFY (cell + lit floor).
            # gold stays None: the exact gold amount needs a SEPARATE digit-OCR
            # reader (a future phase) — NOT attempted here.
            return {"tag": tag, "selection": selection, "card": card,
                    "lobby": None, "minimap": self._read_minimap(frame),
                    "gold": None, "stop_idle": _stop_idle(card),
                    "skill_point": _skill_point(frame),
                    "hero_present": _hero_present(frame),
                    "gold_zero": _gold_zero(frame)}
        if tag == "lobby" or self._on_lobby(found):
            # lobby SCREEN: host `lobby` tag (btn_start_game) OR the lobby anchor
            # (the joiner, whose tag reads `unknown` — no Start button).
            return {"tag": tag, "selection": _empty_selection(), "card": [],
                    "lobby": self._read_lobby(frame, found), "minimap": None,
                    "gold": None, "stop_idle": None, "skill_point": None,
                    "hero_present": None, "gold_zero": None}
        return {"tag": tag, "selection": _empty_selection(), "card": [],
                "lobby": None, "minimap": None, "gold": None,
                "stop_idle": None, "skill_point": None, "hero_present": None,
                "gold_zero": None}

    def _read_in_game(self, frame: str, found: Found
                      ) -> tuple[list[Slot], Selection]:
        """The IN-GAME extractors (run only when tag == in_game). card: each
        command-card cell (col 1..4, row 1..3) -> a Slot from a small NORMALIZED
        box around the cell centre (heroes.card_cell), its mean brightness
        (detect.region_mean) deciding occupied (> EMPTY_FLOOR) and ready (occupied
        and > READY_FLOOR). selection.present = any cell occupied. is_hero from the
        hero_selected anchor; hp/mana from the portrait text only when a hero is
        selected (else None, honest). name stays None (needs OCR/VLM)."""
        card: list[Slot] = []
        for col in range(1, 5):
            for row in range(1, 4):
                cx, cy = heroes.card_cell(col, row)
                box = (cx - _CELL_HALF_W, cy - _CELL_HALF_H,
                       cx + _CELL_HALF_W, cy + _CELL_HALF_H)
                b = detect.region_mean(frame, box)
                occupied = b > EMPTY_FLOOR
                # CHEAP pass: the fixed HUD click coord + status, every frame. The
                # RICH fields (hotkey/tooltip/identity) stay None until a later
                # hover/discover pass fills them.
                card.append({"col": col, "row": row, "nx": cx, "ny": cy,
                             "brightness": b, "occupied": occupied,
                             "ready": occupied and b > READY_FLOOR,
                             "hotkey": None, "tooltip": None, "identity": None})
        hero = found.get(_HERO_ANCHOR)
        is_hero = hero is not None and hero["score"] >= ACTION_THRESHOLD
        # HP/mana text only exists when a hero is selected -> None otherwise (honest).
        hp_frac = (detect.region_color_ratio(frame, _HP_REGION, _HP_COLOR_BGR,
                                             full_baseline=_HP_FULL_BASELINE)
                   if is_hero else None)
        mana_frac = (detect.region_color_ratio(frame, _MANA_REGION, _MANA_COLOR_BGR,
                                               full_baseline=_MANA_FULL_BASELINE)
                     if is_hero else None)
        selection: Selection = {
            "present": any(s["occupied"] for s in card),
            "is_hero": is_hero, "name": None,
            "hp_frac": hp_frac, "mana_frac": mana_frac}
        return card, selection

    def _read_minimap(self, frame: str) -> MinimapState:
        """One in_game frame -> the MinimapState sub-model (cheap CV only).

        enemy_strength / own_strength: blip-colour pixel density inside the minimap
        region (detect.region_color_ratio with full_baseline=1.0 -> raw density of
        the team colour). camera: the bright-white viewport box — threshold the
        minimap crop on high grayscale, take the centroid of the white pixels, and
        normalize WITHIN the minimap region (None if no white pixels found).
        enemy_near_base: derived threat flag — True/False once there is ANY enemy
        signal (enemy_strength compared to _MINIMAP_THREAT), else None (unknown).

        Geometry/colours are MEASURED LIVE @ 640x480 (env-overridable to re-tune)."""
        enemy_strength = detect.region_color_ratio(
            frame, _MINIMAP_REGION, _ENEMY_COLOR_BGR,
            tol=_MINIMAP_COLOR_TOL, full_baseline=1.0)
        own_strength = detect.region_color_ratio(
            frame, _MINIMAP_REGION, _OWN_COLOR_BGR,
            tol=_MINIMAP_COLOR_TOL, full_baseline=1.0)
        camera = self._minimap_camera(frame)
        enemy_near_base: bool | None = (
            None if enemy_strength <= 0.0 else enemy_strength >= _MINIMAP_THREAT)
        return {"enemy_strength": enemy_strength, "own_strength": own_strength,
                "camera": camera, "enemy_near_base": enemy_near_base}

    def _minimap_camera(self, frame: str) -> tuple[float, float] | None:
        """The white viewport-box centre, NORMALIZED 0..1 WITHIN the minimap region.

        Crop the minimap region, isolate PURE-WHITE pixels in HSV (value high, sat
        low — the box outline; the saturated yellow-green panel border is excluded),
        and take their centroid. None when no white pixels found (no box visible).
        Cheap CV, no OCR. The frame-load / empty-crop failure modes mirror
        detect.region_mean. MEASURED: ~25 pure-white pixels form a partial rectangle
        near the bottom of the minimap (camera viewport)."""
        img = cv2.imread(frame)
        if img is None:
            return None
        h = int(img.shape[0])
        w = int(img.shape[1])
        nx0, ny0, nx1, ny1 = _MINIMAP_REGION
        x0 = max(0, min(w, round(nx0 * w)))
        x1 = max(0, min(w, round(nx1 * w)))
        y0 = max(0, min(h, round(ny0 * h)))
        y1 = max(0, min(h, round(ny1 * h)))
        if x1 <= x0 or y1 <= y0:
            return None
        hsv = cv2.cvtColor(img[y0:y1, x0:x1], cv2.COLOR_BGR2HSV)
        val = hsv[:, :, 2]
        sat = hsv[:, :, 1]
        ys, xs = np.where((val >= _MINIMAP_WHITE_V) & (sat <= _MINIMAP_WHITE_S))
        if xs.size == 0:
            return None
        cw = float(x1 - x0)
        ch = float(y1 - y0)
        cx = float(xs.mean()) / cw if cw > 0 else 0.0
        cy = float(ys.mean()) / ch if ch > 0 else 0.0
        return (round(cx, 4), round(cy, 4))

    def _on_lobby(self, found: Found) -> bool:
        """True when the frame shows a lobby SCREEN (host OR joiner). The joiner
        lobby has no Start button, so derive_phase reads `unknown` (not `lobby`) —
        so the lobby twin must gate on the lobby SCREEN ANCHOR (the 'Forces of
        Light' header, common to both), NOT the phase tag, or the joiner (the flow
        that needs the twin) never gets it. The editable-dropdown anchor (_A_SELF)
        is accepted as a second positive signal."""
        for name in (_LOBBY_ANCHOR, _A_SELF):
            a = found.get(name)
            if a is not None and a["score"] >= detect.THRESHOLD:
                return True
        return False

    def _row_blue_dom(self, frame: str,
                      band: tuple[float, float, float, float]) -> float:
        """Blue-dominance (meanB - max(meanG,meanR)) of a NORMALIZED band — the
        race-column probe for SELF detection. The bot's own editable race dropdown
        is strongly blue (MEASURED LIVE: ~46.7 on the self row vs <1.5 elsewhere),
        a race-INDEPENDENT signal. Mirrors _minimap_camera's cv2 crop; returns 0.0
        on imread failure / an empty crop."""
        img = cv2.imread(frame)
        if img is None:
            return 0.0
        h = int(img.shape[0])
        w = int(img.shape[1])
        nx0, ny0, nx1, ny1 = band
        x0 = max(0, min(w, round(nx0 * w)))
        x1 = max(0, min(w, round(nx1 * w)))
        y0 = max(0, min(h, round(ny0 * h)))
        y1 = max(0, min(h, round(ny1 * h)))
        if x1 <= x0 or y1 <= y0:
            return 0.0
        crop = img[y0:y1, x0:x1]
        mean_b = float(crop[:, :, 0].mean())
        mean_g = float(crop[:, :, 1].mean())
        mean_r = float(crop[:, :, 2].mean())
        return mean_b - max(mean_g, mean_r)

    def _read_lobby(self, frame: str, found: Found) -> LobbyState:
        """One lobby frame -> the LobbyState sub-model (cheap CV, host OR joiner).

        Per slot row (captured Y centres), classify the slot KIND by region-scoped
        template-matching the name-column band:
          * lobby_open present   -> "open"
          * lobby_computer present-> "computer"
          * else a lit name band -> "player" (an occupant we can't label cheaply)
          * else                 -> "empty"
        Read the RACE off the race-column band (race_human / race_random; else None
        = unknown — only the races a player has actually picked are visible). Each
        slot also carries the NORMALIZED click target of its OWN race-dropdown:
        nx = midpoint of the race column band, ny = the row's captured Y centre.
        Map name stays None (best-effort).

        All reads are region-scoped (match only inside the row/column band) so the
        same small label in many rows is disambiguated by WHERE it matches.

        SELF detection is RACE-INDEPENDENT (the editable dropdown the bot's own row
        carries exists BEFORE the race is ever set), priority:
          (i)  PRIMARY — the row with the MAX race-column BLUE-DOMINANCE, when that
               max exceeds _LOBBY_SELF_BLUE_DOM. The bot's own editable race dropdown
               is strongly blue (MEASURED LIVE: ~46.7 on the self row vs <1.5 on every
               other row), so this is the robust race-independent signal. It replaces
               the old straddling-anchor heuristic (see (iii)).
          (ii) else the unique row whose race reads "human" (post-set confirmation /
               fallback when the blue dropdown is not clearly present).
          (iii) LAST RESORT — the row nearest the lobby_race_dropdown anchor (_A_SELF).
               UNRELIABLE: today's crop straddles two rows and mis-picked the wrong
               row TWICE live (it chose an Open slot, not our player row), so it is
               only used when neither (i) nor (ii) yields a row.
        Exactly ONE slot is marked is_self True (prefer (i))."""
        slots: list[LobbySlot] = []
        human_row = -1
        best_blue_row = -1
        best_blue = _LOBBY_SELF_BLUE_DOM        # only a row ABOVE the floor can win
        rx0, rx1 = _LOBBY_RACE_X
        race_mid = round((rx0 + rx1) / 2.0, 4)
        for i in range(_LOBBY_ROWS):
            ny = _LOBBY_ROW_Y[i]
            y0, y1 = ny - _LOBBY_ROW_HALF_H, ny + _LOBBY_ROW_HALF_H
            nx0, nx1 = _LOBBY_NAME_X
            name_band = (nx0, y0, nx1, y1)
            kind = "empty"
            if self._row_has(frame, _A_OPEN, name_band):
                kind = "open"
            elif self._row_has(frame, _A_COMPUTER, name_band):
                kind = "computer"
            elif detect.region_mean(frame, name_band) > EMPTY_FLOOR:
                kind = "player"
            race_band = (rx0, y0, rx1, y1)
            # PRIMARY self signal: race-column blue-dominance (race-independent).
            blue = self._row_blue_dom(frame, race_band)
            if blue > best_blue:
                best_blue = blue
                best_blue_row = i
            race: str | None = None
            if kind != "open" and kind != "empty":
                if self._row_has(frame, _A_RACE_HUMAN, race_band):
                    race = "human"
                    if human_row < 0:
                        human_row = i           # the bot's Human race (post-set)
                elif self._row_has(frame, _A_RACE_RANDOM, race_band):
                    race = "random"
            slots.append({"row": i + 1, "kind": kind, "race": race,
                          "is_self": False, "nx": race_mid, "ny": round(ny, 4)})
        # SELF, RACE-INDEPENDENT priority: (i) the MAX-blue-dominance row (above the
        # floor) wins; (ii) else the Human row; (iii) last-resort the nearest-anchor
        # row (UNRELIABLE — mis-picked live, kept only as a final fallback).
        self_row = -1
        if best_blue_row >= 0:
            self_row = best_blue_row
        elif human_row >= 0:
            self_row = human_row
        else:
            anchor = found.get(_A_SELF)
            if anchor is not None and anchor["score"] >= detect.THRESHOLD:
                ay = anchor["ny"]
                self_row = min(range(_LOBBY_ROWS),
                               key=lambda i: abs(_LOBBY_ROW_Y[i] - ay))
        if self_row >= 0:
            slots[self_row]["is_self"] = True
        # map name needs OCR/template -> None until the map region read lands.
        return {"slots": slots, "map": None}

    def _row_has(self, frame: str, anchor: str,
                 band: tuple[float, float, float, float]) -> bool:
        """True if `anchor`'s template matches inside the NORMALIZED `band` at/above
        the lobby match floor. Missing template -> False (anchor not loaded yet)."""
        tmpl = self._anchors.get(anchor)
        if tmpl is None:
            return False
        return detect.match_in_region(frame, tmpl, band, canon=CANON) >= _LOBBY_MATCH

    def decide(self, state: GameState, hero: str = "frog") -> list[Decision]:
        """The twin -> recommended actions (the situation->decision layer). Pure;
        the WC3 policy lives in apps/wc3/policy.decide. `hero` selects WHICH hero's
        ability policy to apply (the routine threads its configured hero so a non-frog
        hero reacts with its OWN abilities, not the frog default)."""
        return policy.decide(state, hero)

    async def enact(self, decision: Decision, effector: Effector) -> None:
        """Execute ONE Decision on the device (the actor's act seam — core.actor
        injects this so the engine stays app-agnostic). Maps each WC3 action to its
        device ops; idle/alert/wait do nothing here (the actor settles on those).

          cast        -> recentre the camera on the hero (select_key x2, the in-game
                         centring trick), arm the ability (its HOTKEY if the spec has
                         one, else click the icon/target), then the aim (aim_target).
                         Mirrors flows.CastPlanner's per-cast chain.
          select_hero -> press the first-hero hotkey.
          retreat     -> select the hero, then RIGHT-click the minimap at the base
                         point: a move order sending the hero home (camera-
                         independent, via geometry). The select makes the order
                         target the hero; the minimap right-click is the world
                         move-to-base."""
        action = decision["action"]
        if action == "cast":
            await self._enact_cast(decision, effector)
        elif action == "select_hero":
            await effector.key(_SELECT_HERO_KEY)
        elif action == "retreat":
            nx, ny = geometry.recenter_click(_MINIMAP_REGION, policy.RETREAT_BASE)
            await effector.key(_SELECT_HERO_KEY)   # select the hero so the order targets it
            await effector.wait(0.3)
            await effector.rclick(nx, ny)          # right-click minimap base -> move hero home

    async def _enact_cast(self, decision: Decision, effector: Effector) -> None:
        """The cast chain: select -> portrait-locate -> arm -> aim only when targeted.
        select_key selects the hero; a HERO-PORTRAIT click then CENTRES the camera on
        it (camera-independent locate, vs. the brittle 2nd-select-key centring); the
        activate click arms the ability; the aim click fires it AT a point only for a
        targeted ability — a non-targeted (self) ability fires on activation alone, so
        the aim click is SKIPPED. Resolves the hero's select_key from the ABILITIES
        registry by the decision's ability name; coords come off the decision
        (target=icon, aim_target=aim), falling back to the registry spec. No spec /
        no icon -> skip (can't cast)."""
        ability = decision["ability"]
        spec = None
        if ability is not None:
            spec = next((s for (_h, a), s in heroes.ABILITIES.items() if a == ability), None)
        if spec is None:
            return
        activate = decision["target"] or heroes.ability_activate(spec)
        aim = decision.get("aim_target") or spec["target"] or (0.5, 0.45)
        await effector.key(spec["select_key"])           # select the hero
        await effector.wait(0.4)
        await effector.click(_HERO_PORTRAIT[0], _HERO_PORTRAIT[1])  # centre camera on it
        await effector.wait(0.4)
        # ARM the ability. Prefer the ability's OWN HOTKEY when the spec carries one
        # (spec["hotkey"], e.g. "w" for a slot-2 skill): a keypress is res-independent
        # and CAN'T mis-click a neighbouring/empty card cell the way a coord click can
        # (the CLAUDE.md "prefer hotkeys where one exists" rule). hotkey None -> fall
        # back to clicking the card icon (unchanged for every spec still on a cell).
        hotkey = spec["hotkey"]
        if hotkey:
            await effector.key(hotkey)                   # arm via hotkey (robust)
        else:
            await effector.click(activate[0], activate[1])  # fallback: click the icon
        await effector.wait(0.3)
        if spec["targeted"]:                             # self-cast fires on activation
            await effector.click(aim[0], aim[1])

    def flow(self, name: str, goal: str) -> tuple[Planner, str, GuardFn]:
        """A named behaviour -> its (planner, resolved goal, guard_fn) — the WC3
        flow registry (flows.make_planner)."""
        return flows.make_planner(name, goal)

    def routine_rules(self, spec: str) -> tuple[list[Rule], str]:
        """A routine `spec` ("<hero> [lane]") -> (the WC3 common rule list, the
        resolved hero). The service asks the coupler for the rules (like it asks for
        flow()) so core/ stays app-agnostic — the rule DATA + predicates live here.
        The hero is returned so the service can thread it into the react path
        (coupler.decide(twin, hero)). Raises on an unknown hero."""
        rules, cfg = routine.routine_rules(spec)
        return rules, cfg.hero

    def simple_routine_rules(self, spec: str) -> tuple[list[Rule], str]:
        """A routine `spec` -> (the WC3 SIMPLE rule list, the resolved hero). The
        sibling of routine_rules for the Stage-1 dashboard mode: the three reliable
        in-game intents only (share/pick/send_money from SIMPLE_RULESET), each
        runtime-toggleable via the IntentBoard the service seeds from these rule
        names. Same seam discipline (core/ asks the coupler; the rule data lives
        here); raises on an unknown hero."""
        rules, cfg = routine.simple_routine_rules(spec)
        return rules, cfg.hero

    def pickable_heroes(self) -> list[str]:
        """The selectable hero roster for the dashboard dropdown — the distinct
        pick-ready heroes (alias-collapsed; first entry is the default). Currently
        frog, admiral, thief, lord, assassin, child."""
        return heroes.pickable_heroes()
