#!/usr/bin/env python3
"""policy.py — decide what to do FROM the twin (the situation -> decision layer).

The GameState twin (core/engine/model.py, filled by coupler.read_state) says what
IS. `decide(state)` is the PURE policy that turns that into what to DO — the bot
"reading the situation" the way the user framed it: see the model, know the
situation, pick the action. No device, no I/O: GameState in, a list of Decisions
out — trivially testable + legible (exposed at GET /decide so you can SEE the
bot's reasoning).

Policy (cheap-CV twin: selection + hp/mana + per-slot readiness + minimap threat):
  - not in_game            -> wait
  - nothing selected       -> select_hero (so subsequent reads see the card; gated
                              on selection.present ALONE — is_hero is perpetually
                              None until phase-2 reads it, so it can't gate here)
  - enemy near base        -> `retreat` (recentre on base; pre-empts routine casts)
  - hp below LOW_HP        -> an `alert` Decision (no heal action exists yet)
  - each registered ability whose CARD SLOT is ready -> a `cast` Decision (carries
    both `target` = the icon to click and `aim_target` = where the cast lands)
  - nothing to do          -> idle

Abilities are mapped to a card slot by their `activate` coord (apps/wc3/heroes.py
ABILITIES) -> the nearest grid cell -> the twin's Slot.ready for that cell. Adding
an ability is one ABILITIES entry; the policy needs no change.
"""
from __future__ import annotations

import os

from core.engine import geometry
from core.engine.model import Decision, GameState

from apps.wc3 import heroes

LOW_HP = 0.35      # hp_frac below this -> surface a low-hp alert (env-tunable later)
LOW_MANA = 0.2     # mana_frac below this -> surface a low-mana alert (absorbed from
                   # the sibling bot's Go-Home-Mana threshold; mirrors LOW_HP)


def _point_env(name: str, default: tuple[float, float]) -> tuple[float, float]:
    v = os.environ.get(name)
    if not v:
        return default
    p = v.split()
    return (float(p[0]), float(p[1]))


# Where "base" sits in MINIMAP space [0,1]^2 — the retreat decision recentres the
# camera there (the enact maps it to a minimap click via geometry.recenter_click).
# No base detection yet, so a tunable blind default. Shared with coupler.enact
# (which reads policy.RETREAT_BASE for the click).
# MEASURED-LIVE 2026-06-21 (sf1, Dark map): the base sits at the minimap BOTTOM, not
# the centre. The old placeholder (0.5,0.5) = map-centre was ~0.41 away from the
# camera-at-base read (0.457,0.908) — so camera_drift > RETREAT_DRIFT was True EVERY
# cycle, retreat sat at decide()'s index 0 forever and STARVED the cast-anytime buff
# (mana never moved). Calibrated to the live base so retreat is suppressed while the
# camera frames base (the common case) and the buff-spam cast becomes the live action.
# Env-overridable (SF_RETREAT_BASE) for other maps.
RETREAT_BASE = _point_env("SF_RETREAT_BASE", (0.46, 0.91))
# How far the camera must sit from base (minimap-space Euclidean, geometry.
# camera_drift) before a retreat recentre is worth a click — below it the view
# already frames base, so retreat is suppressed (no redundant camera jump).
RETREAT_DRIFT = float(os.environ.get("SF_RETREAT_DRIFT", "0.1"))

# CAST-ANYTIME: by default emit a cast EVERY cycle (the game enforces the real
# cooldown). SF_CAST_REQUIRE_READY=1 restores the off-cooldown gate (only cast when
# the card slot reads ready) — for a hero where spamming a cooling cast mis-clicks.
_REQUIRE_READY = bool(os.environ.get("SF_CAST_REQUIRE_READY"))


def _slot_of(activate: tuple[float, float]) -> tuple[int, int]:
    """The card cell (col,row, 1-based) nearest an ability's activate coord — so the
    twin's Slot.ready for that cell tells us if the ability is off cooldown."""
    ax, ay = activate
    col = min(range(len(heroes.CARD_COL_X)), key=lambda i: abs(heroes.CARD_COL_X[i] - ax)) + 1
    row = min(range(len(heroes.CARD_ROW_Y)), key=lambda j: abs(heroes.CARD_ROW_Y[j] - ay)) + 1
    return col, row


def _ready(state: GameState, col: int, row: int) -> bool:
    """Is the twin's card cell (col,row) ready (off cooldown)?"""
    for s in state["card"]:
        if s["col"] == col and s["row"] == row:
            return s["ready"]
    return False


def decide(state: GameState, hero: str = "frog") -> list[Decision]:
    """The twin -> the recommended actions (highest-value first). Pure.

    Priority (the list is ordered; consumers act on the first applicable):
      not in_game           -> wait
      nothing selected      -> select_hero (gated on selection.present ALONE)
      enemy near base       -> retreat (recentre on base — SNAPSHOT signal, the
                               minimap's enemy_near_base; pre-empts routine casts)
      hp below LOW_HP       -> alert (no heal action yet)
      mana below LOW_MANA   -> alert (low-mana; no recover action yet)
      each ready ability    -> cast (its slot is off cooldown)
      nothing to do         -> idle

    SNAPSHOT-only (no cross-frame events) so the signature + the /decide payload
    are unchanged: enemy_near_base already folds the threat read into the current
    minimap snapshot; hp_frac is a snapshot field."""
    tag = state["tag"]
    if tag != "in_game":
        return [{"action": "wait", "ability": None, "reason": f"not in game (tag={tag})", "target": None}]

    sel = state["selection"]
    # Gate on selection.present ALONE: is_hero is perpetually None (phase-2, never
    # read — see core/engine/model.Selection), so `not sel["is_hero"]` would always
    # be True and trap the policy here forever, never casting. present-only is the
    # intended "nothing selected -> reselect hero" invariant AND it unblocks casting.
    if not sel["present"]:
        return [{"action": "select_hero", "ability": None,
                 "reason": "nothing selected — select the hero to read/act on its abilities",
                 "target": None}]

    out: list[Decision] = []

    # THREAT first (pre-empts routine casts): the minimap's derived enemy_near_base
    # flag. retreat recentres the camera on the base (the enact maps it to a minimap
    # click); target=None — the base coord is geometry the app layer computes.
    mm = state["minimap"]
    if mm is not None and mm["enemy_near_base"] is True:
        # gate on camera drift: only retreat-recentre if the camera is NOT already
        # framing base (camera unknown -> recentre to be safe). Avoids a redundant
        # camera jump when the view is already home.
        cam = mm["camera"]
        if cam is None or geometry.camera_drift(cam, RETREAT_BASE) > RETREAT_DRIFT:
            out.append({"action": "retreat", "ability": None,
                        "reason": f"enemy near base (strength {mm['enemy_strength']:.0%}) — recentre on base",
                        "target": None})

    hp = sel["hp_frac"]
    if hp is not None and hp < LOW_HP:
        out.append({"action": "alert", "ability": None,
                    "reason": f"hero hp low ({hp:.0%}) — no heal action yet", "target": None})

    mana = sel["mana_frac"]
    if mana is not None and mana < LOW_MANA:
        out.append({"action": "alert", "ability": None,
                    "reason": f"hero mana low ({mana:.0%})", "target": None})

    for (_h, ability), spec in heroes.ABILITIES.items():
        if heroes.find_ability(hero, ability) != spec:   # belongs to `hero` (alias-resolved)
            continue
        activate = heroes.ability_activate(spec)
        col, row = _slot_of(activate)
        # CAST-ANYTIME (default): emit the cast EVERY cycle, NOT gated on the readiness
        # read — the GAME enforces the real cooldown (arming a cooling ability is a
        # harmless no-op, and a self/hero-targeted aim lands on the hero = a re-select,
        # no move), so this maximises buff-spam and can't under-fire on a stale/missed
        # ready read. Set SF_CAST_REQUIRE_READY=1 to restore the off-cooldown gate.
        if _REQUIRE_READY and not _ready(state, col, row):
            continue
        out.append({"action": "cast", "ability": ability,
                    "reason": f"{ability} (slot {col},{row}, ready={_ready(state, col, row)})",
                    "target": activate, "aim_target": spec["target"]})

    if not out:
        out.append({"action": "idle", "ability": None, "reason": "hero up, nothing threatening", "target": None})
    return out
