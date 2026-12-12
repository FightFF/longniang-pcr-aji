"""CN alpha combat schema 1. Values are absolute, never a second MZQ modifier."""
from . import alpha

# feature -> (parameter, destination, storage key, raw units per output unit)
FIELDS = {
    "normal_attack": (107, "mastery", "normal_attack", 100),
    "recovery": (110, "mastery", "heal", 100),
    "phys_crit": (6, "stats", "crit", 1),
    "ailment_hit": (105, "mastery", "status_hit", 100),
    "magic_crit": (7, "stats", "mcrit", 1),
    "phys_crit_damage": (100, "stats", "cdmg", 1),
    "buff": (108, "mastery", "buff", 100),
    "magic_crit_damage": (101, "stats", "mcdmg", 1),
    "phys_damage": (102, "stats", "dealt_p", 1),
    "debuff": (109, "mastery", "debuff", 100),
    "magic_damage": (103, "stats", "dealt_m", 1),
    "element_bonus": (104, "stats", "formation", 1),
}
PANEL = ("hp", "atk", "matk", "pdef", "mdef")


def features(ids):
    active = set(alpha.normalize(ids))
    values = dict.fromkeys(FIELDS, 0)
    for row in alpha.catalog()["nodes"]:
        if row["node_id"] not in active or row["consumer"] != "battle":
            continue
        key = row["feature"]
        param, _, _, scale = FIELDS[key]
        first, second = row["effect_value_1"], row["effect_value_2"]
        if row["effect_type"] == 2 and param == 104:
            amount = first
        elif row["effect_type"] == 1 and param == first and param != 104:
            amount = second
        else:
            raise ValueError(f"阿尔法参数不匹配 {key}")
        values[key] += amount
    return {key: value / FIELDS[key][3] for key, value in values.items()}


def encode(snapshot):
    complete = snapshot["status"] == "complete" and not snapshot["unknown_ids"]
    return dict(schema=1, status=snapshot["status"],
                values=features(snapshot["active_ids"]) if complete else None)


def modifiers(ids):
    values = features(ids)
    stats, mastery = {}, {}
    for key, amount in values.items():
        _, group, name, _ = FIELDS[key]
        if amount:
            (stats if group == "stats" else mastery)[name] = amount
    for row in alpha.catalog()["nodes"]:
        if row["node_id"] in ids and row["v53_delta"]:
            index, amount = row["v53_delta"]
            key = PANEL[index]
            stats[key] = stats.get(key, 0) + amount
    return stats, mastery


def resolve_ids(mods, profile):
    snap = mods.get("alpha_snapshot")
    if snap is None and "alpha" in profile:
        snap = alpha.freeze(profile)
    if snap is not None:
        return snap["active_ids"] if snap["status"] == "complete" and not snap["unknown_ids"] else None
    ids = profile.get("alpha_activated_node_ids", mods.get("alpha_activated_node_ids"))
    if ids is not None:
        return ids
    if profile.get("alpha_tree_full", mods.get("alpha_tree_full")) is True:
        return sorted(alpha.node_ids())
    return None


def speed_hit(skill_level, target_level, hit_pct, resist_pct=0, *, boss=False):
    """Ordinary player ChangeSpeedAction, before separate target immunity."""
    if boss:
        return 1.0
    base = max(0, 1 - max(0, target_level - skill_level) / 100)
    return min(1.0, base * (100 + max(0, hit_pct)) / (100 + max(0, resist_pct)))
