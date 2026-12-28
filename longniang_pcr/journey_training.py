"""Partial CN observations for single battles. Never rewrite the packaged profiles."""
from functools import lru_cache
from hashlib import sha256
import json
from math import ceil, floor

from .battle_panels import _unique_stats
from .paths import PROJECT_ROOT

_STATS = ("hp", "atk", "matk", "pdef", "mdef")
_COLUMNS = (10, 11, 13, 12, 14)


@lru_cache(maxsize=1)
def profiles():
    try:
        raw = (PROJECT_ROOT / "data/battle_training.json").read_bytes()
    except OSError:
        return {}
    if sha256(raw).hexdigest() != "fb903928eee3b41af3851730ab2826f3131838ed1c75cd82df2e44c0c22cfa15":
        return {}
    return json.loads(raw)["units"]


def observed(player, source):
    if not player or source.get("ownership") != "owned" or source.get("reference_fields") != []:
        return None
    unknown = source.get("reference_unique_slots", ("1", "2"))
    return [player["level"], player["rank"], player["rarity"],
            None if "1" in unknown else player["uniqueEqLv"],
            None if "2" in unknown else player["uniqueEq2Lv"]]


def difference(profile, vector, values):
    level, rank, star, first, second = values
    base = int(vector[1])
    if (rank != profile["rank"] or star != profile["star"] or [rank, star] != list(vector[2:4])
            or min(level, base) < profile["reforge_min"]
            or max(level, base) > min(profile["reforge_max"] or 374, 374)):
        return
    items = profile.get("unique", {})
    before = {n: int(vector[int(n)+3]) for n in items}
    after = dict(before)
    for n, value in (("1", first), ("2", second)):
        if value is None or value == vector[int(n)+3]:
            continue
        # A skill unlock changes the kit, not just the stats.
        if n not in before or min(before[n], value) < 0 or max(before[n], value) > items[n]["reference_level"]:
            return
        after[n] = value
    left, right = _unique_stats(items, before), _unique_stats(items, after)
    delta = []
    for stat in _STATS:
        start, rate = profile["growth"].get(stat, (0, 0))
        def at(lv):
            return floor(start + rate * (lv - profile["level"]) + .500000001)
        delta.append(at(level) - at(base) + right.get(stat, 0) - left.get(stat, 0))
    return [level, after.get("1", vector[4]), after.get("2", vector[5])], delta


def scaled(actor, terms, delta):
    element, role, lane, builds = actor
    tree, alpha, mastery, _ = terms
    bonus = mastery.get(role, (0,) * 5)
    result = []
    for i, (value, change) in enumerate(zip(builds["account"], delta)):
        rate = tree[element][i]
        # The additive element attack is already in the unmodified growth path.
        tree_delta = ceil((value + change) * rate / 10000) - ceil(value * rate / 10000)
        points = alpha[i] + (bonus[i] if i in (0, lane, 3, 4) else 0)
        result.append(change + tree_delta + change * points / 10000)
    return result


def prepare(model, state):
    # An earlier job may have used a different skill/equipment profile.
    if hasattr(model, "activate_versions"):
        model.activate_versions(state)
    growth = model.growth
    current = growth.encode(state["account_growth"]) if "account_growth" in state else growth.anchors[state["growth"]]
    projected = {}
    for u, label in state["roster"]:
        values = state["training_observed"].get(u)
        if label != "account" or not values or u not in profiles() or u not in growth.actors:
            continue
        row = model.forecast.baseline.data["units"][u]["profiles"][label]["account"][0]
        result = difference(profiles()[u], row, values)
        if result:
            header, delta = result
            actor = growth.actors[u]
            projected[u] = (header, scaled(actor, growth.terms(current), delta),
                            scaled(actor, growth.terms(growth.anchors["account"]), delta))
    if projected:
        state["training_projection"] = projected


def install(model):
    opening = model.opening

    def apply(state, quest):
        op, battle = opening(state, quest)
        updates = state.get("training_projection")
        if not updates:
            return op, battle
        # Copy only touched account vectors. Reference windows and skill measurements stay unchanged.
        units = battle.data["units"].copy()
        for u, (header, delta, _) in updates.items():
            if battle.pool.get(u) != "account":
                continue
            profiles = units[u]["profiles"].copy()
            pages = profiles["account"].copy()
            row, windows = pages[battle.growth]
            row = list(row)
            row[1], row[4], row[5] = header
            for column, value in zip(_COLUMNS, delta):
                row[column] += value
            pages[battle.growth] = [row, windows]
            profiles["account"] = pages
            units[u] = dict(units[u], profiles=profiles)
        return op, type(battle)(dict(battle.data, units=units), op)
    model.opening = apply
