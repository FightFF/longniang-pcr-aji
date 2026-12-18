"""Bounded joint allocation for scanned BOSS rosters, also usable offline."""
from dataclasses import dataclass
from itertools import permutations
from collections.abc import Sequence
from typing import Any

from . import strategy as ST


@dataclass(frozen=True)
class Row:
    number: int
    units: Sequence[ST.Unit]
    profile: str = "burst"
    tweak: dict[str, Any] | None = None
    side: str | None = None
    targets: str | None = None
    weak: str | None = None
    attempt: int = 0
    lost: Sequence[Sequence[str]] = ()


def card_key(unit: ST.Unit) -> tuple:
    # Anonymous cards must have the same unique scan key in every row.
    return ("name", unit.name) if unit.name else ("card", unit.key)


def _reserve(rows, candidates, unavailable, prefer_free):
    """Match each remaining row to one eligible card using augmenting paths."""
    owners = {}

    def claim(number, visited):
        eligible = candidates[number]
        for key in sorted(eligible, key=lambda card: card in prefer_free):
            if key in unavailable or key in visited:
                continue
            visited.add(key)
            if key not in owners or claim(owners[key], visited):
                owners[key] = number
                return True
        return False

    for row in rows:
        if not claim(row.number, set()):
            return None
    return owners


def allocate(rows: Sequence[Row]) -> dict[int, ST.TeamPlan]:
    """Try row priorities, then improve the best allocation with bounded cross-row exchanges."""
    if not 2 <= len(rows) <= 3 or len({row.number for row in rows}) != len(rows):
        raise ValueError("joint allocation requires two or three distinct rows")
    rows = sorted(rows, key=lambda row: row.number)
    contexts = {}
    candidates = {}
    for row in rows:
        tweak = {**(row.tweak or {}), "boss": True}
        if row.targets is not None:
            tweak["targets"] = row.targets
        if tweak.get("strict") or tweak.get("mech") or tweak.get("need_hit"):
            tweak["_facts"] = ST.roster_facts(row.units, tweak)
        contexts[row.number] = tweak
        candidates[row.number] = {card_key(unit): unit for unit in row.units}

    def penalize(row, team):
        tweak = contexts[row.number]
        side, front = ST.lineup_violations(team, row.side, tweak)
        names = {u.name for u in team if u.name}
        repeated = len(names) == len(team) and any(names == set(lost) for lost in row.lost)
        return ST.missing_boss_healer(team, tweak), side, front, ST._required_gaps(team, tweak), repeated

    def rank(plans):
        sizes = [len(plans[row.number][0].team) for row in rows]
        scores = [plans[row.number][0].score for row in rows]
        penalties = [plans[row.number][1] for row in rows]
        return (sum(sizes), *(-sum(values) for values in zip(*penalties)), round(sum(scores), 8), tuple(sizes))

    cache = {}

    def pick(row, unavailable):
        key = row.number, frozenset(unavailable)
        if key not in cache:
            units = [u for u in row.units if card_key(u) not in unavailable]
            plan, _ = ST.choose_new_team(
                units, "boss", row.weak, row.attempt, lost=row.lost, tweak=contexts[row.number],
                side=row.side, targets=row.targets, profile=row.profile)
            cache[key] = plan, penalize(row, plan.team)
        return cache[key]

    best = None
    best_rank = None
    for order in permutations(rows):
        used = set()
        plans = {}
        for i, row in enumerate(order):
            remaining = order[i + 1:]
            plan, penalties = pick(row, used)
            keys = {card_key(u) for u in plan.team}
            if remaining and _reserve(remaining, candidates, used | keys, set()) is None:
                # Include the current row in matching so we keep an eligible card as well.
                reservations = _reserve(order[i:], candidates, used, keys)
                if reservations is None:
                    break
                reserved = {key for key, owner in reservations.items() if owner != row.number}
                plan, penalties = pick(row, used | reserved)
                keys = {card_key(u) for u in plan.team}
            if not keys or len(keys) != len(plan.team) or keys & used:
                break
            used.update(keys)
            plans[row.number] = plan, penalties
        if len(plans) != len(rows):
            continue
        priority = rank(plans)
        if best_rank is None or priority > best_rank:
            best, best_rank = plans, priority
    if best is None:
        return {}

    def exchange(row, team, outgoing, incoming):
        tweak = contexts[row.number]
        lineup = [incoming if unit is outgoing else unit for unit in team]
        plan = ST.plan_of(row.units, lineup, row.profile, row.weak, tweak, row.targets)
        plan.score = ST.team_score(plan.team, row.profile, row.weak, tweak, row.side, row.targets)
        if row.side in ST.SIDES:
            plan.side = row.side
            plan.concept = ST.concept_name(plan.team, plan.side)
        return plan, penalize(row, lineup)

    for _ in range(3):
        improved = best
        for i, left in enumerate(rows):
            left_team = best[left.number][0].team
            for right in rows[i + 1:]:
                right_team = best[right.number][0].team
                for a in left_team:
                    for b in right_team:
                        to_left = candidates[left.number].get(card_key(b))
                        to_right = candidates[right.number].get(card_key(a))
                        if to_left is None or to_right is None:
                            continue
                        trial = {**best,
                                 left.number: exchange(left, left_team, a, to_left),
                                 right.number: exchange(right, right_team, b, to_right)}
                        priority = rank(trial)
                        if priority > best_rank:
                            best_rank, improved = priority, trial
        if improved is best:
            break
        best = improved
    return {row.number: best[row.number][0] for row in rows}
