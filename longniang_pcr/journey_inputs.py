"""Adapt the walk flow's observed state to the reward policy."""

from collections import Counter
from itertools import combinations
from math import comb

from . import unit_preload, abilities, journey_policy as policy, recruit, relics, score, strategy

OPENING_CANDIDATE_CAP = 48
OPENING_BOSS_CAP = 20
FINAL_BOSS_AREA_WEIGHT = {1: 0.15, 2: 0.15, 3: 0.35}
SINGLE_TEAM_BOSS_CONFIDENT = 0.85
RELAY_BOSS_GAIN_SCALE = 0.15
RELAY_BOSS_GAIN_CAP = 300.0
JOURNEY_REVIEW_MIN_GAP = 250.0
RECRUIT_HARD_CLEAR_MIN_GAP = 0.015
RECRUIT_NORMAL_SPEED_MIN_GAP = 1.5


def random_pools(book, roster, attrs, *, roles=None):
    pools = {}
    owned = book.owned()
    if not owned:
        return pools
    for name in sorted((owned | book.attrs.keys()) - book.mark_excluded - roster.keys()):
        record = book.roster.get(name, {})
        attr = book.attrs.get(name) or record.get("attr")
        role = abilities.official_role(name)
        key = role if roles is not None else attr
        if key in (roles if roles is not None else attrs):
            pools.setdefault(key, []).append(name)
    return pools


def mark_options(flow, options, *, by_role=False):
    book = flow.chars
    pools = random_pools(book, flow.run_units, options, roles=options if by_role else None)
    offers = {}
    for group in pools.values():
        for name in group:
            record = book.roster.get(name, {})
            offers[name] = (book.attrs.get(name) or record.get("attr"),
                            abilities.official_role(name) or record.get("role"))
    return pools, offers


def reward_hud(flow):
    return flow.hud | getattr(flow, "reward_counts", {})


def offline_relics(flow, members):
    """Keep identifiable, unspent relics and use zero for an unreadable coin count."""
    hud = reward_hud(flow)
    observer = flow.relics
    book = getattr(observer, "book", None)
    catalog = relics.catalog()["items"]
    used = getattr(observer, "used", None) or ()
    items = Counter()
    for row in getattr(book, "entries", ()):
        item, quantity = row.get("id"), row.get("quantity")
        if item in catalog and item not in used and type(quantity) is int and quantity > 0:
            items[item] += quantity
    total, coins = hud.get("relics"), hud.get("coins")
    if type(total) is int and total < sum(items.values()):
        items.clear()
    return dict(items=dict(items), members=members, coins=coins if type(coins) is int and coins >= 0 else 0)


def route(flow, *, opening=False):
    if not policy.MODEL_PATH.is_file():
        return None
    roster = {} if opening else flow.run_units
    hud = reward_hud(flow)
    if not opening and (not roster or flow.run_unnamed or flow.unknown_joins
                        or hud.get("chars") != len(roster)):
        return None
    owned = flow.chars.owned()
    if not owned:
        return None
    data = policy.model()
    current_area = max(1, flow.area)
    bosses = {}
    for i, boss_area in enumerate((3, 5)):
        if i >= len(flow.bosses) or not flow.bosses[i]:
            continue
        name = flow.bosses[i]
        learned = getattr(flow, "scout_learning", {}).get(i, name)
        task = data["bosses"].get(f"{boss_area}/{learned}", data["bosses"].get(f"{boss_area}/{name}"))
        raw = flow.counters.get(name)
        if task is None and not raw:
            continue
        teams = 1 if opening else (flow.teams_mid if boss_area == 3 else flow.teams_final)
        visits = FINAL_BOSS_AREA_WEIGHT.get(current_area, 1.0) if boss_area == 5 else 1.0
        bosses[boss_area] = policy.Encounter(boss_area, "boss", task, name, flow._tag_guide(raw), teams, visits=visits)
    encounters = policy.horizon(current_area, flow.col, flow.plan, flow.area_map, bosses, flow.tier.extreme)
    if not encounters:
        return None
    book = getattr(flow.relics, "book", None)
    items = Counter()
    if book:
        for entry in book.entries:
            if entry["id"] and entry["id"] not in getattr(flow.relics, "used", ()):
                items[entry["id"]] += entry["quantity"]
    bag = policy.Bag(tuple(sorted(items.items())), tuple(sorted(book.points.items())) if book else (),
                     frozenset(book.exact) if book else frozenset(), hud.get("coins") or 0)
    predicted_normal = flow.moves.count("normal") + sum(e.visits for e in encounters if e.kind == "normal")
    predicted_ex = flow.moves.count("extreme") + sum(e.visits for e in encounters if e.kind == "extreme")
    potential = score.score_if_cleared(len(roster) or 3, hud.get("relics") or 0,
                                       predicted_normal, predicted_ex)
    current_shop = flow.area_map and flow.plan and any(
        flow.area_map.rows.get(col, {}).get(row) == "shop" for col, row in flow.plan.path if col > flow.col
    )
    rules = getattr(flow, "reroll", {})
    banned = rules.get("no_shop_areas", ()) if getattr(flow.tier, "reroll", False) or rules.get("no_shop_always") else ()
    later_shop = any(zone not in banned for zone in range(current_area + 1, 6))
    possible_shop = flow.shop_buy and (later_shop or (current_area not in banned and
                                       (current_shop or not (flow.area_map and flow.area_map.complete))))
    return roster, encounters, bag, potential, bool(possible_shop)


def value(flow, offers, *, opening=False, forecast=None):
    if forecast is None:
        forecast = route(flow, opening=opening)
    if forecast is None:
        return None
    roster, encounters, bag, potential, possible_shop = forecast
    owned = flow.chars.owned()
    units = {
        name: recruit.unit(flow.chars, owned, None, name, role, attr,
                           abilities=flow._tag_profile(name, {}, include_relics=False))
        for name, (attr, role) in (roster | offers).items() if name
    }
    if not all(strategy.has_abilities(u) for u in units.values()):
        return None
    return policy.Value(units, roster, encounters, bag, score_if_clear=potential, has_shop=bool(possible_shop))


def _horizon_details(encounters):
    return [dict(area=e.area, kind=e.kind, quest=e.quest, visits=e.visits, teams=e.teams) for e in encounters]


def _later_relic_opportunity(flow, encounters, has_shop):
    area = getattr(flow, "area", 5)
    if any(e.area > area for e in encounters):
        return True
    plan, area_map = getattr(flow, "plan", None), getattr(flow, "area_map", None)
    if not (plan and area_map and area_map.complete):
        return has_shop or any(e.kind != "boss" for e in encounters)

    reward_ahead = False
    for col, row in plan.path:
        if col <= flow.col:
            continue
        kind = area_map.rows.get(col, {}).get(row)
        if reward_ahead and kind in ("normal", "extreme", "boss"):
            return True
        if kind in (None, "relic", "event", "extreme") or (kind == "shop" and has_shop):
            reward_ahead = True
    return False


def _later_mark_opportunity(flow, encounters):
    encounters = tuple(encounters or ())
    area = getattr(flow, "area", None)
    if area is None or area < 5 or any(e.area > area for e in encounters):
        return True

    col = getattr(flow, "col", None)
    plan, area_map = getattr(flow, "plan", None), getattr(flow, "area_map", None)
    if col is not None and plan and getattr(area_map, "complete", False):
        mark_ahead = False
        for tile, row in plan.path:
            if tile <= col:
                continue
            kind = area_map.rows.get(tile, {}).get(row)
            if mark_ahead and kind in ("normal", "extreme", "boss"):
                return True
            if kind in ("mark", None):
                mark_ahead = True
        return False

    if encounters:
        return any(e.kind in ("normal", "extreme") for e in encounters)
    return getattr(flow, "battle_kind", None) != "boss" and (col is None or col < policy.AREA_TILES[-1])


def mark_thinning_values(flow, names, offers, *, encounters=None):
    """Estimate the value of removing each recruit from a later attribute draw."""
    if not _later_mark_opportunity(flow, encounters):
        return {}
    book = getattr(flow, "chars", None)
    roster = getattr(flow, "run_units", None)
    tag_profile = getattr(flow, "_tag_profile", None)
    owned = getattr(book, "owned", None)
    if roster is None or not callable(tag_profile) or not callable(owned) or not owned():
        return {}

    pools = random_pools(book, roster, strategy.MARK_ORDER)
    draws = policy.MARK_DRAWS
    drawable = [attr for attr in strategy.MARK_ORDER if len(pools.get(attr, ())) >= draws]
    ranked = drawable or [attr for attr in strategy.MARK_ORDER if len(pools.get(attr, ())) >= 2]

    scores = {}
    means = {}
    for attr, pool in pools.items():
        if len(pool) < 2:
            continue
        for name in pool:
            unit = strategy.Unit(name, None, attr, abilities=tag_profile(name, {}, include_relics=False))
            d1, d3, aoe, heal, ptank, mtank = (
                strategy.ability_score(unit, tag)
                for tag in ("d1", "d3", "opening_aoe", "heal", "ptank", "mtank")
            )
            support = max(strategy.ability_score(unit, tag) for tag in ("support", "pbuff", "mbuff", "pbreak", "mbreak"))
            scores[name] = max(d1, d3) + .5 * aoe + .35 * support + .35 * heal + .25 * max(ptank, mtank)
        means[attr] = sum(scores[name] for name in pool) / len(pool)

    ranked.sort(key=means.__getitem__, reverse=True)
    count = len(ranked)
    shown = min(3, count)
    probabilities = {
        attr: comb(count - rank, shown - 1) / comb(count, shown)
        for rank, attr in enumerate(ranked, 1)
    }

    values = {}
    for name in names:
        attr = offers[name][0]
        pool = pools.get(attr, ())
        size = len(pool)
        mean = means.get(attr, 0.0)
        unit_score = scores.get(name, 0.0)
        probability = probabilities.get(attr, 0.0)
        delta = (mean - unit_score) / (size - 1) if size >= 2 and name in pool else 0.0
        gain = probability * max(0, min(draws, size - 1)) * max(0.0, delta)
        values[name] = dict(attr=attr, pool_size=size, pool_mean=mean, unit_score=unit_score,
                            pick_prob=probability, raw_delta=delta, gain=gain)
    return values


def _mark_thinning_tiebreak(flow, names, offers, candidates, encounters):
    values = mark_thinning_values(flow, (names[i] for i in candidates), offers, encounters=encounters)
    if not values:
        return candidates, values
    gains = [round(values[names[i]]["gain"], 6) for i in candidates]
    if not any(gains):
        gains = [round(max(0.0, values[names[i]]["raw_delta"]), 6) for i in candidates]
    highest = max(gains)
    return [i for i, gain in zip(candidates, gains) if gain == highest], values


def _opening_units(flow, options):
    book = flow.chars
    return [strategy.Unit(i, abilities.official_role(name), book.attrs.get(name), name=name,
                          func=book.role_as(name), tags=book.tags(name), atk=book.atk(name),
                          aid=book.aid(name), hit=book.hit(name), pos=book.pos(name),
                          unlisted=book.owns(name) is False) for i, name in enumerate(options)]


def _opening_choices(flow, options, fallback):
    native = tuple(sorted(fallback or ()))
    if len(native) != 3 or any(not 0 <= i < len(options) for i in native):
        return []
    named = {name: i for i, name in reversed(list(enumerate(options))) if name}
    named.update((options[i], i) for i in native if options[i])
    groups = list(combinations(sorted(named.values()), 3))
    units = _opening_units(flow, options)
    road = {"road_opening": True, "targets": "multi"}

    def rank(group):
        team = [units[i] for i in group]
        return strategy.team_score(team, "fast", tweak=road, targets="multi")

    native_set = set(native)
    neighbors = [group for group in groups if group != native and len(native_set.intersection(group)) >= 2]
    initial = [native] if native in groups else []
    if len(neighbors) + len(initial) >= OPENING_CANDIDATE_CAP:
        ordered = [*initial, *sorted(neighbors, key=rank, reverse=True)]
    else:
        local = {native, *neighbors}
        wider = sorted((group for group in groups if group not in local), key=rank, reverse=True)
        # Give each available element one strong team before filling with the best road scores.
        same_attr = {}
        for group in wider:
            attr = units[group[0]].attr
            if attr and all(units[i].attr == attr for i in group):
                same_attr.setdefault(attr, group)
        ordered = [*initial, *neighbors, *same_attr.values(), *wider]
    return [(group, [tuple(options[i] for i in group)])
            for group in list(dict.fromkeys(ordered))[:OPENING_CANDIDATE_CAP]]


def _opening_boss_match(team, guide):
    coverage = {}
    roles = dict.fromkeys([*(guide.get("always") or ()), *(guide.get("need") or ())])
    healers = sum(strategy.can_heal(u) for u in team)
    for role in roles:
        if role == "heal":
            coverage[role] = healers >= max(1, guide.get("heal_min") or guide.get("heals") or 1)
        elif role == "tank":
            coverage[role] = strategy.front_guard(team, guide) is not None
        else:
            coverage[role] = any(u.kind == role for u in team)
    for tag in guide.get("want") or ():
        coverage[f"tag:{tag}"] = any(strategy.matches_guide(u, frozenset({tag})) for u in team)
    if guide.get("need_hit") == "aoe" or guide.get("targets") == "multi":
        coverage["aoe"] = any(strategy.deals_aoe(u) for u in team)
    sides = guide.get("sides") or (guide.get("side"),)
    lanes = set(sides).intersection(strategy.SIDES)
    if lanes:
        coverage["damage:" + "/".join(sorted(lanes))] = any(
            strategy.has_damage(u) and lanes.intersection(strategy.damage_sides(u, guide)) for u in team)
    if guide.get("hits") or guide.get("tough_all") or (guide.get("tag_weights") or {}).get("shield", 1) > 1:
        hit_kind = (guide.get("hits") or {}).get("type")
        pressure = {"phys": "patkdown", "magic": "matkdown"}.get(hit_kind)
        protection = ("shield", pressure) if pressure else ("shield",)
        coverage["protection"] = (strategy.front_guard(team, guide) is not None
                                  or any(strategy.ability_score(u, tag) > 0 for u in team for tag in protection))
    return coverage


def _review_opening(flow, options, result):
    if result is None:
        return None
    pick, details = result
    rows = details.get("decisions", ())
    if not rows:
        return result
    scouts = [(area, name, flow._tag_guide(flow.counters[name]))
              for area, name in zip((3, 5), flow.bosses) if name in flow.counters]
    units = _opening_units(flow, options) if scouts else []
    # Keep coverage dominant. Differentiate equally covered trios with the
    # existing hard-fight ability scorer, normalized within each visible boss.
    future = details.get("opening_future", {})
    n = future.get("original_count",len(rows))
    strengths = {}
    raw = {}
    for area, boss, guide in scouts:
        scores = [strategy.team_score([units[i] for i in r["option"]], "boss",
                  tweak=guide, side=guide.get("side"), targets=guide.get("targets"))
                  for r in rows]
        raw[area]=scores
        peak = max(scores[:n])
        strengths[area] = [min(1.,max(0., 1. - (peak - s) / max(50., abs(peak) * .5))) for s in scores]
    ranked = []
    for index, row in enumerate(rows):
        team = [units[i] for i in row["option"]] if scouts else []
        matches = []
        for area, boss, guide in scouts:
            coverage = _opening_boss_match(team, guide)
            matched = [need for need, covered in coverage.items() if covered]
            fit = strengths[area][index]
            bonus = OPENING_BOSS_CAP * len(matched) / len(coverage) * (.65 + .35 * fit) if coverage else 0.
            matches.append(dict(area=area, boss=boss, fit=fit, needs=list(coverage), matched=matched, bonus=bonus))
            if future.get('collect_strengths'):
                matches[-1]['raw'] = raw[area][index]
        boss_bonus = sum(boss["bonus"] for boss in matches)
        ranked.append(dict(row, points=row["points"] + boss_bonus, model_points=row["points"],
                           boss_bonus=boss_bonus, boss_matches=matches))
    best = max(ranked[:n], key=lambda r:(r["points"],tuple(r["option"])==tuple(pick)))
    if future.get("original_count"):
        ranked = [dict(r,opening_points=r["points"]) for r in ranked]
    if future.get("status")=="complete" and tuple(best["option"])==tuple(future["baseline"]):
        chosen = tuple(future["selected"])
        best = next(r for r in ranked if tuple(r["option"])==chosen)
    return best["option"], dict(details, decisions=ranked, opening_review=dict(
        model_pick=pick, boss_cap=OPENING_BOSS_CAP, total_cap=2 * OPENING_BOSS_CAP))


def _battle_estimates(row):
    estimates = {b["quest"]: b for b in row.get("battles", ())}
    estimates.update((b["quest"], b) for b in row.get("boss_estimates", ()))
    return estimates


def _boss_reward_modes(encounters, rows):
    estimates = [_battle_estimates(row) for row in rows]
    modes = []
    for e in encounters:
        if e.kind != "boss" or e.teams <= 1:
            continue
        win = max((b[e.quest]["win"] for b in estimates if e.quest in b), default=None)
        mode = "single_team" if win is not None and win >= SINGLE_TEAM_BOSS_CONFIDENT else "relay"
        modes.append(dict(area=e.area, quest=e.quest, max_single_team_win=win, mode=mode))
    return modes


def _scaled_relay_gain(raw_gain):
    return min(RELAY_BOSS_GAIN_CAP, max(0.0, float(raw_gain)) * RELAY_BOSS_GAIN_SCALE)


def _boss_mode_details(modes, *, projected):
    if not modes:
        return {}
    return {"boss_reward_modes": [dict(b, mode="relay_unavailable")
                                  if b["mode"] == "relay" and not projected else b for b in modes]}


def resolve_route_reward(flow, decision, options, *, result=None, offers=None, pools=None, fallback=None):
    if decision == "opening":
        return _review_opening(flow, options, result)
    forecast = route(flow)
    if forecast is None:
        return result
    roster, encounters, bag, potential, has_shop = forecast
    rows = result[1].get("decisions", ()) if result is not None else ()
    modes = _boss_reward_modes(encounters, rows)
    if decision in ("mark", "role_mark") and result is not None and result[1].get("timed_out"):
        pick, details = result
        for boss in modes:
            if boss["mode"] == "relay":
                boss["mode"] = "relay_skipped_timeout"
        if modes and rows:
            details = dict(details, decisions=[dict(row, relay_boss_gain=0.) for row in rows])
        return pick, dict(details, reward_horizon=_horizon_details(encounters),
                          **_boss_mode_details(modes, projected=False))
    relay_quests = {b["quest"] for b in modes if b["mode"] == "relay"}
    remaining = [e for e in encounters if e.quest in relay_quests] if result is not None else encounters
    progress_possible = False
    if decision == "relic":
        progress_possible = _later_relic_opportunity(flow, encounters, has_shop)
        if rows and all("battles" in row for row in rows):
            covered = set.intersection(*({b["quest"] for b in row["battles"]} for row in rows))
            remaining = [e for e in encounters if e.quest in relay_quests or (e.teams == 1 and e.quest not in covered)]
    projected = None
    if remaining and (decision == "relic" or offers):
        journey = value(flow, offers or {}, forecast=(roster, remaining, bag, potential, has_shop))
        if journey:
            if decision == "relic":
                projected = policy.pick_relic(journey, options, fallback, progress_possible=progress_possible)
            else:
                draw_count = policy.ROLE_MARK_DRAWS if decision == "role_mark" else policy.MARK_DRAWS
                projected = policy.pick_mark(journey, options, pools, draw_count=draw_count, fallback=fallback)

    if result is None:
        if projected is None:
            return None
        pick, details = projected
    else:
        pick, details = result
        if decision == "relic" and rows:
            if has_shop:
                from .relic_shop import reprice
                details = reprice(flow, bag, encounters, details)
            pick, details = _rescore_model_relics(bag, options, pick, details, projected,
                                                  progress_possible, encounters, remaining, has_shop=has_shop)
        elif modes and rows:
            relay = projected[1] if projected is not None else {}
            ranked = []
            for row in rows:
                raw_gain = relay["pools"][options[row["option"]]]["battle_gain"] if relay else 0.
                gain = _scaled_relay_gain(raw_gain)
                ranked.append(dict(row, points=row["points"] + gain, model_points=row["points"], relay_boss_gain=gain))
            best = max(ranked, key=lambda row: (row["points"], row["option"] == pick))
            details = dict(details, decisions=ranked)
            if relay:
                details["relay_reward"] = dict(model_pick=pick, **relay)
            pick = best["option"]
    return pick, dict(details, reward_horizon=_horizon_details(encounters),
                      **_boss_mode_details(modes, projected=projected is not None))


def _rescore_model_relics(bag, options, pick, details, projected, progress_possible, encounters, remaining,
                         *, has_shop=False):
    relay = projected[1] if projected is not None else None
    baseline = details.get("relic_baseline_points")
    ranked = []
    for row in details["decisions"]:
        i = row["option"]
        series, stars, item = options[i]
        after = bag.add(series, stars, item)
        unlocks = bag.next_unlock(after, series)
        progress, unlock_value = bag.set_gains(after, series)
        outlook = policy.tier_outlook(bag, after, series, encounters, has_shop) if progress_possible else 0.
        progress = progress + outlook if progress_possible else 0.
        supplemental = relay["offers"][i] if relay is not None else {}
        relay_gain = _scaled_relay_gain(supplemental.get("battle_gain", 0.))
        estimates = _battle_estimates(row)
        route_battles = [
            dict(area=e.area, kind=e.kind, quest=e.quest, visits=e.visits, teams=1,
                 win=estimates[e.quest]["win"], seconds=estimates[e.quest]["seconds"])
            for e in encounters if e.quest in estimates
        ]
        supplements = supplemental.get("route_battles")
        if supplements is None:
            supplements = [dict(b, seconds=b.get("relay_seconds", b["seconds"]))
                           for b in supplemental.get("battles", ())]
        route_battles.extend(
            dict(area=e.area, kind=e.kind, quest=e.quest, visits=e.visits, teams=e.teams,
                 win=b["win"], seconds=b["seconds"])
            for e, b in zip(remaining, supplements) if e.quest not in estimates
        )
        battle_gain = max(0., row["points"] - baseline) + relay_gain if baseline is not None else None
        bonus = policy.relic_unlock_shortfall(unlock_value, battle_gain) if battle_gain is not None else 0.
        utility_bonus = policy.relic_utility_bonus(bag, item, has_shop=has_shop,
                                                   encounters=encounters, battles=route_battles)
        ranked.append(dict(row, points=row["points"] + relay_gain + bonus + progress + utility_bonus,
                           model_points=row["points"], utility_bonus=utility_bonus,
                           relay_boss_gain=relay_gain, unlocks=unlocks, set_unlock_value=unlock_value,
                           battle_gain=battle_gain, set_progress=progress, tier_outlook=outlook, set_unlock_bonus=bonus,
                           id=item, series=series, route_battles=route_battles))

    best = policy.rank_relic_offers(ranked, pick)
    details = dict(details, decisions=ranked, relic_model_pick=pick,
                   relic_same_effect=_relic_same_effect(ranked, bag))
    if relay is not None:
        details["relay_reward"] = dict(model_pick=pick, **relay)
    return best, details


def _relic_same_effect(offers, bag):
    """Record ordinary variants with the same effect family for paired review."""
    catalog = relics.catalog()["items"]
    groups = {}
    owned_points = dict(bag.points)
    for offer in offers:
        item = str(offer["id"])
        if item not in catalog or not 10000 < int(item) < 40000:
            continue
        family = int(item) % 10000
        groups.setdefault((offer["series"], family), []).append(offer)
    return [
        dict(series=series, family=family,
             before=owned_points.get(series, 0) if series in bag.exact else None,
             offers=[dict(id=o["id"], points=catalog[str(o["id"])]["points"],
                          effect=catalog[str(o["id"])]["effect"], unlocks=o["unlocks"],
                          route_clear=o.get("route_clear"), boss_clear=o.get("boss_clear"),
                          model_points=o["model_points"]) for o in rows])
        for (series, family), rows in groups.items() if len({str(o["id"]) for o in rows}) > 1
    ]


def resolve_recruit(flow, names, offers, preferred, result):
    forecast = route(flow)
    if forecast is None:
        return review_recruit(flow, names, offers, preferred, result)
    roster, encounters, bag, potential, has_shop = forecast
    pick, details = result
    rows = details.get("decisions", ())
    modes = _boss_reward_modes(encounters, rows)
    relay_quests = {b["quest"] for b in modes if b["mode"] == "relay"}
    relay = [e for e in encounters if e.quest in relay_quests]
    relay_projected = False
    if relay and rows:
        candidates = {names[row["option"]]: offers[names[row["option"]]] for row in rows}
        journey = value(flow, candidates, forecast=(roster, relay, bag, potential, has_shop))
        if journey:
            baseline, estimates = journey.additions(candidates, preferred)
            if estimates.keys() == candidates.keys():
                relay_projected = True
                before = sum(row["points"] for row in baseline)
                ranked = []
                for row in rows:
                    name = names[row["option"]]
                    battles = estimates[name]["battles"]
                    gain = _scaled_relay_gain(sum(battle["points"] for battle in battles) - before)
                    ranked.append(dict(row, points=row["points"] + gain, model_points=row["points"],
                                       relay_boss_gain=gain, relay_battles=battles))
                best = max(ranked, key=lambda row: (row["points"], row["option"] == pick))
                details = dict(details, decisions=ranked, recruit_relay=dict(model_pick=pick, baseline=baseline))
                pick = best["option"]
    if modes and not relay_projected and rows:
        details = dict(details, decisions=[dict(row, relay_boss_gain=0.) for row in rows])
    details = dict(details, recruit_horizon=_horizon_details(encounters),
                   **_boss_mode_details(modes, projected=relay_projected))
    non_boss = [e for e in encounters if e.kind != "boss"]
    review_forecast = (roster, non_boss, bag, potential, has_shop)
    return review_recruit(flow, names, offers, preferred, (pick, details),
                          forecast=review_forecast, encounters=encounters)


def _review_non_boss_score(estimate):
    battles = estimate.get("battles")
    if isinstance(battles, list):
        return sum(battle["points"] for battle in battles if battle.get("kind") != "boss")
    return float(estimate["gain"])


def _fielded_l1l2_review(flow, names, candidates, rows, details, encounters):
    if details.get("source") != "l1l2" or not all(rows[i].get("battles") for i in candidates):
        return None
    unit_id = getattr(getattr(getattr(flow, "advisor", None), "inputs", None), "unit_id", None)
    if not callable(unit_id):
        return None

    by_quest = {i: {str(b["quest"]): b for b in rows[i]["battles"] if "quest" in b} for i in candidates}
    quest_context = {str(e.quest): (e.kind, e.visits) for e in encounters or () if e.quest is not None}
    kinds = {"1": "normal", "2": "extreme", "3": "boss"}
    fielded = {}
    for i, battles in by_quest.items():
        uid = str(unit_preload.resolve(flow.advisor.inputs, names[i], unit_preload.releases()))
        fielded[i] = set()
        for quest, battle in battles.items():
            if quest not in quest_context and len(quest) == 9 and quest.startswith("770"):
                quest_context[quest] = (kinds.get(quest[4]), 1.0)
            if quest in quest_context and any(str(unit) == uid for unit, _ in battle["team"]):
                fielded[i].add(quest_context[quest][0])

    common_quests = set.intersection(*(set(battles) for battles in by_quest.values()))
    hard_kinds = {"extreme", "boss"}
    hard_weights = {q: visits for q, (kind, visits) in quest_context.items()
                    if q in common_quests and kind in hard_kinds}
    normal_weights = {q: min(by_quest[i][q]["win"] for i in candidates) * visits
                      for q, (kind, visits) in quest_context.items() if q in common_quests and kind == "normal"}
    hard_visits = sum(hard_weights.values())
    hard_clear = {i: sum(by_quest[i][q]["win"] * w for q, w in hard_weights.items()) / hard_visits
                  for i in candidates} if hard_visits else {}
    # A slow fight counts only for the expected wins shared by every candidate.
    normal_seconds = {i: sum(by_quest[i][q]["seconds"] * w for q, w in normal_weights.items())
                      for i in candidates} if normal_weights else {}

    # An unfielded recruit cannot claim the performance of an existing lineup.
    # Compare actual deployments before ownership or mark-pool thinning.
    chosen = None
    safe = candidates
    if hard_clear:
        best, second, *_ = sorted(candidates, key=hard_clear.__getitem__, reverse=True)
        # Round differences so float noise does not move a result across the threshold.
        if (fielded[best] & hard_kinds
                and round(hard_clear[best] - hard_clear[second], 12) >= RECRUIT_HARD_CLEAR_MIN_GAP):
            chosen, reason = best, "l1l2_hard_clear"
        safe = [i for i in candidates
                if round(hard_clear[best] - hard_clear[i], 12) <= RECRUIT_HARD_CLEAR_MIN_GAP]
    if chosen is None and normal_seconds and len(safe) >= 2:
        fastest, second, *_ = sorted(safe, key=normal_seconds.__getitem__)
        if ("normal" in fielded[fastest]
                and round(normal_seconds[second] - normal_seconds[fastest], 12) >= RECRUIT_NORMAL_SPEED_MIN_GAP):
            chosen, reason = fastest, "l1l2_normal_speed"
    if chosen is None and hard_weights and not any(rows[i].get("relay_battles") for i in candidates):
        deployed = [i for i in safe if fielded[i] & hard_kinds and all(
            by_quest[i][q]["win"] >= by_quest[candidates[0]][q]["win"] - .005 for q in common_quests)]
        if deployed and not fielded[candidates[0]] and all(
                rows[i]["points"] <= rows[candidates[0]]["points"] for i in candidates):
            best = max(deployed, key=lambda i: rows[i]["points"])
            if rows[candidates[0]]["points"] - rows[best]["points"] <= 20:
                chosen, reason = best, "fielded_close"
    if chosen is None:
        return None

    diag = {names[i]: dict(fielded_hard=bool(fielded[i] & hard_kinds), fielded_normal="normal" in fielded[i],
                           hard_clear=hard_clear.get(i), normal_seconds=normal_seconds.get(i)) for i in candidates}
    return chosen, reason, diag


def review_recruit(flow, names, offers, preferred, result, *, forecast=None, encounters=None):
    pick, details = result
    rows = {row["option"]: row for row in details.get("decisions", ())}
    if pick not in rows:
        return result

    top = rows[pick]
    candidates = sorted(i for i, row in rows.items() if row["points"] == top["points"])
    trigger = "tied"
    if len(candidates) < 2:
        if len(rows) < 2 or details.get("source") != "l1l2" or not top.get("battles"):
            return result
        unit_id = getattr(getattr(getattr(flow, "advisor", None), "inputs", None), "unit_id", None)
        if not callable(unit_id):
            return result
        uid = str(unit_preload.resolve(flow.advisor.inputs, names[pick], unit_preload.releases()))
        if any(str(unit) == uid for battle in top["battles"] for unit, _ in battle["team"]):
            return result
        # A roster-dependent search can discover an existing team and credit it to a benched recruit.
        candidates = [pick, *(i for i in sorted(rows) if i != pick)]
        trigger = "not_fielded"

    if encounters is None and forecast is not None:
        encounters = forecast[1]
    if reviewed := _fielded_l1l2_review(flow, names, candidates, rows, details, encounters):
        chosen, reason, diag = reviewed
        review = dict(model_pick=pick, trigger=trigger, candidates=candidates, reason=reason, l1l2_review=diag)
        return chosen, dict(details, recruit_review=review)

    shortlist = {names[i]: offers[names[i]] for i in candidates}
    journey = value(flow, shortlist) if forecast is None else (
        value(flow, shortlist, forecast=forecast) if forecast[1] else None)
    estimates = journey.additions(shortlist, preferred)[1] if journey else {}
    best = candidates
    if len(candidates) >= 2 and estimates.keys() == shortlist.keys():
        review_scores = {i: _review_non_boss_score(estimates[names[i]]) for i in candidates}
        top_index, second_index, *_ = sorted(candidates, key=review_scores.__getitem__, reverse=True)
        if review_scores[top_index] - review_scores[second_index] >= JOURNEY_REVIEW_MIN_GAP:
            best = [top_index]

    ownership = {names[i]: flow.chars.owns(names[i]) for i in candidates}
    owned = [i for i in best if ownership[names[i]] is True]
    pool = owned or best
    chosen = pick if pick in pool else pool[0]
    thinning = {}
    if len(best) == 1:
        reason = "journey"
    elif len(pool) == 1:
        reason = "owned"
    else:
        thinned, thinning = _mark_thinning_tiebreak(flow, names, offers, pool, encounters)
        if len(thinned) < len(pool):
            chosen, reason = thinned[0], "mark_thinning"
        elif pick in pool:
            reason = "model_priority"
        else:
            reason = "owned" if pick in best else "fallback"
    review = dict(model_pick=pick, trigger=trigger, candidates=candidates, reason=reason,
                  ownership=ownership, estimates=estimates)
    if thinning:
        review["mark_thinning"] = thinning
    return chosen, dict(details, recruit_review=review)


def pick_recruit(flow, journey, names, offers, preferred):
    result = policy.pick_recruit(journey, names, preferred)
    if result is None:
        return None

    pick, details = result
    estimates = details["offers"]
    highest = estimates[names[pick]]["gain"]
    candidates = [i for i, name in enumerate(names) if name in estimates and estimates[name]["gain"] == highest]
    if len(candidates) < 2:
        return result
    thinned, thinning = _mark_thinning_tiebreak(flow, names, offers, candidates, journey.encounters)
    if len(thinned) == len(candidates):
        return result
    return thinned[0], dict(details, recruit_review=dict(model_pick=pick, trigger="tied", candidates=candidates,
                                                       reason="mark_thinning", mark_thinning=thinning))


def reward(flow, decision, options, *, fallback=None, pools=None, preferred=()):
    opening = decision == "opening"
    forecast = route(flow, opening=opening)
    if forecast is None:
        return None
    roster, encounters, bag, potential, has_shop = forecast
    base = tuple(roster)
    choices = []
    excluded_draws = {}
    if decision in ("mark", "role_mark"):
        pool_names = {unit for key in options for unit in pools.get(key, ())} - roster.keys()
        _, excluded_draws = flow.combined_policy.reward_labels(flow.advisor, flow.chars.owns, pool_names)
    if opening:
        choices = _opening_choices(flow, options, fallback)
        baseline = 0  # _opening_choices puts the legal native group first.
    elif decision == "relic":
        catalog = relics.catalog()["items"]
        if not base or any(type(item) not in (int, str) or str(item) not in catalog for item in options):
            return None
        relic_items = [int(item) for item in options]
        reference = flow.combined_policy.reference.get("relics")
        cn_relics = getattr(getattr(flow.advisor, "inputs", None), "cn", {}).get("relics")
        if any((reference is not None and item not in reference and str(item) not in reference)
               or (cn_relics is not None and cn_relics.get(item) !=
                   (catalog[str(item)]["series"], catalog[str(item)]["points"])) for item in relic_items):
            return None
        choices = [(i, [base]) for i in range(len(options))]
        baseline = None
    else:
        baseline = None
        for i, name in enumerate(options):
            if decision == "recruit":
                # Preserve screen indices when an unread card is skipped.
                additions = [(name,)] if name and name not in roster and options.count(name) == 1 else []
            else:
                draw_count = policy.ROLE_MARK_DRAWS if decision == "role_mark" else policy.MARK_DRAWS
                eligible = set(pools.get(name, ())) - roster.keys() - excluded_draws.keys()
                additions = policy.mark_drafts(eligible, draw_count=draw_count)
                if not additions:
                    return None
            if additions:
                choices.append((i, [base + tuple(draft) for draft in additions]))
    if not choices:
        return None
    lineup = max(1, min(len(r) for _, variants in choices for r in variants))
    supported = flow.combined_policy.reference["quests"]
    horizon = [e for e in encounters if str(e.quest) in supported]
    if lineup < 5:
        horizon = [e for e in horizon if e.kind == "normal"]
        if opening:
            horizon = horizon[:2]
    battles = []
    for e in horizon:
        points = policy.battle_points(e.kind)
        if e.kind == "boss":
            points += potential * (.3 if e.area == 3 else 1.)
        coin_rate = policy.GOLD_PER_SECOND if has_shop and e.kind != "boss" else 0.
        battles.append((e.quest, e.visits, points, coin_rate))
    if not battles:
        return None
    if not opening and flow._verified_relics() is None:
        return None
    state = flow.combined_policy.capture_reward(flow.advisor, flow.chars.owns, flow._mods(base, roster=base),
                                               decision, choices, baseline, base, preferred, bag, battles)
    if decision == "recruit":
        omitted = set(range(len(options))) - {i for i, _ in choices}
        excluded = omitted.union(state.get("excluded_options", ()))
        if excluded:
            state["excluded_options"] = sorted(excluded)
            if len(options) - len(excluded) < 2:
                state["l1_unavailable"] = "可核实的招募候选不足两人"
    if state.get("excluded_characters") and not state.get("l1_unavailable"):
        lineup = min(len(roster) for _, variants in state["options"] for roster in variants)
        if lineup < 5:
            horizon = [e for e in horizon if e.kind == "normal"]
            normal_quests = {e.quest for e in horizon}
            state["encounters"] = [row for row in battles if row[0] in normal_quests]
            if not horizon:
                state["l1_unavailable"] = "局部排除后不足五人，剩余路线没有普通战可评估"
    if decision in ("mark", "role_mark"):
        if excluded_draws:
            state["excluded_characters"].update(excluded_draws)
        state["review_upside"] = True
        state["relay_boss_quests"] = [e.quest for e in horizon if e.kind == "boss" and e.teams > 1]
    if decision == "relic":
        state.update(relic_items=relic_items, fallback=fallback)
        candidates = [catalog[str(item)] for item in relic_items]
        state["compare_relic_baseline"] = any(
            bag.next_unlock(bag.add(item["series"], item["points"]), item["series"])
            for item in candidates
        )
    state["coin_ceiling"] = max(0, policy.SHOP_CAP - state["gold"])
    state["gold_kinds"] = {e.quest: e.kind for e in horizon if has_shop and e.kind != "boss"}
    state["coin_rate"] = policy.COIN_RATE
    if opening and not state.get("l1_unavailable"):
        from . import opening_future
        try:
            original_count = len(state["options"])
            roles = opening_future.abilities_by_slot(flow, options)
            expand = opening_future.expand(flow, options, state, roles)
            rows = [dict(option=k, points=0.) for k,_ in expand["options"]]
            _, fit = _review_opening(flow, options, (fallback, dict(decisions=rows, opening_future=dict(original_count=original_count,collect_strengths=True))))
            bonus = {tuple(r["option"]): r["boss_bonus"] for r in fit["decisions"]}
            plan = opening_future.snapshot(flow,options,expand,encounters,bonus)
            if plan and not plan.get("skip"):
                plan.update(original_count=original_count,boss_cap=OPENING_BOSS_CAP,
                            matches=[(r['option'],r['boss_matches']) for r in fit['decisions']], roles=roles,
                            by_slot=[str(unit_preload.resolve(flow.advisor.inputs, n, unit_preload.releases())) for n in options])
                state = dict(expand, opening_plan=plan)
            else:
                state["opening_plan"] = plan
        except Exception as exc:
            state["opening_plan_error"] = type(exc).__name__
    return state
