"""Shadow-only ability evidence from unconditional actions in the CN rotation."""
from dataclasses import dataclass
from math import inf

from . import abilities, mastery


@dataclass
class RotationEvidence:
    single: float
    multi: float
    opening: float
    first_area: float | None
    support: list
    observed_seconds: float


def rotation(actor, unit, timing, horizon=60):
    pattern = unit["pat"][0]
    sequence = pattern["seq"][:pattern["end"]]
    index = 0
    elapsed = single = multi = opening = 0.
    first_area = inf
    support = []
    while elapsed < horizon and sequence:
        code = sequence[index]
        index += 1
        if index >= len(sequence):
            index = max(0, min(len(sequence)-1, pattern["start"]-1))
        skill = actor.sk.get(str(code))
        if skill is None and code != 1:
            return None
        motion = (timing.get("skills", {}).get(str(skill["id"])) if skill
                  else timing.get("normal"))
        if not motion:
            return None
        cast, duration, offsets = motion
        # Like Battle, a zero-length skill still occupies time through its final effect.
        if skill and duration == 0 and offsets:
            duration = max((hit[0] for hits in offsets.values() for hit in hits), default=0)
        if not duration or duration < 0:
            return None
        start = elapsed + cast
        elapsed = start + duration
        if not skill:
            amount = actor.stat("matk" if actor.atk_type == "magic" else "atk", 0)
            for offset, fraction in offsets or [(0,1)]:
                if start + offset <= horizon:
                    single += amount*fraction
                    multi += amount*fraction
            continue
        actions = skill["acts"]
        children = {child for a in actions if a["t"] in (23,28,114)
                    for child in (a["d"][:2] if a["t"] == 114 else a["d"][1:3])}
        for action in actions:
            if action["id"] in children or action.get("dep") in children:
                continue
            v, d = action["v"], action["d"]
            hits = offsets.get(str(action["id"]), []) if offsets else []
            instant = start + (hits[0][0] if hits else 0)
            if instant > horizon:
                continue
            if action["t"] == 1 and action["ta"] == 1:
                power = actor.stat("matk" if d[0] == 2 else "atk", 0)
                lv = actor.level_of(str(code))
                raw = max(0,v[0]+v[1]*lv+(v[2]+v[3]*lv)*power)
                targets = min(3, max(1,action["tc"]))
                for offset, fraction in hits or [(0,1)]:
                    t = start+offset
                    if t > horizon:
                        continue
                    single += raw*fraction
                    multi += raw*targets*fraction
                    if targets > 1:
                        first_area = min(first_area,t)
                        if t <= 10:
                            opening += raw*targets*fraction
            elif action["t"] in (4,6,10,16):
                support.append((round(instant,2),action["id"],action["t"],action["tt"],action["tc"]))
    return RotationEvidence(single/horizon,multi/horizon,opening,
                            first_area if first_area != inf else None,support,horizon)


def apply_skill_change(scores, changes):
    """Adjust the raw support value for the observed skill variant before rescaling."""
    scales = abilities._dataset()["scales"]
    for tag, (before, after) in changes.items():
        scale = scales[tag]
        score = scores.get(tag)
        if before and score is not None and 0 < score < 100:
            raw = scale * score / (100 - score) * after / before
        else:
            raw = after
        scores[tag] = 100 * raw / (scale + raw)


def scores(name, borrowed, evidence, slots=None, panel=None, reference=None):
    result = abilities.profile(name, borrowed, mastery_slots=slots)
    if panel and reference and not borrowed:
        # Only scale the attack-dependent part measured by the static projection.
        attack = max(("atk", "matk"), key=lambda key: reference.get(key, 0))
        delta = panel[attack] / max(1, reference[attack]) - 1
        scales = abilities._dataset()["scales"]
        coefficients = mastery._data()["units"].get(name, {}).get("attack_deltas", {})
        for tag, coefficient in coefficients.items():
            score, scale = result.get(tag, 0), scales.get(tag)
            if scale and 0 < score < 100:
                raw = max(0, scale * score / (100 - score) + coefficient * delta)
                result[tag] = 100 * raw / (scale + raw)
        for tag, defense in (("ptank", "pdef"), ("mtank", "mdef")):
            base = reference["hp"] * (100 + reference[defense])
            factor = panel["hp"] * (100 + panel[defense]) / max(1, base)
            score = result.get(tag, 0)
            if 0 < score < 100:
                result[tag] = 100 * score * factor / (100 - score + score * factor)
    if evidence is None:
        return result
    # Direct non-UB damage is a partial view. Keep mechanics, UB and
    # uncertain branches in the existing baseline as the dominant component.
    for tag, value, scale in (("d1",evidence.single,82000),("d3",evidence.multi,108000),
                              ("short_d3",evidence.opening,1050000)):
        if tag == "short_d3" and evidence.first_area is not None:
            baseline = result.get(tag, result.get("d3"))
            measured = 100*value/(value+scale)
            result[tag] = measured if baseline is None else .8*baseline+.2*measured
        elif value > 0 and result.get(tag) is not None:
            result[tag] = .8*result[tag]+.2*(100*value/(value+scale))
    return result
