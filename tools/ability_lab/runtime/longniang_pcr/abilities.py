"""Static ability tags for strategy scoring. A tag score is on a 0–100 scale."""
from __future__ import annotations

from functools import lru_cache
import json
import hashlib
import warnings
from math import isfinite

from . import mastery
from .paths import PROJECT_ROOT
from .engine_data import ENGINE_DATA


def rotation_inputs(root):
    inputs = {"model": "cn-gold5-neutral-mastery-action-timing-ub-log-alpha"}
    for name in ("battle.json", "ability_tags.json", "battle_timing.json"):
        path = (root if name == "ability_tags.json" else ENGINE_DATA) / name
        if name == "battle_timing.json" and not path.is_file():
            continue
        with path.open("rb") as stream:
            inputs[name] = hashlib.file_digest(stream, "sha256").hexdigest()
    return inputs


@lru_cache(maxsize=1)
def _rotations():
    root = PROJECT_ROOT / "data"
    path = root / "rotation_scores.json"
    if not path.exists():
        return {}
    document = json.loads(path.read_text(encoding="utf8"))
    if document.get("inputs") != rotation_inputs(root):
        warnings.warn("模拟输出分与当前角色资料版本不符，本次使用静态标签")
        return {}
    return document["scores"]


@lru_cache(maxsize=1)
def _dataset() -> dict:
    path = PROJECT_ROOT / "data" / "ability_tags.json"
    try:
        with path.open(encoding="utf-8") as file:
            data = json.load(file)
        for name, modes in _rotations().items():
            for mode, scores in modes.items():
                panel = data["profiles"].get(name, {}).get(mode)
                if panel and not panel.get("opening_environment"):
                    panel["scores"].update(scores)
        return data
    except FileNotFoundError:
        return {}


def _number(value: object) -> bool:
    return type(value) in (int, float) and isfinite(value)


SIDES = ("phys", "magic")
BOSS_SUPPORT_TAGS = ("pbreak", "mbreak", "pbuff", "mbuff", "tpopen", "speed")
ATTRS = ("fire", "water", "wind", "light", "dark")


def formation_damage(attrs):
    """CN talent_formation_bonus, default row 1. Count every deployed ally."""
    attrs = tuple(attrs)
    factors = (1.0, 1.0, 1.05, 1.10, 1.25, 1.50)
    return {attr: factors[min(5, attrs.count(attr))] for attr in set(attrs) if attr in ATTRS}


# CN action 134000310 targets wind allies. Unknown scopes are not inferred
# from the unit's broad strategy role or aid label.
KNOWN_RECIPIENTS = {
    ("菲欧", "tpopen"): "wind",
    ("日和莉（沙漠）", "tpopen"): "dark",
    ("银莲（夏日）", "tpopen"): "light",
    ("胡桃（舞台）", "heal"): "phys",
    ("胡桃（舞台）", "tpopen"): "phys",
}


def official_role(name):
    return _dataset().get("official_roles", {}).get(name)


def adaptive_damage(unit) -> dict | None:
    spec = _dataset().get("adaptive_damage", {}).get(getattr(unit, "name", None))
    if spec and spec.get("condition") == "lower_magic_defense":
        normal, alternative = spec.get("default"), spec.get("alternative")
        if normal in SIDES and alternative in SIDES and normal != alternative:
            return spec
    return None


def damage_sides(unit, tweak: dict | None = None) -> tuple[str, ...]:
    """Potential lanes; enemy defenses can change after the party is assembled."""
    adaptive = adaptive_damage(unit)
    if adaptive:
        normal, alternative = adaptive["default"], adaptive["alternative"]
        return normal, alternative
    atk = getattr(unit, "atk", None)
    return (atk,) if atk in SIDES else ()


def damage_side(unit, tweak: dict | None = None, preferred: str | None = None) -> str | None:
    """Project one damage lane at the supplied defense values."""
    lanes = damage_sides(unit, tweak)
    if len(lanes) > 1:
        context = tweak or {}
        stats = context.get("current_stats") or context.get("stats") or {}
        pdef, mdef = stats.get("pdef"), stats.get("mdef")
        if _number(pdef) and _number(mdef):
            return lanes[1] if mdef < pdef else lanes[0]
    return preferred if preferred in lanes else lanes[0] if lanes else None


def starts_physical_tp(unit) -> bool:
    return ("tp_start_phys" in (getattr(unit, "tags", None) or ())
            or getattr(unit, "name", None) == "望（解放者）")


class _ResolvedProfile(dict):
    """A complete effective profile, including intentionally absent tags."""


_baselines: tuple[dict | None, int, dict] = (None, -1, {})


def profile(name: str | None, unlisted: bool = False, *, mastery_slots=None) -> dict[str, float]:
    """Return a fresh map with configured mastery only on the owned profile."""
    global _baselines
    data = _dataset()
    panels = data.get("profiles", {}).get(name)
    if name is None or panels is None:
        return _ResolvedProfile()
    source, revision, baselines = _baselines
    if source is not data or revision != mastery.settings_revision:
        baselines = {}
        _baselines = (data, mastery.settings_revision, baselines)
    key = name, unlisted
    panel = panels.get("loan" if unlisted else "owned", {})
    scores = panel.get("scores", {})
    # This panel has a verified, unconditional environment cast in slot one.
    # Strategy projects the following rotation; battle resolves each cast live.
    environment = panel.get("opening_environment")
    if environment:
        scores = {**scores, **environment["active_scores"]}
    cached = baselines.get(key) if mastery_slots is None else None
    if cached is None or cached[0] != scores:
        result = {tag: float(score) for tag, score in scores.items() if _number(score)}
        if result and not unlisted:
            mastery.adjust(name, result, data.get("scales", {}), mastery_slots)
            if result.get("short_d3") and scores.get("d3") and result["d3"] != scores["d3"]:
                def odds(value):
                    return value / (100 - value)
                adjusted = odds(result["short_d3"]) * odds(result["d3"]) / odds(scores["d3"])
                result["short_d3"] = round(100 * adjusted / (1 + adjusted), 2)
        cached = dict(scores), tuple(result.items())
        if mastery_slots is None:
            baselines[key] = cached
    return _ResolvedProfile(cached[1])


def _scores(unit) -> dict:
    overrides = getattr(unit, "abilities", None)
    if isinstance(overrides, _ResolvedProfile):
        return overrides
    scores = profile(getattr(unit, "name", None), getattr(unit, "unlisted", False))
    if isinstance(overrides, dict):
        scores.update((tag, score) for tag, score in overrides.items() if _number(score))
    return scores


def _score(scores: dict, tag: str) -> float:
    value = scores.get(tag, 0.0)
    if type(value) in (float, int) and 0.0 < value <= 100.0:
        return value / 100.0
    return 1.0 if _number(value) and value > 100.0 else 0.0


def _coverage(values) -> float:
    """Give the strongest provider full credit, then halve each duplicate's weight."""
    return sum(value * 0.5**rank for rank, value in enumerate(sorted(values, reverse=True)))


def _attack_stats(unit) -> tuple[str, ...]:
    # The verified adaptive field scales from both ATK and MATK; its damage
    # type is selected separately for each target.
    if adaptive_damage(unit):
        return SIDES
    atk = getattr(unit, "atk", None)
    return (atk,) if atk in SIDES else ()


def _can_lower_defense(side: str, targets: str | None, tweak: dict) -> bool:
    if targets == "multi":
        return True
    key = "pdef" if side == "phys" else "mdef"
    base = tweak.get("stats") or {}
    current = tweak.get("current_stats") or {}
    return current.get(key, base.get(key)) != 0


def _immune(tweak: dict, tag: str) -> bool:
    return tag in (tweak.get("immune_tags") or ())


@lru_cache(maxsize=1)
def _combat_units():
    path = ENGINE_DATA / "battle.json"
    return json.loads(path.read_text(encoding="utf-8"))["units"] if path.is_file() else {}


@lru_cache(maxsize=4096)
def _critical_context(name, unlisted, level, revision):
    from .battle import UNLISTED_MEASURED, UNLISTED_RATIOS
    unit = _combat_units().get(name)
    if not unit or not level:
        return 1.0
    key = "mcrit" if unit["atk"] == "magic" else "crit"
    loan = unit.get("loan") if unlisted else None
    stats = loan["st"] if loan else unit["st"]
    crit = stats.get(key, 0)
    own_level = 320 if unlisted else stats.get("lv")
    if not own_level:
        return 1.0
    growth = {} if unlisted else mastery.battle_growth(name)
    if unlisted and not loan:
        crit = UNLISTED_MEASURED.get(name, {}).get(key, round(crit * UNLISTED_RATIOS[key]))
    crit *= 1 + growth.get("crit", 0) / 100
    bonus = 1 + 2 * growth.get("crit_damage", 0) / 100
    expected = 1 + min(1, max(0, crit - 1200) * own_level / (2000 * level)) * bonus
    return expected / (1 + min(1, crit / 2000) * bonus)


def _break_headroom(side: str, targets: str | None, tweak: dict, *, parts=False, amount=None) -> float:
    """A saturation weight for known removable defense, not a damage ratio."""
    key, tag = ("pdef", "pbreak") if side == "phys" else ("mdef", "mbreak")
    if _immune(tweak, tag):
        return 0.0
    base = tweak.get("stats") or {}
    current = tweak.get("current_stats") or {}
    absolute = (tweak.get("defense_floor") or {}).get(key)
    fraction = tweak.get("def_floor", 0)

    def opportunity(initial, now, floor):
        if _immune(initial, tag) or _immune(now, tag):
            return 0.0
        defense = now.get(key, initial.get(key))
        if not _number(defense):
            return None
        defense = max(0.0, defense)
        if amount is not None:
            remaining = min(defense, max(floor, defense - amount))
            return 100 / (100 + remaining) - 100 / (100 + defense)
        return max(0.0, defense - floor) / (100 + defense)

    floor = max(0.0, absolute) if _number(absolute) else 0.0
    initial_defense = base.get(key)
    if _number(fraction) and _number(initial_defense):
        floor = max(floor, initial_defense * min(1.0, max(0.0, fraction)))
    opportunities = [opportunity(base, current, floor)]
    if targets == "multi":
        extra = list(base.get("mobs") or ())
        if parts:
            extra.extend(base.get("parts") or ())
        for mob in extra:
            if isinstance(mob, dict):
                mob_floor = (mob.get("defense_floor") or {}).get(key, 0)
                opportunities.append(opportunity(mob, {}, max(0.0, mob_floor) if _number(mob_floor) else 0.0))
    # An unknown-only encounter is neutral. Known zero or immunity never
    # implies another part is susceptible.
    return sum(value or 0.0 for value in opportunities) / len(opportunities) if any(
        value is not None for value in opportunities) else 1.0


def _receives(provider, ally, tag: str, tweak: dict) -> bool:
    if tag == "tpopen" and starts_physical_tp(provider):
        if provider is ally or getattr(ally, "atk", None) != "phys":
            return False
    name = getattr(provider, "name", None)
    configured = (tweak.get("support_recipients") or {}).get(name) or {}
    scope = configured.get(tag, KNOWN_RECIPIENTS.get((name, tag)))
    if isinstance(scope, (tuple, list, set, frozenset)):
        return getattr(ally, "name", None) in scope
    if scope == "self":
        return provider is ally
    if scope == "party":
        return True
    if scope in SIDES:
        return getattr(ally, "atk", None) == scope
    if scope in ATTRS:
        return getattr(ally, "attr", None) == scope
    return provider is not ally


def _buff_retention(tweak: dict) -> float:
    retention = tweak.get("buff_retention")
    if _number(retention):
        return max(0.0, min(1.0, retention))
    # Short-lived opportunities can still matter between scripted cleanses.
    # This halves their ranking credit, without estimating combat uptime.
    clears = tweak.get("cleanses_buffs", any(
        isinstance(move, str) and "增益" in move and "清掉" in move
        for move in (tweak.get("moves") or ())))
    return 0.5 if clears else 1.0


def _ally_coverage(provider, team, tag, tweak):
    """Share of other slots eligible for a restricted party support action."""
    if (getattr(provider, "name", None), tag) not in KNOWN_RECIPIENTS:
        return 1.0
    return sum(_receives(provider, ally, tag, tweak) for ally in team if ally is not provider) / max(1, len(team)-1)


def _boss_support(team, rows, output, attack_stats, weighted, targets, tweak) -> float:
    evidence = [value or (1.0 / 3.0 if adaptive_damage(unit) else 0.0)
                for unit, (_, value) in zip(team, output)]
    readiness = [max(value, *(_score(scores, tag) for tag in
                             ("heal", "shield", "pbreak", "mbreak", "pbuff", "mbuff")))
                 for (_, value), (_, scores) in zip(output, rows)]
    retention = _buff_retention(tweak)
    total = 0.0
    for tag in BOSS_SUPPORT_TAGS:
        if _immune(tweak, tag):
            continue
        sources = []
        for unit, (_, scores) in zip(team, rows):
            value = _score(scores, tag)
            if tag == "tpopen" and "tpopen" not in scores and starts_physical_tp(unit):
                value = 1.0
            if value:
                sources.append((unit, value))
        if not sources:
            continue
        side = "phys" if tag.startswith("p") else "magic"
        if tag.endswith("break"):
            priority = 0.8
            base_room = _break_headroom(side, targets, tweak)
            part_room = (_break_headroom(side, targets, tweak, parts=True)
                         if targets == "multi" and (tweak.get("stats") or {}).get("parts") else base_room)
            reach = _dataset().get("multi_target_actions", {})
            scale = _dataset().get("scales", {}).get(tag)
            if scale and all(getattr(unit, "name", None) in _combat_units() and value < 1 for unit, value in sources):
                # Raw break is defense-points × seconds per rotation action.
                def reduction(unit, value):
                    interval = _combat_units()[unit.name].get("cast") or 2
                    return scale * value / ((1 - value) * max(1, interval))
                amount = sum(reduction(u, v) for u, v in sources)
                if _number((tweak.get("stats") or {}).get("pdef" if side == "phys" else "mdef")):
                    base_room = _break_headroom(side, targets, tweak, amount=amount)
                    compatible = sum(reduction(u, v) for u, v in sources if tag in reach.get(u.name, ()))
                    part_room = max(base_room, _break_headroom(side, targets, tweak, parts=True, amount=compatible)) if targets == "multi" else base_room
                    sources = [(u, 1.0) for u, _ in sources]
            loads = [e if lane == side else 0.0 for (lane, _), e in zip(output, evidence)]
        elif tag.endswith("buff"):
            priority = 0.5 * retention
            loads = [e / len(stats) if side in stats else 0.0 for stats, e in zip(attack_stats, evidence)]
        else:
            priority = 0.25 * (retention if tag == "speed" else 1.0)
            loads = readiness
        if not priority:
            continue
        contribution = 0.0
        for ally, load in zip(team, loads):
            if load:
                if tag.endswith("break"):
                    base_credit = base_room * min(1.0, _coverage(value for _, value in sources))
                    extra = 0.0
                    if part_room > base_room and "damage" in reach.get(getattr(ally, "name", None), ()):
                        compatible = (value for unit, value in sources
                                      if tag in reach.get(getattr(unit, "name", None), ()))
                        extra = (part_room - base_room) * min(1.0, _coverage(compatible))
                    contribution += load * (base_credit + extra)
                else:
                    coverage = _coverage(value for unit, value in sources if _receives(unit, ally, tag, tweak))
                    contribution += load * min(1.0, coverage)
        # Sum the realized recipients. The cap is per recipient, so adding a
        # dealer expands useful coverage without diluting existing allies.
        total += weighted(tag, priority * contribution)
    return total


def has_support_beneficiaries(unit, team, side: str, tweak: dict | None = None) -> bool:
    """Whether an off-camp support actually has a relevant ally in this lineup."""
    allies = [ally for ally in team if ally is not unit]
    if not allies or side not in SIDES:
        return False
    scores = _scores(unit)
    context = tweak or {}
    if context.get("boss") is True or context.get("enemy_support"):
        if any(_score(scores, tag) and _ally_coverage(unit, team, tag, context) and not _immune(context, tag)
               for tag in ("heal", "shield", "patkdown", "matkdown")):
            return True
        targets = context.get("targets")
        damage = "d3" if targets == "multi" else "d1"
        for ally in allies:
            ally_scores = _scores(ally)
            output = _score(ally_scores, damage) or adaptive_damage(ally)
            useful = output or any(_score(ally_scores, tag) for tag in
                                   ("heal", "shield", "pbreak", "mbreak", "pbuff", "mbuff"))
            if output:
                for lane, prefix in (("phys", "p"), ("magic", "m")):
                    tag = prefix + "break"
                    reach = _dataset().get("multi_target_actions", {})
                    parts = (tag in reach.get(getattr(unit, "name", None), ())
                             and "damage" in reach.get(getattr(ally, "name", None), ()))
                    if (_score(scores, tag) and _break_headroom(lane, targets, context, parts=parts)
                            and damage_side(ally, context, side) == lane):
                        return True
                    tag = prefix + "buff"
                    if (_score(scores, tag) and not _immune(context, tag) and _buff_retention(context)
                            and lane in _attack_stats(ally) and _receives(unit, ally, tag, context)):
                        return True
            if useful:
                for tag in ("tpopen", "speed"):
                    potential = _score(scores, tag) or (tag == "tpopen" and tag not in scores and starts_physical_tp(unit))
                    if (potential and not _immune(context, tag) and (tag != "speed" or _buff_retention(context))
                            and _receives(unit, ally, tag, context)):
                        return True
        return False
    if any(_score(scores, tag) and _ally_coverage(unit, team, tag, context) for tag in ("heal", "shield", "speed", "patkdown", "matkdown")):
        return True
    if starts_physical_tp(unit):
        if any(getattr(ally, "atk", None) == "phys" for ally in allies) and (
                "tpopen" not in scores or _score(scores, "tpopen")):
            return True
    elif _score(scores, "tpopen") and _ally_coverage(unit, team, "tpopen", context):
        return True
    prefix = "p" if side == "phys" else "m"
    breaks = _score(scores, prefix + "break") and _can_lower_defense(side, context.get("targets"), context)
    buffs = _score(scores, prefix + "buff")
    if not (breaks or buffs):
        return False
    return any((_score(_scores(ally), "d1") or _score(_scores(ally), "d3") or adaptive_damage(ally))
               and ((breaks and side in damage_sides(ally, tweak))
                    or (buffs and side in _attack_stats(ally)))
               for ally in allies)


def team_value(team, targets: str | None, tweak: dict | None = None) -> float:
    """Score team output and support in strategy points, with tag scores / 100.

    Numeric entries in a unit's optional abilities dict override its profile
    scores. Explicit zero is an override. Null entries leave the profile value.
    Enemy weights multiply the baseline tag priorities. A weight of 1 is neutral.
    """
    tweak = tweak or {}
    multipliers = tweak.get("tag_weights")
    if not isinstance(multipliers, dict):
        multipliers = {}

    def weighted(tag, value):
        mult = multipliers.get(tag, 1.0)
        return value * (mult if _number(mult) and mult >= 0 else 1.0)

    boss = tweak.get("boss") is True or bool(tweak.get("enemy_support"))
    damage = "d3" if targets == "multi" else "d1"
    scores_by_unit = [_scores(unit) for unit in team]
    lanes = [damage_sides(unit, tweak) for unit in team]
    preferred = tweak.get("side")
    if preferred not in SIDES:
        fixed = {side: sum(_score(scores, damage) for choices, scores in zip(lanes, scores_by_unit)
                           if choices == (side,)) for side in SIDES}
        preferred = max(SIDES, key=fixed.get) if fixed["phys"] != fixed["magic"] else None
    base = tweak.get("stats") or {}
    equal_base = not tweak.get("current_stats") and _number(base.get("pdef")) and base["pdef"] == base.get("mdef")
    rows = []
    for i, (unit, scores) in enumerate(zip(team, scores_by_unit)):
        side = damage_side(unit, tweak, preferred)
        if equal_base and len(lanes[i]) > 1 and (not boss or _break_headroom("magic", targets, tweak)):
            allies = [other for j, other in enumerate(scores_by_unit) if j != i]
            if any(_score(other, "mbreak") for other in allies) and not any(_score(other, "pbreak") for other in allies):
                side = lanes[i][1]
        rows.append((side, scores))

    def values(tag):
        return (_score(scores, tag) for _, scores in rows)

    attrs = [getattr(unit, "attr", None) for unit in team]
    formation = formation_damage(attrs)
    relic = tweak.get("relic_mods") or {}
    panels = []
    if relic:
        for unit in team:
            data = _combat_units().get(unit.name, {})
            panel = (data.get("loan") or data) if unit.unlisted else data
            panels.append(panel.get("st", {}))
    first = min(range(len(team)), key=lambda i: team[i].pos) if panels and all(u.pos is not None for u in team) else None
    flat_atk = sum(panels[first].get(k,0)*relic.get("front_"+k+"_atk",0)
                   for k in ("pdef","mdef")) if first is not None else 0

    def damage_values(tag):
        values = []
        for (_, scores), attr in zip(rows, attrs):
            score = _score(scores, tag)
            if tag == "d3" and tweak.get("road_opening") and "short_d3" in scores:
                score = _score(scores, "short_d3")
            factor = 1+(formation.get(attr, 1.0)-1)*(1+relic.get("element_pct",0)/100)
            if panels:
                panel = panels[len(values)]
                magic = rows[len(values)][0] == "magic"
                attack = panel.get("matk" if magic else "atk",0)
                if attack:
                    factor *= 1+flat_atk/attack
                factor *= 1+relic.get("opening_field_pct",0)/100
                crit = panel.get("mcrit" if magic else "crit",0)
                before = min(1,max(0,crit-1200)/2000)
                after = min(1,max(0,crit*(1+relic.get("crit_pct",0)/100)+relic.get("crit_flat",0)-1200)/2000)
                cmult = 2*(1+panel.get("mcdmg" if magic else "cdmg",0)/100)
                enhanced = (cmult+2*relic.get("cdmg_pct",0)/100)*(1+relic.get("crit_taken_pct",0)/100)
                factor *= (1+after*(enhanced-1))/(1+before*(cmult-1))
                if panel and relic.get("enemy_def_pct") and _number(base.get("mdef" if magic else "pdef")):
                    defense = max(0,base["mdef" if magic else "pdef"])
                    floor = (tweak.get("defense_floor") or {}).get("mdef" if magic else "pdef") or 0
                    reduced = max(floor,defense*(1+relic["enemy_def_pct"]/100))
                    factor *= (100+defense)/(100+min(defense,reduced))
            level = base.get("lv")
            if boss and _number(level) and level > 0:
                unit = team[len(values)]
                factor *= _critical_context(getattr(unit, "name", None), getattr(unit, "unlisted", False), level, mastery.settings_revision)
            # score = raw / (raw + scale). Apply formation to raw first.
            values.append(factor * score / (1 + (factor - 1) * score))
        return values

    output = list(zip((atk for atk, _ in rows), damage_values(damage)))
    total = weighted(damage, sum(value for _, value in output))
    if boss and relic.get("guard_tier",0)>=9:
        hp = sum(p.get("hp",0) for p in panels)*(1+relic.get("hp_pct",0)/100)
        from .labyrinth_env import attenuate_damage
        dps = 2 * attenuate_damage(hp * 200) / 15
        total += weighted(damage,dps/(dps+_dataset()["scales"][damage]))
    if targets == "multi" and tweak.get("road_opening") and not boss:
        total += weighted("opening_aoe", 0.25 * _coverage(damage_values("opening_aoe")))
        total += weighted("opening_aoe_total", 0.20 * sum(damage_values("opening_aoe_total")))

    attack_stats = [_attack_stats(unit) for unit in team]
    if boss:
        total += _boss_support(team, rows, output, attack_stats, weighted, targets, tweak)
    else:
        defense_load = dict.fromkeys(SIDES, 0.0)
        attack_load = dict.fromkeys(SIDES, 0.0)
        for unit, (lane, damage_value), stats in zip(team, output, attack_stats):
            # Missing adaptive damage only establishes a beneficiary.
            evidence = damage_value or (1.0 / 3.0 if adaptive_damage(unit) else 0.0)
            if lane in SIDES:
                defense_load[lane] += evidence
            for stat in stats:
                attack_load[stat] += evidence / len(stats)
        for side, prefix in (("phys", "p"), ("magic", "m")):
            defense_break, attack_buff = prefix + "break", prefix + "buff"
            break_load, buff_load = defense_load[side], attack_load[side]
            if break_load and _can_lower_defense(side, targets, tweak):
                total += weighted(defense_break, 0.8 * break_load / (1.0 + break_load) * _coverage(values(defense_break)))
            if buff_load:
                total += weighted(attack_buff, 0.5 * buff_load / (1.0 + buff_load) * _coverage(values(attack_buff)))

    hit_kind = (tweak.get("hits") or {}).get("type")
    if not boss:
        charges = []
        physical = sum(getattr(unit, "atk", None) == "phys" for unit in team)
        for unit, (_, scores) in zip(team, rows):
            measured = _score(scores, "tpopen")
            if starts_physical_tp(unit):
                beneficiaries = (physical - (getattr(unit, "atk", None) == "phys")) / max(1, len(rows) - 1)
                measured = (measured if _number(scores.get("tpopen")) else 1.0) * beneficiaries
            elif measured:
                measured *= _ally_coverage(unit, team, "tpopen", tweak)
            charges.append(measured)
        total += weighted("tpopen", 0.25 * _coverage(charges))
        if targets == "multi" and tweak.get("road_opening"):
            # Summer Saren's first action gives the whole party TP. Credit only
            # other allies with a confirmed damaging area UB on this panel.
            area_ubs = _dataset().get("area_damage_ub", {})
            for provider, (_, scores) in zip(team, rows):
                if getattr(provider, "name", None) != "咲恋（夏日）":
                    continue
                recipients = [_score(other, damage) for ally, (_, other) in zip(team, rows)
                              if ally is not provider and
                              ("loan" if getattr(ally, "unlisted", False) else "owned")
                              in area_ubs.get(getattr(ally, "name", None), {})]
                total += weighted("tpopen", 0.5 * _score(scores, "tpopen") * _coverage(recipients))
    # A separate readiness proxy for the caster, not ally TP or an early UB.
    # A charge matters only as far as that unit has measured useful actions.
    readiness = sum(_score(scores, mastery.PERSONAL_TP)
                    * max(_score(scores, tag) for tag in
                          (damage, "heal", "shield", "pbuff", "mbuff", "pbreak", "mbreak", "speed"))
                    for _, scores in rows)
    if readiness:
        total += weighted(mastery.PERSONAL_TP, (0.10 if targets == "multi" else 0.05) * readiness)
    # Evaluate the exposed member and the weakest other slot independently.
    # Healing cannot retroactively absorb the opening hit. Its value grows
    # with the recipient's ability to survive until the next action.
    tank_tags = {"phys": ("ptank",), "magic": ("mtank",)}.get(hit_kind, ("ptank", "mtank"))
    sustain = []
    party_revive = any(getattr(u, "name", None) == "厄里斯" for u in team)
    healers = [(u, weighted("heal", _score(s, "heal"))) for u, s in zip(team, scores_by_unit)
               if _score(s, "heal") and not (boss and _immune(tweak, "heal"))]
    shield = weighted("shield", _coverage(values("shield"))) if not (boss and _immune(tweak, "shield")) else 0.0
    if boss and relic:
        barrier = (relic.get("barrier_"+hit_kind,0) if hit_kind in SIDES else
                   (relic.get("barrier_phys",0)+relic.get("barrier_magic",0))/2)
        # Periodic barriers protect a sustained fight; they cannot cover the opening hit.
        shield += .5*barrier/(barrier+_dataset()["scales"]["shield"])
    for unit, scores in zip(team, scores_by_unit):
        known = [weighted(tag, _score(scores, tag)) for tag in tank_tags if _number(scores.get(tag))]
        if not known:
            continue
        toughness = min(1.0, sum(known) / len(known))
        own_heal = weighted("selfheal", _score(scores, "selfheal"))
        healing = _coverage(value for healer, value in healers if _receives(healer, unit, "heal", tweak))
        name = getattr(unit, "name", None)
        # Return Rose is action five. Princess Pecorine needs a low-HP UB.
        # These are selection priors; battle resolves the actual grant time.
        revive = max((0.45 if boss else 0.18) if party_revive else 0.0,
                     0.65 if name == "厄里斯（夏日）" else 0.18 if name == "佩可莉姆（公主）" else 0.0)
        if relic.get("regen"):
            healing = max(healing,relic["regen"]/(relic["regen"]+_dataset()["scales"]["heal"]))
        recovery = min(1.0, 0.55 * healing + 0.40 * own_heal + 0.30 * shield)
        sustain.append(toughness + (0.25 + 0.75 * toughness) * recovery + revive)
    if sustain:
        total += (0.65 if boss else 0.40) * (min(sustain) + sum(sustain) / len(sustain)) / 2
    support = {
        "heal": 0.0 if sustain else 0.35, "shield": 0.0 if sustain else 0.30, "speed": 0.0 if boss else 0.25,
        "patkdown": 0.35 if hit_kind == "phys" else 0.0 if hit_kind == "magic" else 0.175,
        "matkdown": 0.35 if hit_kind == "magic" else 0.0 if hit_kind == "phys" else 0.175,
    }
    def support_values(tag):
        if tag == "heal":
            return (_score(scores, tag) * _ally_coverage(unit, team, tag, tweak)
                    for unit, (_, scores) in zip(team, rows))
        return values(tag)

    total += sum(weighted(tag, priority * _coverage(support_values(tag))) for tag, priority in support.items()
                 if priority and (not boss or not _immune(tweak, tag)))
    return total
