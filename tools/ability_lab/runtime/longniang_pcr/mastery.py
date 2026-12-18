"""Owned-profile mastery estimates from the pinned CN growth tables."""
from __future__ import annotations

import json
from functools import lru_cache

from . import config
from .engine_data import ENGINE_DATA

DEFAULT_STATE = (5, 3)
SLOT_PARAMETERS = {
    "attack": ("attack", "crit", "damage_dealt", "normal_attack"),
    "break": ("attack", "crit", "crit_damage", "normal_attack"),
    "buff": ("hp", "pdef", "mdef", "buff"),
    "debuff": ("hp", "pdef", "mdef", "debuff"),
    "support": ("hp", "pdef", "mdef", "first_action_tp"),
    "heal": ("hp", "pdef", "mdef", "heal"),
    "tank": ("hp", "pdef", "mdef", "status_resist"),
    "jam": ("hp", "attack", "status_hit", "status_resist"),
}
PERSONAL_TP = "first_action_personal_tp"
settings_revision = 0
DAMAGE = ("d1", "d3", "opening_aoe", "opening_aoe_total")
EFFECT_GROWTH = {
    "pbuff": "buff", "mbuff": "buff", "pbreak": "debuff", "mbreak": "debuff",
    "patkdown": "debuff", "matkdown": "debuff", "heal": "heal", "selfheal": "heal",
}


@lru_cache(maxsize=1)
def _data() -> dict:
    try:
        return json.loads((ENGINE_DATA / "ability_mastery.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


@lru_cache(maxsize=1)
def _settings() -> dict:
    setting = config.load().get("mastery")
    return setting if isinstance(setting, dict) else {}


def reload_settings() -> None:
    """Reload on the next lookup if settings were edited in this process."""
    global settings_revision
    _settings.cache_clear()
    _growth.cache_clear()
    settings_revision += 1


@lru_cache(maxsize=8)
def _growth(role: str) -> dict:
    state = _settings().get(role, DEFAULT_STATE)
    if not (isinstance(state, (list, tuple)) and len(state) == 2 and all(type(x) is int for x in state)):
        state = DEFAULT_STATE
    level, stars = state
    if (level, stars) == (0, 0):
        return {}
    if not 1 <= level <= 5 or not 0 <= stars <= 5:
        level, stars = DEFAULT_STATE
    index = (level - 1) * 6 + stars
    return {key: values[index] for key, values in _data().get("roles", {}).get(role, {}).items()}


def battle_growth(name: str, slots=None) -> dict:
    unit = _data().get("units", {}).get(name)
    if not unit:
        return {}
    role = unit["role"]
    cards = slots.get(role) if isinstance(slots, dict) else None
    base = _growth(role)
    if not isinstance(cards, dict):
        return base
    result = dict(base)
    values = _data()["roles"].get(role, {})
    for slot, key in enumerate(SLOT_PARAMETERS.get(role, ()), 1):
        card = cards.get(str(slot))
        if not isinstance(card, dict) or key not in values:
            continue
        level, stars = card.get("level"), card.get("stars")
        if type(level) is not int or type(stars) is not int:
            continue
        if (level, stars) == (0, 0):
            result.pop(key, None)
        elif 1 <= level <= 5 and 0 <= stars <= 5:
            result[key] = values[key][(level - 1) * 6 + stars]
    return result


def adjust(name: str | None, scores: dict[str, float], scales: dict, slots=None) -> None:
    """Apply the configured estimate in place, preserving base zero and unknown tags."""
    unit = _data().get("units", {}).get(name)
    if unit is None:
        return
    growth = battle_growth(name, slots)
    if not growth:
        return
    atk_gain = growth.get("attack", 0.0) / 100
    hp_factor = 1 + growth.get("hp", 0.0) / 100
    crit = unit["crit"]
    # Same-level expectation as in battle.py. Use the ratio so the original
    # pre-crit score scale is preserved when no mastery is applied.
    base_chance = min(1.0, crit * 0.0005)
    new_chance = min(1.0, crit * (1 + growth.get("crit", 0.0) / 100) * 0.0005)
    crit_factor = (1 + new_chance * (1 + 2 * growth.get("crit_damage", 0.0) / 100)) / (1 + base_chance)
    damage_factor = crit_factor * (1 + growth.get("damage_dealt", 0.0) / 100)
    atk_deltas = unit.get("attack_deltas", {})

    for tag in set(atk_deltas) | set(DAMAGE) | set(EFFECT_GROWTH) | {"ptank", "mtank"}:
        score, scale = scores.get(tag, 0), scales.get(tag)
        if not 0 < score < 100 or not scale:
            continue
        raw = scale * score / (100 - score)
        adjusted = raw + atk_gain * atk_deltas.get(tag, 0.0)
        if tag in DAMAGE:
            if tag in ("d1", "d3"):
                # Estimate relative change only on the recognized normal
                # portion, using one percent per displayed mastery point.
                normal = min(adjusted, unit["normal_damage"] * (1 + atk_gain))
                adjusted += normal * growth.get("normal_attack", 0.0) / 100
            adjusted *= damage_factor
        elif tag in ("ptank", "mtank"):
            defense = "pdef" if tag == "ptank" else "mdef"
            base_def = unit[defense]
            adjusted *= hp_factor * (1 + base_def / (100 + base_def) * growth.get(defense, 0.0) / 100)
        elif tag in EFFECT_GROWTH:
            # The scope is documented, but points-to-magnitude is unverified.
            # Use the same explicit one-percent-per-point scoring proxy here.
            adjusted *= 1 + growth.get(EFFECT_GROWTH[tag], 0.0) / 100
        if adjusted != raw:
            scores[tag] = round(100 * adjusted / (adjusted + scale), 2)

    tp = growth.get("first_action_tp", 0.0)
    if tp:
        scores[PERSONAL_TP] = min(100.0, tp / 10.0)
