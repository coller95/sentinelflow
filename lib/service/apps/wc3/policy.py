#!/usr/bin/env python3
"""policy.py — decide what to do FROM the twin (the situation -> decision layer).

The GameState twin (core/engine/model.py, filled by coupler.read_state) says what
IS. `decide(state)` is the PURE policy that turns that into what to DO — the bot
"reading the situation" the way the user framed it: see the model, know the
situation, pick the action. No device, no I/O: GameState in, a list of Decisions
out — trivially testable + legible (exposed at GET /decide so you can SEE the
bot's reasoning).

Phase-1 policy (cheap-CV twin: selection + hp/mana + per-slot readiness):
  - not in_game            -> wait
  - no hero selected       -> select_hero (so subsequent reads see the card)
  - hp below LOW_HP        -> an `alert` Decision (no retreat/heal action exists yet)
  - each registered ability whose CARD SLOT is ready -> a `cast` Decision
  - nothing to do          -> idle

Abilities are mapped to a card slot by their `activate` coord (apps/wc3/heroes.py
ABILITIES) -> the nearest grid cell -> the twin's Slot.ready for that cell. Adding
an ability is one ABILITIES entry; the policy needs no change.
"""
from __future__ import annotations

from core.engine.model import Decision, GameState

from apps.wc3 import heroes

LOW_HP = 0.35      # hp_frac below this -> surface a low-hp alert (env-tunable later)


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
    """The twin -> the recommended actions (highest-value first). Pure."""
    tag = state["tag"]
    if tag != "in_game":
        return [{"action": "wait", "ability": None, "reason": f"not in game (tag={tag})", "target": None}]

    sel = state["selection"]
    if not sel["present"] or not sel["is_hero"]:
        return [{"action": "select_hero", "ability": None,
                 "reason": "no hero selected — select it to read/act on its abilities",
                 "target": None}]

    out: list[Decision] = []
    hp = sel["hp_frac"]
    if hp is not None and hp < LOW_HP:
        out.append({"action": "alert", "ability": None,
                    "reason": f"hero hp low ({hp:.0%}) — no retreat/heal action yet", "target": None})

    for (_h, ability), spec in heroes.ABILITIES.items():
        if heroes.find_ability(hero, ability) != spec:   # belongs to `hero` (alias-resolved)
            continue
        col, row = _slot_of(spec["activate"])
        if _ready(state, col, row):
            out.append({"action": "cast", "ability": ability,
                        "reason": f"{ability} ready (slot {col},{row})", "target": spec["activate"]})

    if not out:
        out.append({"action": "idle", "ability": None, "reason": "hero up, nothing off cooldown", "target": None})
    return out
