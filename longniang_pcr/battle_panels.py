"""Build player combat panels from roster, equipment and enhancement inputs."""

from collections import defaultdict
from decimal import Decimal
from math import ceil, floor

from . import knight
from .unique_equipment import observed_level


UNLISTED_RATIOS = {"hp": 0.625, "atk": 0.616, "matk": 0.616, "pdef": 0.745, "mdef": 0.739, "crit": 0.648, "mcrit": 0.648}
UNLISTED_MEASURED = {
    "大和": {"hp": 92370, "atk": 26951, "matk": 20, "pdef": 2086, "mdef": 1859, "crit": 626, "mcrit": 0,
           "dodge": 21, "whp": 890, "wtp": 233},
    "克莉丝提娜（狂野）": {"hp": 37919, "atk": 45789, "matk": 0, "pdef": 703, "mdef": 597, "crit": 1960, "mcrit": 0,
                    "dodge": 20, "whp": 2045, "wtp": 255, "ls": 9, "hprec": 20, "tpup": 40, "tpred": 15, "acc": 62},
}

EX_PERCENT_STATS = frozenset(("hp", "atk", "matk", "pdef", "mdef", "crit", "mcrit"))
EX_AFFIX_STATS = {
    "生命值": "hp", "HP": "hp", "物理攻击力": "atk", "魔法攻击力": "matk",
    "物理防御力": "pdef", "魔法防御力": "mdef", "物理暴击": "crit", "魔法暴击": "mcrit",
    "物理防御贯穿": "p_pen", "魔法防御贯穿": "m_pen",
}


def _apply_ex_equipment(stats, equipment):
    gains = {}
    for item in equipment:
        if item is None:
            continue
        item_stats = dict(item["stats"])
        for affix in item.get("affixes", ()):
            if not affix:
                continue
            stat = EX_AFFIX_STATS.get(affix.get("stat"))
            value = affix.get("value", "")
            if stat is None or value.endswith("%") != (stat in EX_PERCENT_STATS):
                continue
            amount = value.removesuffix("%")
            if not amount.replace(".", "", 1).isdigit():
                continue
            units = round(float(amount) * 100) if stat in EX_PERCENT_STATS else float(amount)
            item_stats[stat] = item_stats.get(stat, 0) + units
        for stat, value in item_stats.items():
            gain = stats.get(stat, 0) * value / 10000 if stat in EX_PERCENT_STATS else value
            gains[stat] = gains.get(stat, 0) + ceil(gain)
    for stat, gain in gains.items():
        stats[stat] = stats.get(stat, 0) + gain


def _apply_observed_level(stats, profile, observed):
    if not profile or not isinstance(observed, dict):
        return
    actual = observed.get("level")
    base = stats.get("lv")
    if (type(actual) is not int or actual == base or base != profile["level"]
            or stats.get("rank") != profile["rank"] or stats.get("star") != profile["star"]
            or observed.get("rank") != profile["rank"]
            or observed.get("star", profile["star"]) != profile["star"]
            or actual < profile["reforge_min"]
            or (profile["reforge_max"] is not None and actual > profile["reforge_max"])):
        return
    for stat, (start, rate) in profile["growth"].items():
        delta = floor(start + rate * (actual - base) + .500000001) - floor(start + .500000001)
        if delta:
            stats[stat] = max(0, stats.get(stat, 0) + delta)
    stats["lv"] = actual


def _unique_stats(items, levels):
    total = defaultdict(Decimal)
    for slot, level in levels.items():
        if level < 0:
            continue
        item = items[slot]
        for stat, amount in item["base"].items():
            total[stat] += Decimal(amount)
        for first, last, rates in item["rates"]:
            stop = level if last < 0 else min(level, last)
            steps = max(0, stop - first + 1)
            if steps:
                for stat, rate in rates.items():
                    total[stat] += Decimal(rate) * steps
    return {stat: ceil(amount) for stat, amount in total.items()}


def _apply_observed_unique(stats, skills, profile, observed):
    items = profile.get("unique", {}) if profile else {}
    if not items or not isinstance(observed, dict) or not isinstance(known := observed.get("unique"), dict):
        return skills
    reference = {slot: item["reference_level"] for slot, item in items.items()}
    levels = dict(reference)
    for slot, cap in reference.items():
        entry = known.get(slot)
        if not isinstance(entry, dict):
            continue
        level = observed_level(slot, entry)
        if level is not None and level <= cap:
            levels[slot] = level
    if levels.get("1") == -1 and "2" in levels:
        levels["2"] = -1
    if levels == reference:
        return skills
    before = _unique_stats(items, reference)
    after = _unique_stats(items, levels)
    for stat in before.keys() | after.keys():
        stats[stat] = max(0, stats.get(stat, 0) + after.get(stat, 0) - before.get(stat, 0))
    for slot, level in levels.items():
        if level < 0:
            skills = skills | items[slot]["skills_when_locked"]
    return skills


def prepare_player_base(unit, *, loan_name, training_profile, observed_training, observed_ex):
    stats = dict(unit["st"])
    skills = unit["sk"]
    if loan_name is not None:
        loan = unit.get("loan")
        if loan:
            return dict(loan["st"]), {key: value for key, value in (skills | loan["sk"]).items()
                                      if value is not None}, (), ()
        stats.update({key: round(stats[key] * ratio) for key, ratio in UNLISTED_RATIOS.items()
                      if key in stats})
        stats.update(UNLISTED_MEASURED.get(loan_name, {}))
        stats.update(lv=320, rank=34, star=3)
        return stats, skills, (), ()

    _apply_observed_level(stats, training_profile, observed_training)
    skills = _apply_observed_unique(stats, skills, training_profile, observed_training)
    equipment = unit.get("gold_ex", ())
    if len(observed_ex) == 3:
        presets = list(equipment) + [None] * (3 - len(equipment))
        equipment = [None if slot == {} else slot if slot and "stats" in slot else preset
                     for slot, preset in zip(observed_ex, presets)]
    _apply_ex_equipment(stats, equipment)
    return stats, skills, equipment, observed_ex


def apply_growth(stats, attack_type, upgrades, alpha_stats, mastery_stats):
    magic = attack_type == "magic"
    attack, crit = ("matk", "mcrit") if magic else ("atk", "crit")
    crit_damage = "mcdmg" if magic else "cdmg"
    role_stats = {"hp": "hp", "pdef": "pdef", "mdef": "mdef", attack: "attack", crit: "crit"}
    for stat in knight.PERCENT_STATS:
        if stat in stats:
            percent = upgrades.get(stat, 0) + alpha_stats.get(stat, 0)
            stats[stat] *= 1 + mastery_stats.get(role_stats.get(stat), 0) / 100 + percent / 10000
    if upgrades:
        stats[attack] = stats.get(attack, 0) + upgrades.get("flat_attack", 0)
    if upgrades or alpha_stats:
        for stat in ("cdmg", "mcdmg", "tpup", "dealt_p", "dealt_m"):
            stats[stat] = stats.get(stat, 0) + upgrades.get(stat, 0) + alpha_stats.get(stat, 0)
    stats[crit_damage] = stats.get(crit_damage, 0) + mastery_stats.get("crit_damage", 0)


def prepare_summon_base(unit, skill_level, owner_rank, owner_star):
    if "rarities" not in unit:
        return dict(unit["st"]), unit["lv"]
    rarities = sorted(map(int, unit["rarities"]))
    rarity = max((value for value in rarities if value <= owner_star), default=rarities[0])
    base, growth = unit["rarities"][str(rarity)]
    growth_level = skill_level + owner_rank
    stats = {key: round(base.get(key, 0) + growth.get(key, 0) * growth_level)
             for key in base.keys() | growth.keys()}
    return stats, skill_level
