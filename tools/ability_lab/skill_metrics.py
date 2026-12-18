"""Static skill features for the CN master database."""

from collections import Counter
from math import floor
import sqlite3


KEYS = (
    "d1", "d3", "pbreak", "mbreak", "pbuff", "mbuff", "heal",
    "shield", "selfheal", "tpopen", "speed", "patkdown", "matkdown",
)
STAT_EFFECTS = {
    10: "pbuff", 30: "mbuff", 21: "pbreak", 41: "mbreak",
    11: "patkdown", 31: "matkdown",
}
ENEMY_STATS = {"pbreak", "mbreak", "patkdown", "matkdown"}
# Indirect effects whose result in these features depends on combat state.
INDIRECT = {
    9: ("d1", "d3"), 15: ("d1", "d3"),
    32: ("heal", "selfheal"), 33: ("d1", "d3"), 71: ("heal", "selfheal"),
    74: ("d1", "d3"), 78: ("d1", "d3"), 79: ("d1", "d3"),
    83: ("speed",), 97: ("tpopen",), 102: ("d1", "d3"),
    106: ("shield",), 124: ("shield",), 132: ("d1", "d3"),
}


def _effect(row, level, stats):
    """Return (supported values, affected but unquantified keys)."""
    kind = row["action_type"]
    detail = row["action_detail_1"]
    assignment = row["target_assignment"]
    own = row["target_type"] == 7
    count = row["target_count"]
    a, b, c, duration, ticks = (row[f"action_value_{i}"] for i in range(1, 6))

    def amount(key, value):
        return {key: max(0.0, float(value))}, ()

    # Area fields may be centered on the caster and still affect allies.
    if own and (kind in (6, 8, 16, 83, 97, 106, 124) or
                (kind == 48 and row["action_detail_2"] == 2)):
        return {}, ()

    if kind in (1, 36) and (assignment == 1 or kind == 36):
        attack = {(1, 1): "patk", (1, 2): "matk", (1, 3): "patk",
                  (36, 3): "patk", (36, 4): "matk"}.get((kind, detail))
        if attack is None or (kind == 1 and count < 1):
            return {}, ("d1", "d3")
        value = max(0.0, a + b * level + c * stats[attack])
        if kind == 36:
            value *= max(0, floor(ticks))
            count = 3  # Field target_count describes its anchor.
        return {"d1": value, "d3": value * min(3, count)}, ()
    if kind in (10, 38, 50, 115) and detail in STAT_EFFECTS:
        key = STAT_EFFECTS[detail]
        if key in ENEMY_STATS and assignment != 1:
            return {}, ()
        if key not in ENEMY_STATS and (assignment != 2 or (own and kind != 38)):
            return {}, ()
        if kind == 38 and row["action_detail_2"] == 1 and duration == 0:
            return amount(key, (a + b * level) * c)
        if kind == 10 and a == 1 and ticks == 0 and row["action_value_6"] == 0:
            return amount(key, (b + c * level) * duration)
        return {}, (key,)
    if kind in (4, 37, 48) and assignment == 2:
        key = "selfheal" if own and kind != 37 else "heal"
        if kind == 48 and row["action_detail_2"] == 2:
            return amount("tpopen", (a + b * level) * floor(ticks))
        if kind == 4 and detail in (1, 2) and row["action_detail_2"] == 0 and a == 1:
            return amount(key, b + c * level + duration * stats["patk" if detail == 1 else "matk"])
        if (kind == 37 and detail in (3, 4)) or (
            kind == 48 and detail in (1, 2) and row["action_detail_2"] == 1
        ):
            attack = stats["patk" if detail in (1, 3) else "matk"]
            return amount(key, (a + b * level + c * attack) * floor(ticks))
        return {}, (key,)
    if kind == 6 and assignment == 2:
        if detail in range(1, 7) and row["action_detail_2"] == 0:
            return amount("shield", a + b * level)
        return {}, ("shield",)
    if kind == 16 and assignment == 2:
        if detail == 1 and row["action_detail_2"] == 0 and c == duration == 0:
            return amount("tpopen", a + b * level)
        return {}, ("tpopen",)
    if kind == 96 and assignment == 2:
        if detail == 1:
            return amount("tpopen", (a + b * level) * floor(c))
        return {}, ("tpopen",)
    if kind in (8, 99) and assignment == 2 and detail == 2:
        return amount("speed", (a - 1) * c) if b == 0 else ({}, ("speed",))
    return {}, INDIRECT.get(kind, ())


# CN selectors verified against their dispatch operands and skill descriptions.
# Only paired branches with supported effects on both sides earn a lower bound.
VERIFIED_SELECTORS = {33, 900, 3137, 6189}
CONDITIONAL_TEXT = (
    "当", "若", "如果", "成功时", "失败时", "初次", "第一次",
    "处于", "生命值最大时", "在赋予", "对使用物理攻击的敌人追加",
)


def _branch_bounds(skill_id, rows, dependencies, referrers, blocked, level, stats, notes):
    """Value disjoint, verified branch subtrees for a single cast."""
    for selector, row in rows.items():
        field_switch = row["action_type"] == 53 and row["action_detail_1"] == 109100101
        if (not (field_switch or (row["action_type"] == 28 and row["action_detail_1"] in VERIFIED_SELECTORS))
                or selector in blocked or (row["description"] or "").startswith(CONDITIONAL_TEXT)):
            continue
        left, right = row["action_detail_2"], row["action_detail_3"]
        if not left or not right or left == right or not {left, right} <= rows.keys():
            continue

        arms = [{left}, {right}]
        for arm in arms:
            while True:
                children = {action for action, parent in dependencies.items() if parent in arm}
                if children <= arm:
                    break
                arm.update(children)
        # Shizuru's linked selectors test the identical field and reuse the
        # matching target of the preceding pair. Count each direct pair once.
        if field_switch:
            if any(referrers.get(i) != {selector} for i in (left, right)):
                continue
            active, _ = _effect(rows[left], level, stats)
            inactive, _ = _effect(rows[right], level, stats)
            bounds = {k: min(active[k], inactive[k]) for k in active.keys() & inactive.keys()}
            yield {left, right}, bounds, active.keys() ^ inactive.keys()
            continue
        if arms[0] & arms[1]:
            continue
        # A shared unconditional target-selection parent is valid (e.g. Fubuki).
        # Additional dispatchers/modifiers and nested conditionals stay unknown.
        if dependencies[left] in arms[0] or dependencies[right] in arms[1] or any(
            action not in rows
            or referrers.get(action, set()) - {selector}
            or dependencies[action] in blocked - arm
            or rows[action]["action_type"] == 28
            for arm in arms for action in arm
        ):
            continue

        totals = [Counter(), Counter()]
        unresolved = [set(), set()]
        for arm, total, missing in zip(arms, totals, unresolved):
            for action in sorted(arm):
                effect, unsupported = _effect(rows[action], level, stats)
                missing.update(unsupported)
                # A branch root's condition is the selector itself. Do not
                # infer an additional child's textual condition from that root.
                if action not in (left, right) and (
                    rows[action]["description"] or ""
                ).startswith(CONDITIONAL_TEXT):
                    missing.update(effect)
                else:
                    total.update(effect)
        values, unknown = Counter(), set()
        for key in sorted(totals[0].keys() | totals[1].keys() | unresolved[0] | unresolved[1]):
            low, high = sorted((totals[0][key], totals[1][key]))
            if not low or key in unresolved[0] or key in unresolved[1]:
                unknown.add(key)
            if low:
                values[key] += low
            if key not in unresolved[0] and key not in unresolved[1]:
                notes.add(f"skill {skill_id}: branch {selector} {key} {low:g}..{high:g}/cast; lower bound used")
            else:
                notes.add(f"skill {skill_id}: branch {selector} {key} upper bound unknown")
        yield arms[0] | arms[1], values, unknown


def _skill(db, skill_id, level, stats, notes):
    values, unknown = Counter(), set()
    skill = db.execute("SELECT * FROM skill_data WHERE skill_id=?", (skill_id,)).fetchone()
    if skill is None:
        notes.add(f"missing skill {skill_id}")
        return values, set(KEYS)
    rows, dependencies = {}, {}
    for slot in range(1, 11):
        action_id = skill[f"action_{slot}"]
        if action_id:
            dependencies[action_id] = skill[f"depend_action_{slot}"]
    if not dependencies:
        return values, unknown
    marks = ",".join("?" for _ in dependencies)
    for row in db.execute(f"SELECT * FROM skill_action WHERE action_id IN ({marks})", tuple(dependencies)):
        rows[row["action_id"]] = row
    for row in db.execute(f"SELECT * FROM labyrinth_skill_action_replace WHERE class_id=1 AND action_id IN ({marks})", tuple(dependencies)):
        rows[row["action_id"]] = row
    for missing in dependencies.keys() - rows.keys():
        notes.add(f"skill {skill_id}: missing action {missing}")
        unknown.update(KEYS)

    # These actions dispatch, modify or gate other actions. An action ID in an
    # operand is an exact reference, not an independently cast contribution.
    blocked = set()
    referrers = {}
    for action_id, row in rows.items():
        kind = row["action_type"]
        if kind in (1, 4, 6, 7, 8, 10, 16, 36, 37, 38, 48, 83, 96, 99):
            continue
        for i in ((2, 3) if kind == 28 else (1, 2, 3)):
            target = row[f"action_detail_{i}"]
            if target in rows and target != action_id:
                blocked.add(target)
                referrers.setdefault(target, set()).add(action_id)
                notes.add(f"skill {skill_id}: action {action_id} type {kind} references {target}")
        if kind == 45 and row["action_value_1"] > 0:
            blocked.update(rows)
            notes.add(f"skill {skill_id}: limited-use action {action_id}")
    for action_id, row in rows.items():
        if (row["description"] or "").startswith(CONDITIONAL_TEXT):
            blocked.add(action_id)
    for action_id in rows:
        seen = {action_id}
        parent = dependencies[action_id]
        while parent:
            if parent in blocked or parent in seen or parent not in rows:
                blocked.add(action_id)
                break
            seen.add(parent)
            parent = dependencies[parent]

    quantified = set()
    # A positive target-count modifier can only increase this flat debuff.
    # Retain the unmodified amount as a lower bound, without guessing targets.
    for aid, sources in referrers.items():
        target = rows[aid]
        parent = dependencies[aid]
        if (len(sources) != 1 or (parent and (parent in blocked or parent not in rows))
                or target["action_type"] != 10
                or target["action_detail_1"] not in (21, 41)
                or (target["description"] or "").startswith(CONDITIONAL_TEXT)):
            continue
        modifier = rows[next(iter(sources))]
        if (modifier["action_type"] == 26 and modifier["action_detail_1"] == aid
                and modifier["action_detail_2"] == 2 and modifier["action_value_1"] == 4
                and all(modifier[f"action_value_{i}"] >= 0 for i in range(2, 6))
                and not any(r["action_type"] == 45 for r in rows.values())):
            effect, _ = _effect(target, level, stats)
            values.update(effect)
            quantified.add(aid)
    for actions, lower, unresolved in _branch_bounds(
        skill_id, rows, dependencies, referrers, blocked, level, stats, notes
    ):
        quantified.update(actions)
        values.update(lower)
        unknown.update(unresolved)
    for action_id, row in rows.items():
        if action_id in quantified:
            continue
        effect, unsupported = _effect(row, level, stats)
        description = row["description"] or ""
        if action_id in blocked:
            unsupported = (*unsupported, *effect)
            effect = {}
        if unsupported:
            unknown.update(unsupported)
            notes.add(f"skill {skill_id}: action {action_id} type {row['action_type']} omitted ({','.join(unsupported)})")
        if row["target_type"] == 7 and row["action_detail_1"] in (10, 30) and row["action_type"] == 10:
            notes.add(f"skill {skill_id}: self attack buff {action_id} excluded from ally buffs")
        kind, detail = row["action_type"], row["action_detail_1"]
        if row["target_assignment"] == 1 and (
            (kind == 10 and detail in (61, 71, 111, 121, 141)) or kind == 16
        ):
            notes.add(f"skill {skill_id}: unscored action {action_id} {description}")
        for key in effect.keys() & {"shield", "tpopen", "speed"}:
            scope = ("field" if kind in (96, 99) else
                     "self" if row["target_type"] == 7 else "ally")
            notes.add(f"skill {skill_id}: {key} {action_id} {scope}")
        values.update(effect)
    return values, unknown


def extract(
    db: sqlite3.Connection, unit_id: int, level: int, enhanced: bool | dict[str, bool],
    stats: dict[str, float], *, pattern=None, skills: dict[int, int] | None = None,
) -> tuple[dict[str, float | None], str]:
    """Return (metrics, notes), optionally using a selected pattern row and skill map.

    Pass a unit_attack_pattern row as pattern and a complete rotation-code to
    skill-ID mapping as skills. Each overrides its default selection independently.
    """
    unit = db.execute("SELECT * FROM unit_skill_data WHERE unit_id=?", (unit_id,)).fetchone()
    if unit is None:
        return dict.fromkeys(KEYS), f"missing unit_skill_data {unit_id}"
    notes = set()
    if isinstance(enhanced, bool):
        ue1, ue2, six = enhanced, enhanced, False
    else:
        ue1, ue2, six = (enhanced.get("ue1", True), enhanced.get("ue2", True),
                         enhanced.get("six", False))
    enabled_evolutions = {0: six, 1001: ue1, 1002: ue2}
    skills_override = skills
    if skills is None:
        skills = {}
        for code, slot in [(0, "union_burst"), *[(1000 + i, f"main_skill_{i}") for i in range(1, 11)]]:
            base = unit[slot]
            evolution = ("union_burst_evolution" if code == 0
                         else f"main_skill_evolution_{code - 1000}")
            skill_id = (unit[evolution] if base and enabled_evolutions.get(code) else 0) or base
            if not skill_id:
                continue
            if enhanced is not False:
                refort = db.execute(
                    """SELECT rf_skill_id FROM unit_skill_data_rf
                       WHERE skill_id=? AND min_lv<=? AND (max_lv<0 OR max_lv>=?)
                       ORDER BY min_lv DESC, id LIMIT 1""",
                    (skill_id, level, level),
                ).fetchone()
                if refort and refort[0] and (code != 0 or six or refort[0] != unit["union_burst_evolution"]):
                    skill_id = refort[0]
            skills[code] = skill_id
            if skill_id != base:
                notes.add(f"{slot} {base}->{skill_id}")

    patterns = [pattern] if pattern is not None else db.execute(
        "SELECT * FROM unit_attack_pattern WHERE unit_id=? ORDER BY pattern_id", (unit_id,)
    ).fetchall()
    opening, loop = [], []
    if patterns:
        pattern = patterns[0]
        start, end = pattern["loop_start"], pattern["loop_end"]
        if 1 <= start <= end <= 20:
            entries = [pattern[f"atk_pattern_{i}"] for i in range(1, end + 1)]
            opening = [code for code in entries if code]
            loop = [code for code in entries[start - 1:] if code]
        if len(patterns) > 1:
            notes.add(f"pattern {pattern['pattern_id']}: alternate patterns omitted")
    fallback = not loop
    if fallback:
        loop = [code for code in skills if code]
        notes.add("missing/invalid loop: one cast per normal skill; opening TP unknown")
    if any(code != 1 and code not in skills for code in loop + opening):
        notes.add("unmapped rotation entries omitted (possible alternate form)")
    if skills_override is None and (unit["sp_union_burst"] or any(unit[f"sp_skill_{i}"] for i in range(1, 6))):
        notes.add("alternate-form skills omitted")

    cycle = ([0] if 0 in skills else []) + loop
    # Consider only the first traversal for opening TP. UB needs TP to fire.
    contributions = {code: _skill(db, skills[code], level, stats, notes)
                     for code in dict.fromkeys(cycle + opening) if code in skills}
    metrics = {}
    for key in KEYS:
        if key == "tpopen" and fallback:
            metrics[key] = None
            continue
        entries = [contributions[code] for code in (opening if key == "tpopen" else cycle)
                   if code in contributions]
        total = sum(values[key] for values, _ in entries)
        partial = any(key in unknown for _, unknown in entries)
        if partial and total:
            notes.add(f"{key}: partial")
        metrics[key] = (None if partial and not total else
                        float(total) / (1 if key == "tpopen" else max(1, len(cycle))))
    return metrics, " | ".join(sorted(notes))
