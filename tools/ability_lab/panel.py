from dataclasses import dataclass
import json
from math import floor
from types import SimpleNamespace

from longniang_pcr import alpha_combat, knight, labyrinth_env, mastery
from longniang_pcr.battle_panels import apply_growth, prepare_player_base

STATS = dict(atk="atk", matk="magic_str", hp="hp", pdef="def", mdef="magic_def",
             p_pen="physical_penetrate", m_pen="magic_penetrate",
             crit="physical_critical", mcrit="magic_critical", tpred="energy_reduce_rate",
             tpup="energy_recovery_rate", whp="wave_hp_recovery", wtp="wave_energy_recovery",
             acc="accuracy", ls="life_steal", hprec="hp_recovery_rate", dodge="dodge")
def row_at(db, table, where, unit_id, value):
    return db.execute(f"select * from {table} where unit_id=? and {where}=?", (unit_id, value)).fetchone()


def training_deltas(db, unit, progress):
    stats = dict(unit["st"])
    uid = unit["id"]
    old_level, rank, old_star = (stats[key] for key in ("lv", "rank", "star"))
    if progress.get("rank") != rank:
        return unit
    new_level = progress.get("level", old_level)
    new_star = progress.get("star", old_star)
    previous = row_at(db, "unit_rarity", "rarity", uid, old_star)
    current = row_at(db, "unit_rarity", "rarity", uid, new_star)
    if not current or not previous:
        return unit
    for key, field in STATS.items():
        growth = field + "_growth"
        old_value = previous[field] + previous[growth] * (old_level + rank)
        new_value = current[field] + current[growth] * (new_level + rank)
        delta = floor(new_value + .5) - floor(old_value + .5)
        if delta:
            stats[key] = max(0, stats.get(key, 0) + delta)
    stats.update(lv=new_level, star=new_star)
    return {**unit, "st": stats}


def load_panels(data_dir):
    """Read published player projections for the account label calculation."""
    def read(name):
        path = data_dir / name
        return json.loads(path.read_text(encoding="utf8")) if path.is_file() else {}

    projection = read("battle.json")
    digest = projection["player_database_sha256"]
    timing = read("battle_timing.json")
    training = read("battle_training.json")
    return SimpleNamespace(
        units=projection["units"], stages=projection["stages"], level=projection.get("level", 0),
        attrs=read("characters.json")["attrs"],
        timing=timing["units"] if timing.get("cn_master_sha256") == digest else projection.get("action_timing", {}),
        training=training.get("units", {}) if training.get("cn_master_sha256") == digest else {},
        ex_passives=read("ex_test_passives.json"),
    )


@dataclass
class PlayerPanel:
    st: dict
    sk: dict
    atk_type: str
    lv: int
    opening_buffs: list

    def stat(self, key, when):
        flat = percent = 0.0
        for stat, amount, is_percent, expires in self.opening_buffs:
            if stat == key and expires > when:
                if is_percent:
                    percent += amount
                else:
                    flat += amount
        return max(0.0, self.st.get(key, 0) * (1 + percent / 100) + flat)

    def level_of(self, _code):
        return self.lv


def account_panel(data, name, loan, mods, stage):
    unit = data.units[name]
    training = data.training.get(str(unit["id"]))
    stats, skills, equipment, observed = prepare_player_base(
        unit, loan_name=name if loan else None, training_profile=training,
        observed_training=mods.get("observed_training", {}).get(name) if training else None,
        observed_ex=mods.get("observed_ex", {}).get(name, ()),
    )
    attr = data.attrs.get(name)
    profile = mods.get("knight") or {}
    role = {} if loan else mastery.battle_growth(name, mods.get("mastery_slots"))
    ids = alpha_combat.resolve_ids(mods, profile) if labyrinth_env.for_stage(stage) else None
    stats_bonus, mastery_bonus = alpha_combat.modifiers(ids) if ids is not None else ({}, {})
    role = {key: role.get(key, 0) + mastery_bonus.get(key, 0)
            for key in role.keys() | mastery_bonus.keys()}
    apply_growth(stats, unit["atk"], knight.bonuses(profile).get(attr, {}), stats_bonus, role)
    for stat in ("atk", "matk", "pdef", "mdef"):
        stats.setdefault(stat, 0.0)

    buffs = []
    for i, item in enumerate(equipment):
        if item is None:
            continue
        rules = data.ex_passives.get(str(item.get("id"))) if len(observed) == 3 and item is observed[i] else None
        if rules is None:
            buffs.extend([item["buff"]] if "buff" in item else item.get("buffs", ()))
            continue
        for rule in rules:
            element = rule.get("element")
            start = 90 - rule.get("remaining", 90)
            if element and element != attr or start > 0:
                continue
            buffs.extend([stat, amount, percent, start + duration] for target, stat, amount, percent, duration
                         in rule["effects"] if target != "enemies" and stat != "heal_tick")
    return PlayerPanel(stats, skills, unit["atk"], int(stats.get("lv", data.level)), buffs)
