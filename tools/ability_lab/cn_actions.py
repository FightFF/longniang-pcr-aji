"""Rebuild playable-unit actions and standard gold EX sets from a CN master DB."""
import argparse
import hashlib
import json
import sqlite3
from pathlib import Path


def one(db, sql, *args):
    row = db.execute(sql, args).fetchone()
    if row is None:
        raise ValueError((sql, args))
    return row


def skill(db, sid):
    s = one(db, "select * from skill_data where skill_id=?", sid)
    acts = []
    for i in range(1, 11):
        aid = s[f"action_{i}"]
        if not aid:
            continue
        a = db.execute("select * from labyrinth_skill_action_replace where action_id=? and class_id=1", (aid,)).fetchone()
        if a is None:
            a = one(db, "select * from skill_action where action_id=?", aid)
        act = dict(id=aid, t=a["action_type"], d=[a[f"action_detail_{j}"] for j in range(1, 4)],
                   v=[a[f"action_value_{j}"] for j in range(1, 8)], ta=a["target_assignment"],
                   ar=a["target_area"], rg=a["target_range"], tt=a["target_type"],
                   tn=a["target_number"], tc=a["target_count"])
        if s[f"depend_action_{i}"]:
            act["dep"] = s[f"depend_action_{i}"]
        acts.append(act)
    return dict(id=sid, cast=s["skill_cast_time"], acts=acts)


def skills(db, slots, st, ue):
    result = {}
    for key, slot in [("ub", "union_burst")] + [
            (str(base+i), prefix+str(i)) for base, prefix, count in
            [(1000, "main_skill_", 10), (2000, "sp_skill_", 5)] for i in range(1, count+1)]:
        sid = slots[slot]
        if not sid:
            continue
        evolution = {"ub": "union_burst_evolution", "1001": "main_skill_evolution_1",
                     "1002": "main_skill_evolution_2", "2001": "sp_skill_evolution_1",
                     "2002": "sp_skill_evolution_2"}.get(key)
        enabled = st["star"] >= 6 if key == "ub" else int(key[-1]) in (1, 2) and ue[int(key[-1])-1] > 0
        if evolution and enabled:
            sid = slots[evolution] or sid
        rf = db.execute("select rf_skill_id from unit_skill_data_rf where skill_id=? and min_lv<=? "
                        "and (max_lv<0 or max_lv>=?) order by min_lv desc,id limit 1",
                        (sid, st["lv"], st["lv"])).fetchone()
        if rf and rf[0] and not (key == "ub" and not enabled and rf[0] == slots["union_burst_evolution"]):
            sid = rf[0]
        result[key] = skill(db, sid)
    return result


def gold_sets(db):
    sets = {}
    aliases = dict(atk="atk", magic_str="matk", hp="hp", def_="pdef", magic_def="mdef",
                   physical_critical="crit", magic_critical="mcrit", wave_hp_recovery="whp",
                   hp_recovery_rate="hprec")
    for row in db.execute("select * from ex_equipment_data where rarity=3 and restriction_id=0 and "
                          "clan_battle_equip_flag=0 order by ex_equipment_id"):
        cat = row["category"]
        # Prefer always-on opening gear to conditional gear when no inventory is known.
        if cat in sets or (cat == 202 and row["ex_equipment_id"] != 4202303):
            continue
        stats = {key: row["max_"+field.rstrip("_")] for field, key in aliases.items()
                 if row["max_"+field.rstrip("_")]}
        a = skill(db, row["passive_skill_id_1"])["acts"][1]
        if a["t"] == 10:
            key = {10:"atk",30:"matk",110:"cdmg"}[a["d"][0]]
            buff = [key, a["v"][1], key != "cdmg", a["v"][3]]
        elif a["t"] == 72 and a["d"][0] == 3:
            buff = ["taken", -a["v"][0], False, a["v"][2]]
        else:
            raise ValueError(row["name"])
        sets[cat] = dict(id=row["ex_equipment_id"], name=row["name"], enhance_level=5, stats=stats, buff=buff)
    return sets


def build(db, data):
    ex = gold_sets(db)
    for name, unit in data["units"].items():
        uid = unit["id"]
        slots = one(db, "select * from unit_skill_data where unit_id=?", uid)
        equipped = dict(db.execute("select equip_slot,equip_id from unit_unique_equipment where unit_id=?", (uid,)))
        unit["sk"] = skills(db, slots, unit["st"], [n in equipped for n in (1, 2)])
        if loan := unit.get("loan"):
            sk = skills(db, slots, loan["st"], loan["ue"])
            loan["sk"] = {k: sk.get(k) for k in sorted(unit["sk"].keys() | sk.keys())
                          if k == "ub" or sk.get(k) != unit["sk"].get(k)}
        unit["cast"] = one(db, "select normal_atk_cast_time from unit_data where unit_id=?", uid)[0]
        unit["pat"] = [dict(start=p["loop_start"], end=p["loop_end"],
                            seq=[p[f"atk_pattern_{i}"] for i in range(1, 21) if p[f"atk_pattern_{i}"]])
                       for p in db.execute("select * from unit_attack_pattern where unit_id=? order by pattern_id",(uid,))]
        cats = one(db, "select slot_category_1,slot_category_2,slot_category_3 from unit_ex_equipment_slot where unit_id=?", uid)
        unit["gold_ex"] = [ex[c] for c in cats]
    data["player_action_source"] = "CN master: unit_skill_data, level reforges, labyrinth class 1 actions, unit_attack_pattern"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("battle", type=Path)
    args = parser.parse_args()
    data = json.loads(args.battle.read_text(encoding="utf8"))
    with args.database.open("rb") as f:
        data["player_database_sha256"] = hashlib.file_digest(f, "sha256").hexdigest()
    with sqlite3.connect(args.database.resolve().as_uri()+"?mode=ro", uri=True) as db:
        db.row_factory = sqlite3.Row
        build(db, data)
    args.battle.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf8")
