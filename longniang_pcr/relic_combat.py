"""Translate confirmed inventory and unlocked set tiers into battle inputs."""
from collections import Counter
from functools import lru_cache

from .battle_clock import TP_CAP


HIT_TP_CAPACITY = 6  # CN action 299911701 and the two higher relic tiers, value 4.
HIT_TP_AMOUNT = 100


def charge_on_hit(source, target, action, time):
    if (action is None or source is None or source.side != 1 or target.side != 0
            or target.relic_tp_charges <= 0 or not target.alive):
        return
    # Each damage action can spend one charge per victim, even when it has several hits.
    key = (id(source), source.action_id, action)
    if key in target.relic_tp_hits:
        return
    target.relic_tp_hits.add(key)
    target.relic_tp_charges -= 1
    gain = HIT_TP_AMOUNT * (1 + target.stat("tpup", time) / 100)
    target.tp = min(TP_CAP, target.tp + gain)


def modifiers(observer, hud):
    book = getattr(observer, "book", None)
    if not book:
        return {}
    counts = Counter()
    for entry in book.entries:
        if entry.get("id"):
            counts[entry["id"]] += entry["quantity"]
    return _effects(tuple(sorted(counts.items())), tuple(sorted(book.points.items())),
                    hud.get("chars") or 0, hud.get("coins") or 0)


@lru_cache(maxsize=128)
def _effects(items, points, members, coins):
    points = dict(points)
    weaken, guard = points.get("削弱", 0), points.get("守备", 0)
    families = {
        1001: ("tpup", 5), 1002: ("hit_tp_charges", 1), 1003: ("start_tp", 100),
        1004: ("tpred", 2), 1005: ("haste", .10),
        2001: ("ailment_hit", 20),
        2002: ("enemy_curse_dot", weaken*500), 2003: ("enemy_poison_dot", weaken*500),
        2004: ("enemy_atk_pct", -10), 2005: ("enemy_def_pct", -10),
        3001: ("crit_taken_pct", 10), 3002: ("cdmg_pct", 10), 3003: ("normal_pct", 30),
        3004: ("crit_pct", 10), 3005: ("ls", 10),
        4001: ("buff_pct", 30), 4002: ("front_pdef_atk", 5), 4003: ("front_mdef_atk", 5),
        4004: ("atk_pct", 20), 4005: ("def_pct", 10), 5001: ("heal_pct", 10),
        5002: ("hp_pct", 10), 5003: ("barrier_phys", guard*500),
        5004: ("barrier_magic", guard*500), 5005: ("regen", guard*500),
    }
    special = {
        30001: {"element_pct":100},31006: {"tpup":100},32006: {"incoming_pct":-25,"out_pct":25},
        33006: {"normal_pct":500,"ls":50},34006: {"opening_field_pct":50},35006: {"hp_pct":100},
        40001: {"hp_pct":15,"out_pct":15},40002: {"element_pct":50},40003: {"shop_discount_pct":10},
        40004: {"cdmg_pct":50,"crit_pct":-25},40006: {"atk_pct":15,"buff_pct":15},
        40007: {"enemy_tpup":-15},40008: {"taunt_highest_hp":180},40010: {"debuff_pct":20},50001: {"atk_pct":min(100,members*4)},
        50002: {"revive_non_boss":1},50003: {"normal_pct":min(100,coins*.01)},50004: {"incoming_pct":25,"out_pct":25},
        50006: {"cleanse_atk":1},50007: {"tp_pulse":100},50008: {"cc_guard":1},
        50009: {"cdmg_pct":min(100,coins*.01)},50010: {"dot_pct":members*10},
    }
    out = Counter()
    for key, qty in items:
        rank, family = divmod(int(key), 10000)
        if int(key) in special:
            for stat, value in special[int(key)].items():
                out[stat] += qty*value
        elif rank in (1,2,3) and family in families:
            stat,value = families[family]
            out[stat] += qty*rank*value
    speed, crit = points.get("加速",0), points.get("暴击",0)
    if speed >= 4:
        out.update(tpup=30,haste=1)
    if crit >= 4:
        out["cdmg_pct"] += 100
    if crit >= 9:
        out["crit_flat"] += 2000
    if guard >= 4:
        out["dmg_cut"] += 33
    if weaken >= 9:
        # Thresholds 9 and 15 reference the same CN skill 2999102.
        out["dot_pct"] += 1000
    for key, value in (("speed_tier",speed),("guard_tier",guard),("crit_tier",crit),
                       ("power_tier",points.get("强化",0)),("weak_tier",weaken)):
        if value >= 4:
            out[key] = value
    for stat in ("enemy_atk_pct", "enemy_def_pct"):
        if stat in out:
            out[stat] = max(-100,out[stat])
    return dict(out)


def adjust_scores(scores, m):
    """Approximate rate changes on raw ability strength before recompressing to 0–100."""
    if not m:
        return scores

    def factor(stat):
        return max(.01, 1 + m.get(stat, 0) / 100)

    base_crit = .25
    crit_rate = min(.95, max(.05, base_crit + m.get("crit_pct", 0) / 100 + m.get("crit_flat", 0) / 4000))
    crit_mult = max(1., 2. + (m.get("cdmg_pct", 0) + m.get("crit_taken_pct", 0)) / 100)
    crit_factor = (1 - crit_rate + crit_rate * crit_mult) / (1 - base_crit + base_crit * 2)
    def_break_factor = 1 / max(.35, 1 + .65 * m.get("enemy_def_pct", 0) / 100)
    elem_factor = max(.01, 1 + .85 * m.get("element_pct", 0) / 100)
    opening_factor = max(.01, 1 + .50 * m.get("opening_field_pct", 0) / 100)
    normal_factor = max(.01, 1 + .15 * m.get("normal_pct", 0) / 100)
    front_atk_factor = max(.01, 1 + .012 * (m.get("front_pdef_atk", 0) + m.get("front_mdef_atk", 0)))

    raw_tp = ((1 + m.get("tpup", 0) / 100) / max(.5, 1 - m.get("tpred", 0) / 100)
              + .04 * m.get("hit_tp_charges", 0) + .0012 * m.get("tp_pulse", 0))
    tp_factor = max(.5, 1 + .45 * (raw_tp - 1))

    tier_bonuses = (
        ("weak_tier", ((15, .80), (9, .15), (4, .08))),
        ("power_tier", ((15, .30), (9, .20), (4, .10))),
        ("speed_tier", ((15, .45), (9, .15))),
        ("crit_tier", ((15, .25),)),
        ("guard_tier", ((15, .40), (9, .15))),
    )
    set_damage_factor = 1 + sum(
        next((bonus for threshold, bonus in tiers if m.get(stat, 0) >= threshold), 0.)
        for stat, tiers in tier_bonuses
    )
    damage = (factor("atk_pct") * factor("out_pct") * (1 + m.get("haste", 0))
              * crit_factor * def_break_factor * elem_factor * opening_factor
              * normal_factor * front_atk_factor * tp_factor * set_damage_factor)

    enemy_atk_div = max(.25, 1 + .80 * m.get("enemy_atk_pct", 0) / 100)
    sustain = max(.5, 1 + (m.get("barrier_phys", 0) + m.get("barrier_magic", 0)) / 80000
                  + m.get("regen", 0) / 40000 + .20 * m.get("ls", 0) / 100
                  + max(0, -m.get("enemy_tpup", 0)) / 200 + m.get("tp_pulse", 0) / 1000)
    dur = (factor("hp_pct") * factor("def_pct") / factor("incoming_pct")
           / max(.01, 1 - m.get("dmg_cut", 0) / 100) / enemy_atk_div * sustain)
    factors = dict(d1=damage,d3=damage,short_d3=damage,opening_aoe=damage,opening_aoe_total=damage,
                   ptank=dur,mtank=dur,heal=factor("heal_pct"),selfheal=factor("heal_pct"),
                   pbuff=factor("buff_pct"),mbuff=factor("buff_pct"),pbreak=factor("debuff_pct"),
                   mbreak=factor("debuff_pct"),dot=factor("dot_pct"))
    result = dict(scores)
    if m.get("start_tp"):
        result["first_action_personal_tp"] = min(100, result.get("first_action_personal_tp",0)+m["start_tp"]/10)
    for tag, mult in factors.items():
        if tag in result and 0 < result[tag] < 100 and mult != 1:
            score = result[tag]/100
            result[tag] = 100*score*mult/(1+score*(mult-1))
    return result


RELIC_DOT_FIRST_TICK = 5  # Both CN recordings show the first relic DOT at 1:25.
RELIC_DOT_APPLY_TIME = 4.08  # CN relic_skill_exec_time for the first poison, curse and blackflame tiers.


def status_damage(mods, kind, time):
    if time < RELIC_DOT_APPLY_TIME:
        return 0.0
    if kind == 1:
        return mods.get("enemy_poison_dot", 0.0)
    if kind == 3:
        return mods.get("enemy_curse_dot", mods.get("enemy_dot", 0.0))
    if kind == 9 and mods.get("weak_tier", 0) >= 4:
        return 10_000 + 500 * max(0.0, time - RELIC_DOT_FIRST_TICK)
    return 0.0


def apply_set_tick(battle, second):
    m = battle.mods
    living = [a for a in battle.ours if a.alive]
    foes = [a for a in battle.foes if a.alive]
    if not living or not foes:
        return
    guard, speed = m.get("guard_tier",0), m.get("speed_tier",0)
    hp = sum(a.hp for a in living)
    if second%15==0 and guard>=9:
        target = min(foes,key=lambda a:a.x)
        for kind in ("phys","magic"):
            battle._relic_hit(target,hp*200,kind)
    if second%20==0 and m.get("crit_tier",0)>=15:
        target=battle.rng.choice(foes)
        for _ in range(5):
            battle._relic_hit(target,50000*(1+int(battle.relic_crits)),"phys")
    if second%15==0 and m.get("tp_pulse"):
        for a in foes:
            a.tp=max(0,a.tp-m["tp_pulse"])
    for a in living:
        if second%9==0 and speed>=15:
            a.tp=1000
        if second%15==0:
            a.tp=min(1000,a.tp+m.get("tp_pulse",0))
            if guard>=15:
                for stat in ("dealt_p","dealt_m"):
                    a.buffs.append([stat,min(200,hp*.0001),False,second+15])
        if second%20==0:
            if speed>=9:
                for stat in ("dealt_p","dealt_m"):
                    a.buffs.append([stat,min(99,sum(u.ub_count for u in battle.ours)),False,second+20])
            for kind, code in (("phys", 1), ("magic", 2)):
                amount=m.get("barrier_"+kind,0)
                if amount:
                    battle._barrier(a, code, amount, second + 20)
        if second in (20,40,60) and m.get("power_tier",0)>={20:4,40:9,60:15}[second]:
            for stat in ("atk","matk"):
                a.buffs.append([stat,a.stat(stat,second)*{20:.3,40:.5,60:.7}[second],False,120])
        if second%30==0 and m.get("cleanse_atk"):
            a.buffs=[b for b in a.buffs if not(b[0] in ("atk","matk") and b[1]<0)]
