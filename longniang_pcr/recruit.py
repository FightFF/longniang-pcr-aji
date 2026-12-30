"""战后角色奖励的整队试排。"""
from dataclasses import dataclass, field

from . import strategy as st


GAP_FIELDS = ("empty_slots", "wrong_side_dealers", "front_guard", "healers", "dealers", "effects", "aoe_dealers")


def boss_trial_targets(guide):
    """Use a scouted guide's explicit target mode or its known enemy group."""
    guide = guide or {}
    return guide.get("targets") or ("multi" if (guide.get("stats") or {}).get("mobs") else "single")


def recruit_context(roster, confirmed, side, tweak):
    """The preliminary add-one comparison has at most four fielded allies."""
    roster = st.distinct_units(roster)
    played = set(confirmed)
    lineup = [unit for unit in roster if unit.name in played]
    if len(lineup) != 5 and len(roster) > 4:
        return st.choose_team(roster, "normal", size=4, side=side, targets="multi", tweak=tweak).team
    if len(lineup) == 5:
        context = st.ability_tweak(tweak, side, "multi")
        return max((lineup[:i] + lineup[i + 1:] for i in range(5)),
                   key=lambda team: st.ability_value(team, "multi", context))
    return roster


def _side_coverage(units, sides):
    """Reserve fixed-lane dealers first and use each flexible dealer only once."""
    fixed = dict.fromkeys(st.SIDES, 0)
    flexible = 0
    for u in units:
        lanes = st.damage_sides(u) if st.has_damage(u) else ()
        if len(lanes) == 1:
            fixed[lanes[0]] += 1
        elif len(lanes) > 1:
            flexible += 1
    filled = []
    for side in sides:
        if side not in st.SIDES:
            filled.append(0)
            continue
        exact = min(fixed[side], 2)
        flex = min(flexible, 2 - exact)
        fixed[side] -= exact
        flexible -= flex
        filled.append(exact + flex)
    return tuple(filled)


def side_recruits(book, owned, roster, names, roles, targets, *, guide=None, ability_profiles=None):
    """按实出队伍的顺序补物法输出，每队预留两个可同时上阵的输出位。"""
    def candidate(name, attr, role):
        return unit(book, owned, None, name, role, attr, abilities=(ability_profiles or {}).get(name))

    existing = [candidate(name, attr, role) for name, (attr, role) in roster.items()
                if not owned or book.owns(name) is not False]
    offers = {i: candidate(name, None, role) for i, (name, role) in enumerate(zip(names, roles))
              if name and name not in roster and (not owned or book.owns(name) is not False)}
    if guide and any(st.has_abilities(u) for u in [*existing, *offers.values()]):
        need = set(guide.get("need") or ()) | set(guide.get("always") or ())
        hit_kind = (guide.get("hits") or {}).get("type")

        def front(u):
            return u.pos is not None and (u.kind == "tank" or
                                          (not guide.get("official_tank") and st.can_stand_in(u, hit_kind)))

        slots = len(targets)
        for role, covers in (("tank", front), ("heal", st.can_heal)):
            per_team = max(1, int(guide.get("heals") or 1)) if role == "heal" else 1
            if role in need and sum(covers(u) for u in existing) < per_team * slots:
                picks = [i for i, u in offers.items() if covers(u)]
                if picks:
                    return picks

    prior = _side_coverage(existing, targets)
    improved = {i: _side_coverage([*existing, u], targets) for i, u in offers.items()}
    best = max(improved.values(), default=prior)
    if best > prior:
        first = next(i for i, (before, after) in enumerate(zip(prior, best)) if after > before)
        return [i for i, coverage in improved.items() if coverage[:first + 1] == best[:first + 1]]
    return None


def unit(book, owned, rates, name, role, attr, *, abilities=None):
    # Older replay callers still pass rates. Decisions use ability profiles.
    return st.Unit(name, role, attr, name=name,
                   func=book.role_as(name), tags=book.tags(name), atk=book.atk(name),
                   aid=book.aid(name), hit=book.hit(name), pos=book.pos(name),
                   pvp=book.is_pvp(name),
                   unlisted=bool((owned or name in getattr(book, "new_units", ())) and book.owns(name) is False), abilities=abilities)


def compare(team, offers, pick, profile, targets, tweak=None, eligible=None):
    guide = tweak or {}
    sides = guide.get("sides") or []
    side = sides[0] if sides else guide.get("side")

    row = _TrialRow(1, side, targets, profile, guide, {u.name: u for u in [*offers, *team]})
    names = [u.name for u in team]
    indices = range(len(offers)) if eligible is None else eligible
    return _compare_roster([row], [names], [u.name for u in offers], set(names), indices, pick)


@dataclass
class _TrialRow:
    number: int
    side: str | None
    targets: str
    profile: str
    guide: dict
    units: dict[str, st.Unit]
    cache: dict = field(default_factory=dict)

    def evaluate(self, names):
        key = tuple(sorted(names))
        if key not in self.cache:
            team = [self.units[name] for name in key]
            guide = self.guide
            needs = set(guide.get("need") or ()) | set(guide.get("always") or ())
            wrong_side, front = st.lineup_violations(team, self.side, guide)
            heal = max(0, int(guide.get("heal_min") or guide.get("heals") or 1)
                       - sum(st.can_heal(u) for u in team)) if "heal" in needs else 0
            dealers = sum(st.has_damage(u) and (self.side not in st.SIDES or self.side in st.damage_sides(u, guide))
                          for u in team)
            effect = frozenset(guide.get("want") or ())
            wanted = st.guide_effect_limit(effect, min(st.WANT_HARD, int(guide.get("effect") or 0)))
            effects = max(0, wanted - st.guide_effect_count(team, effect)) if effect else 0
            aoe = max(0, st.AOE_WANT - st.aoe_dealers(team)) if guide.get("need_hit") == "aoe" else 0
            gap = (5 - len(team), wrong_side, front, heal, max(0, 2 - dealers), effects, aoe)
            score = st.team_score(team, self.profile, tweak=guide, side=self.side, targets=self.targets)
            self.cache[key] = gap, score
        return self.cache[key]

    def rank(self, names):
        gap, score = self.evaluate(names)
        return tuple(-n for n in gap), score


def _baseline(rows, roster, preferred=(), seed=None, seed_row=0):
    """先保留稀缺阵营的输出，逐轮分配，最后用未占用名单局部换位。"""
    teams = [[] for _ in rows]
    free = list(roster)
    if seed is not None:
        teams[seed_row].append(seed)
        free.remove(seed)

    def availability(i):
        row = rows[i]
        count = sum(st.has_damage(row.units[n]) and row.side in st.damage_sides(row.units[n], row.guide) for n in roster)
        demand = sum(other.side == row.side for other in rows)
        return (row.side not in st.SIDES, count / demand, row.number)

    order = sorted(range(len(rows)), key=availability)
    for slot in range(5):
        for i in order:
            if free and len(teams[i]) <= slot:
                name = max(free, key=lambda n: rows[i].rank([*teams[i], n]))
                teams[i].append(name)
                free.remove(name)
    if len(rows) == 1 and len(preferred) == len(teams[0]) and rows[0].rank(preferred) > rows[0].rank(teams[0]):
        teams[0] = list(preferred)
        free = [name for name in roster if name not in teams[0]]
    for i in order:
        row, team = rows[i], teams[i]
        best_rank = row.rank(team)
        best = None
        for name in free:
            for trial, out in _placements(team, name):
                if seed is not None and out == seed:
                    continue
                rank = row.rank(trial)
                if rank > best_rank:
                    best_rank, best = rank, (trial, name, out)
        if best is not None:
            teams[i], name, out = best
            free.remove(name)
            if out is not None:
                free.append(out)
    for index, i in enumerate(order):
        for j in order[index + 1:]:
            first, second = rows[i], rows[j]
            first_gap, first_score = first.evaluate(teams[i])
            second_gap, second_score = second.evaluate(teams[j])
            best_rank = (max(first_gap, second_gap), min(first_gap, second_gap), -first_score - second_score)
            best = None
            for a, left in enumerate(teams[i]):
                for b, right in enumerate(teams[j]):
                    left_team = [*teams[i][:a], right, *teams[i][a + 1:]]
                    right_team = [*teams[j][:b], left, *teams[j][b + 1:]]
                    left_gap, left_score = first.evaluate(left_team)
                    right_gap, right_score = second.evaluate(right_team)
                    rank = (max(left_gap, right_gap), min(left_gap, right_gap), -left_score - right_score)
                    if rank < best_rank:
                        best_rank, best = rank, (left_team, right_team)
            if best is not None:
                teams[i], teams[j] = best
    return teams


def _placements(team, name):
    if len(team) < 5:
        yield [*team, name], None
    for i, out in enumerate(team):
        yield [*team[:i], name, *team[i + 1:]], out


def combat_recruit(lineup, offers, eligible):
    """Compare each recruit's best available single-target or group lineup."""
    scores = [{} for _ in offers]
    for targets in ("single", "multi"):
        context = st.ability_tweak({"road_opening": targets == "multi"}, None, targets)
        baseline = st.ability_value(lineup, targets, context)
        for i in eligible:
            if not st.has_abilities(offers[i]):
                continue
            scores[i][targets] = max(st.ability_value(team, targets, context)
                                     for team, _ in _placements(lineup, offers[i])) - baseline
    best = max(eligible, key=lambda i: (bool(scores[i]), max(scores[i].values(), default=0.0),
                                        bool(offers[i].name), not offers[i].unlisted, -i))
    return best, dict(pick=best, lineup=[unit.name for unit in lineup],
                      candidates=[dict(name=unit.name, eligible=i in eligible,
                                       scores={k: round(v, 4) for k, v in scores[i].items()} or None)
                                  for i, unit in enumerate(offers)])


def _compare_roster(rows, teams, offers, roster, eligible, pick):
    """Add each offer to a separate pool and build all teams with that offer fielded."""
    baseline = [row.evaluate(team) for row, team in zip(rows, teams)]
    weakest = sorted(range(len(rows)), key=lambda i: (baseline[i][0], -baseline[i][1]), reverse=True)
    neutral = (0,) * len(baseline[0][0])
    detail, ranks = [], []
    for name in offers:
        result = dict(name=name, outside=rows[0].units[name].unlisted, gain=0.0, out=None,
                      team=None, gap_gain=None, changes=[], fielded_delta=None)
        best = ((neutral,) * len(rows), 0.0)
        fielded = None
        if name not in roster:
            for i in range(len(rows)):
                proposed = _baseline(rows, [*roster, name], seed=name, seed_row=i)
                values = [row.evaluate(team) for row, team in zip(rows, proposed)]
                gaps = [tuple(a-b for a, b in zip(before[0], after[0]))
                        for before, after in zip(baseline, values)]
                gain = round(sum(after[1]-before[1] for before, after in zip(baseline, values)), 3)
                rank = (tuple(gaps[j] for j in weakest), gain)
                # Keep the best fielded alternative even when benching is preferable.
                safe = all(gap >= neutral for gap in gaps)
                if fielded is None or (safe, rank) > fielded:
                    fielded = (safe, rank)
                    result.update(fielded_delta=gain, fielded_lineups=proposed)
                if not safe or rank <= best:
                    continue
                best = rank
                slot = next(j for j, team in enumerate(proposed) if name in team)
                target = next((j for j in weakest if gaps[j] > neutral), slot)
                changes = []
                for row, before, after in zip(rows, teams, proposed):
                    added = [n for n in after if n not in before]
                    removed = [n for n in before if n not in after]
                    for k in range(max(len(added), len(removed))):
                        changes.append(dict(team=row.number, **{"in": added[k] if k < len(added) else None,
                                                               "out": removed[k] if k < len(removed) else None}))
                result.update(gain=gain, team=rows[target].number, gap_gain=list(gaps[target]),
                              out=next((c["out"] for c in changes if c["in"] == name), None), changes=changes)
        ranks.append(best)
        detail.append(result)
    best_rank = max(ranks[i] for i in eligible)
    winners = [i for i in eligible if ranks[i] == best_rank]
    return dict(base=round(sum(score for _, score in baseline), 3), rows=detail, best=winners,
                agrees=pick in winners, method="candidate_pool_lineups", gap_fields=list(GAP_FIELDS),
                team_rows=[dict(team=row.number, side=row.side, targets=row.targets, profile=row.profile,
                                lineup=team, gap=list(gap), base=round(score, 3))
                           for row, team, (gap, score) in zip(rows, teams, baseline)])


def _roster_trial(book, owned, team, offers, pick, boss, eligible,
                  run_units, boss_teams, ability_profiles, boss_row_tweaks, road_tweak, later_boss):
    cards = {name: (name, role, attr) for name, (attr, role) in run_units.items() if name}
    cards.update({name: (name, role, attr) for name, role, attr in team if name and name not in cards})
    if not cards or len(offers) != 3 or not all(card[0] for card in offers):
        return pick, {}
    offer_names = [card[0] for card in offers]
    if len(set(offer_names)) != len(offer_names):
        return pick, {}
    all_cards = {**dict(zip(offer_names, offers)), **cards}
    indices = list(range(len(offers)) if eligible is None else eligible)
    if not indices:
        return pick, {}
    profiles = ability_profiles or {}

    def make_row(number, side, targets, profile, guide, scores):
        chosen_profile = guide.get("profile")
        return _TrialRow(number, side, guide.get("targets") or targets,
                         chosen_profile if chosen_profile in st.PROFILES else profile, guide,
                         {name: unit(book, owned, None, *card, abilities=scores.get(name))
                          for name, card in all_cards.items()})

    road = make_row(1, None, "multi", "fast", {**(road_tweak or {}), "targets": "multi"},
                    profiles.get("road", {}))
    road_rows = [road]
    preferred = list(dict.fromkeys(card[0] for card in team if card[0] in cards))
    results = {"road": _compare_roster(road_rows, _baseline(road_rows, cards, preferred),
                                       offer_names, cards, indices, pick)}
    def compare_boss(guide, count, tweaks, common, per_row):
        sides = list(guide.get("sides") or [guide.get("side")])
        count = max(1, count if count is not None else len(sides)) if guide else 1
        rows = []
        for number in range(1, count + 1):
            override = tweaks.get(number, {})
            row_guide = {**guide, **override, "boss": True}
            row_guide["tag_weights"] = {**(guide.get("tag_weights") or {}), **(override.get("tag_weights") or {})}
            row_scores = per_row.get(number, {})
            row_profiles = {name: {**common.get(name, {}), **row_scores.get(name, {})}
                            for name in common.keys() | row_scores.keys()}
            account_profile = getattr(st.abilities, "AccountRewardProfile", ())
            for name in row_profiles:
                scores = row_scores.get(name, common.get(name))
                if isinstance(scores, account_profile):
                    row_profiles[name] = scores
            side = override.get("side", sides[number - 1] if number <= len(sides) else guide.get("side"))
            rows.append(make_row(number, side, boss_trial_targets(row_guide), "burst", row_guide, row_profiles))
        return _compare_roster(rows, _baseline(rows, cards), offer_names, cards, indices, pick)

    results["boss"] = compare_boss(boss or {}, boss_teams, boss_row_tweaks or {},
                                   profiles.get("boss", {}), profiles.get("boss_rows", {}))
    road_scores, boss_scores = (results[key]["rows"] for key in ("road", "boss"))
    if boss and any(any(boss_scores[i]["gap_gain"] or ()) for i in results["boss"]["best"]):
        pool = results["boss"]["best"]
        score = lambda i: road_scores[i]["gain"]  # noqa: E731
    else:
        pool = indices
        score = lambda i: road_scores[i]["gain"] + (boss_scores[i]["gain"] if boss else 0)  # noqa: E731
        if all(score(i) == 0 and not any(road_scores[i]["gap_gain"] or ()) for i in pool):
            if later_boss:
                later = compare_boss(later_boss["guide"], later_boss["teams"],
                                     later_boss.get("tweaks", {}), {}, later_boss.get("profiles", {}))
                results["later_boss"] = later
                if any(later["rows"][i]["gain"] > 0 or any(later["rows"][i]["gap_gain"] or ())
                       for i in later["best"]):
                    pool = later["best"]

            def replacement(i):
                deltas = [road_scores[i]["fielded_delta"]]
                if boss:
                    deltas.append(boss_scores[i]["fielded_delta"])
                known = [value for value in deltas if value is not None]
                return sum(known) / len(known) if known else float("-inf")

            selected = max(pool, key=lambda i: (replacement(i), i == pick))
            results["fallback"] = dict(method="later_boss" if pool is not indices else "fielded_replacement",
                                       pool=pool, pick=selected)
            return selected, results
    return max(pool, key=lambda i: (score(i), i == pick)), results


def confirm_boss_pick(initial, proposed, trial, eligible, simulate_row):
    """A bench tie on the road needs independent evidence before changing the invitation."""
    if initial == proposed or not trial or initial not in eligible:
        return proposed
    road, boss = trial["road"], trial["boss"]
    if road.get("method") not in ("reserved_roster_swaps", "candidate_pool_lineups"):
        return proposed
    if any(road["rows"][i]["gain"] > 0 or any(road["rows"][i]["gap_gain"] or ()) for i in eligible):
        return proposed
    if any(boss["rows"][proposed]["gap_gain"] or ()):
        return proposed
    if trial.get("fallback", {}).get("method") == "later_boss":
        return proposed
    evidence = trial["boss_confirmation"] = dict(reason="no_simulated_advantage", rows=[])
    if road["method"] == "candidate_pool_lineups":
        fallback = proposed
        evidence["reason"] = "label_fallback"
    else:
        fallback = initial
    if len(boss["team_rows"]) != 1 or simulate_row is None:
        return fallback
    row, = boss["team_rows"]
    teams = []
    for i in (initial, proposed):
        if lineups := boss["rows"][i].get("fielded_lineups"):
            teams.append(lineups[0])
            continue
        names = row["lineup"][:]
        for change in boss["rows"][i]["changes"]:
            if change["team"] == row["team"]:
                if change["out"] is None:
                    names.append(change["in"])
                else:
                    names[names.index(change["out"])] = change["in"]
        teams.append(names)
    if any(len(names) != 5 for names in teams):
        return fallback
    if set(teams[0]) == set(teams[1]):
        evidence["reason"] = "no_simulated_advantage"
        return initial
    pair = simulate_row(row, teams)
    if not pair or len(pair) != 2 or not all(pair):
        return fallback
    evidence["reason"] = "no_simulated_advantage"
    evidence["rows"].append(dict(team=row["team"], lineups=teams, simulations=pair))
    old, new = pair
    casualties_known = old["deaths"] is not None and new["deaths"] is not None
    changed = new["win"] and (not old["win"] or casualties_known and (
        new["deaths"] < old["deaths"]
        or new["deaths"] == old["deaths"] and old["seconds"] - new["seconds"] > 1))
    if changed:
        evidence["reason"] = "simulated_advantage"
    return proposed if changed else initial


def trial_recruit(book, owned, team, offers, pick, road_rates=None, boss_rates=None, boss=None, eligible=None, *,
                  ability_profiles=None, run_units=None, boss_teams=None, boss_row_tweaks=None,
                  boss_row_rates=None, road_tweak=None, later_boss=None, simulate_row=None):
    """已知局内名单时，优先补首领实排队的缺口，再看换位增益。"""
    if run_units is not None:
        proposed, trial = _roster_trial(book, owned, team, offers, pick, boss, eligible,
                             run_units, boss_teams, ability_profiles, boss_row_tweaks, road_tweak, later_boss)
        return confirm_boss_pick(pick, proposed, trial, range(len(offers)) if eligible is None else eligible,
                                 simulate_row), trial
    if not owned or len(team) != 5 or len(offers) != 3 or not all(all(card) for card in [*team, *offers]):
        return pick, {}
    if len({card[0] for card in team}) != 5 or len({card[0] for card in offers}) != 3:
        return pick, {}
    results = {}
    for key, profile, targets in (("road", "fast", "multi"), ("boss", "burst", boss_trial_targets(boss))):
        profiles = (ability_profiles or {}).get(key, {})
        lineup = [unit(book, owned, None, *card, abilities=profiles.get(card[0])) for card in team]
        candidates = [unit(book, owned, None, *card, abilities=profiles.get(card[0])) for card in offers]
        tweak = {**(boss or {}), "boss": True} if key == "boss" else road_tweak
        results[key] = compare(lineup, candidates, pick, profile, (tweak or {}).get("targets") or targets, tweak, eligible)
    winners = set(results["road"]["best"]) & set(results["boss"]["best"])
    if len(winners) == 1 and pick not in winners:
        return winners.pop(), results
    return pick, results
