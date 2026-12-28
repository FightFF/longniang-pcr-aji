"""Value opening picks and rewards on the remaining difficulty-five route."""

from collections import Counter
from dataclasses import dataclass, replace
from functools import lru_cache
from itertools import combinations
import json
from math import comb, exp, log1p
from random import Random

from . import abilities, recruit as rc, relic_combat, relics, score, strategy as st
from .paths import PROJECT_ROOT
from .plan import COIN_RATE, SHOP_CAP
from .economy import GOLD_PER_SECOND, victory_gold


MODEL_PATH = PROJECT_ROOT / "data/journey_forecast.json"
AREA_TILES = (5, 6, 6, 7, 7)
THRESHOLDS = (4, 9, 15)
RELIC_SET_POINT_VALUE = (st.SHOP_BASE["relic", 2] - st.SHOP_BASE["relic", 1]) / COIN_RATE
RELIC_CLEAR_WINDOW = .025
RELIC_TIE_CLEAR_WINDOW = .0025
RELIC_TIE_POINTS_FRACTION = .001
RELIC_CLOSE_SECONDS = 1.
# Relative effect priorities, scaled by the shop price of one extra series point.
SET_EFFECT_PRIORITY = {
    "削弱": (2., 3., 5.),  # Black flame, amplified damage over time, up to +500% damage.
    "加速": (2., 1., 4.),  # Action speed and TP gain, UB-based field, recurring full TP.
    "暴击": (1., 1.5, 3.),  # Crit damage, crit rate, recurring fixed hits.
    "强化": (1., 1., 1.),  # Attack fields starting at 20, 40 and 60 seconds.
    "守备": (1.5, 2.5, 2.),  # Damage reduction, HP-based fixed hits, HP-based damage field.
}
TIERS = {"normal": "road", "extreme": "hard", "boss": "boss"}
MARK_DRAWS = 3  # S-rank attribute mark. Verified from the following joined/HUD events.
ROLE_MARK_DRAWS = 2  # Guild Office choices, verified against joined/HUD events.
MARK_SAMPLES = 24


@lru_cache(maxsize=1)
def model():
    return json.loads(MODEL_PATH.read_bytes())


@dataclass(frozen=True)
class Encounter:
    area: int
    kind: str
    quest: int | None
    enemy: str | None = None
    guide: dict | None = None
    teams: int = 1
    visits: float = 1.


@dataclass(frozen=True)
class Bag:
    items: tuple = ()
    points: tuple = ()
    exact: frozenset = frozenset()
    gold: int = 0

    def mods(self, members):
        return relic_combat._effects(self.items, self.points, members, self.gold)

    def add(self, series, amount, item=None):
        items = Counter(dict(self.items))
        if item is not None:
            items[item] += 1
            amount = relics.catalog()["items"].get(str(item), {}).get("points", amount)
        points = Counter(dict(self.points))
        if series in self.exact:
            points[series] += amount
        return replace(self, items=tuple(sorted(items.items())), points=tuple(sorted(points.items())))

    def next_unlock(self, other, series):
        if series not in self.exact:
            return ()
        before, after = dict(self.points).get(series, 0), dict(other.points).get(series, 0)
        return tuple(step for step in THRESHOLDS if before < step <= after)

    def set_gains(self, other, series):
        """Estimate progress and newly unlocked effects in score units."""
        if series not in self.exact or series not in SET_EFFECT_PRIORITY:
            return 0., 0.
        before, after = dict(self.points).get(series, 0), dict(other.points).get(series, 0)
        progress, unlocked = 0., 0.
        for start, tier, weight in zip((0, *THRESHOLDS[:-1]), THRESHOLDS, SET_EFFECT_PRIORITY[series], strict=True):
            width = tier - start
            old = min(width, max(0, before - start)) / width
            new = min(width, max(0, after - start)) / width
            value = RELIC_SET_POINT_VALUE * weight
            if before < tier <= after:
                # The whole effect starts now, even when only one point was missing.
                # Both scoring paths subtract the modeled gain before topping up.
                unlocked += value
            else:
                progress += value * (new ** 2 - old ** 2)
        return progress, unlocked


@lru_cache(maxsize=16)
def _future_series(draws):
    # Scenario prior only. One of five series per slot, 1/2/3 stars as in shopplan.
    from .shopplan import STAR_P
    dist = [1.]
    for _ in range(draws):
        out = [0.] * (len(dist) + 3)
        for i, p in enumerate(dist):
            out[i] += .8 * p
            for n, rate in STAR_P.items():
                out[i + n] += .2 * rate * p
        dist = out
    return tuple(dist)


def tier_outlook(bag, after, series, encounters, has_shop):
    if series not in bag.exact or series not in SET_EFFECT_PRIORITY:
        return 0.
    old, new = dict(bag.points).get(series, 0), dict(after.points).get(series, 0)
    if new <= old or new >= 15:
        return 0.
    # Proxy for remaining opportunities, bounded even on long routes.
    draws = min(12, int(sum(e.visits for e in encounters if e.kind != "boss")) + 3 * bool(has_shop))
    dist = _future_series(draws)
    gain = sum(weight * sum(dist[tier-new:tier-old])
               for tier, weight in zip(THRESHOLDS, SET_EFFECT_PRIORITY[series])
               if tier >= 9 and new < tier)
    return min(RELIC_SET_POINT_VALUE, RELIC_SET_POINT_VALUE * gain / 2)


def relic_unlock_shortfall(unlock_value, battle_gain):
    return max(0., unlock_value - max(0., battle_gain))


def prefer_higher_relic(offers, pick):
    """Upgrade only the winning effect. Never infer a family from series alone."""
    catalog = relics.catalog()["items"]
    def variant(row):
        key = str(row.get("id"))
        meta = catalog.get(key)
        if not meta or not 10000 < int(key) < 40000 or meta["series"] != row.get("series"):
            return None
        return (meta["series"], int(key) % 10000), meta["stars"]

    original = next(row for row in offers if row["option"] == pick)
    selected = variant(original)
    if not selected:
        return pick
    family, stars = selected
    best = pick
    for row in offers:
        candidate = variant(row)
        if not candidate or candidate[0] != family or candidate[1] <= stars:
            continue
        # Speed and TP can shift UB timing. Preserve a clear advantage if observed.
        if family[0] == "加速":
            def wins(offer):
                return {b["quest"]: b["win"] for b in offer.get("route_battles", ())
                        if b["kind"] in ("extreme", "boss")}
            old, new = wins(original), wins(row)
            if any(new.get(q, -1.) < w - RELIC_CLEAR_WINDOW for q, w in old.items()):
                continue
        stars, best = candidate[1], row["option"]
    return best


def rank_relic_offers(offers, fallback):
    """Protect expected clears and overall value before using time to break ties."""
    def unlock_value(offer):
        return (bool(offer.get("unlocks")), offer.get("set_unlock_value", 0.))

    def value_rank(offer):
        return (offer["points"], unlock_value(offer), offer.get("relay_boss_gain", 0.),
                offer["option"] == fallback)

    by_option = {}
    for offer in offers:
        by_option[offer["option"]] = {
            (b["area"], b["kind"], b["quest"], b["teams"]): b for b in offer["route_battles"]
        }
    reference = next(iter(by_option.values()))
    common = {key: battle["visits"] for key, battle in reference.items()
              if all(key in rows for rows in by_option.values())}
    contenders = offers
    visits = sum(common.values())
    if visits:
        for offer in offers:
            rows = by_option[offer["option"]]
            offer["route_clear"] = sum(rows[key]["win"] * count for key, count in common.items()) / visits
        bosses = {key: count for key, count in common.items() if key[1] == "boss"}
        boss_visits = sum(bosses.values())
        if boss_visits:
            for offer in offers:
                rows = by_option[offer["option"]]
                offer["boss_clear"] = sum(rows[key]["win"] * count for key, count in bosses.items()) / boss_visits
            # 先保护整条路线的稳定性。首领上的小幅提升可能抵不过多场道中的损失。
            route_leader = max(offers, key=lambda offer: (offer["route_clear"], offer["boss_clear"]))
            route_rows = by_option[route_leader["option"]]
            contenders = [
                offer for offer in offers
                if route_leader["route_clear"] - offer["route_clear"] <= RELIC_CLEAR_WINDOW
                and all(route_rows[key]["win"] - by_option[offer["option"]][key]["win"] <= RELIC_CLEAR_WINDOW
                        for key in common if key not in bosses)
            ]
            boss_leader = max(contenders, key=lambda offer: offer["boss_clear"])
            boss_rows = by_option[boss_leader["option"]]
            contenders = [
                offer for offer in contenders
                if boss_leader["boss_clear"] - offer["boss_clear"] <= RELIC_CLEAR_WINDOW
                and all(boss_rows[key]["win"] - by_option[offer["option"]][key]["win"] <= RELIC_CLEAR_WINDOW
                        for key in bosses)
            ]
        safest = max(contenders, key=lambda offer: (offer["route_clear"], offer["points"]))
        safe_battles = by_option[safest["option"]]
        contenders = [
            offer for offer in contenders
            if safest["route_clear"] - offer["route_clear"] <= RELIC_CLEAR_WINDOW
            and all(safe_battles[key]["win"] - by_option[offer["option"]][key]["win"] <= RELIC_CLEAR_WINDOW
                    for key in common)
        ]
        # Use the same expected wins for every offer so losing a slow fight cannot improve its time.
        shared = {key: min(by_option[offer["option"]][key]["win"] for offer in contenders) * count
                  for key, count in common.items()}
        for offer in offers:
            rows = by_option[offer["option"]]
            times = Counter()
            for key, weight in shared.items():
                times[rows[key]["kind"]] += weight * rows[key]["seconds"]
            offer["route_seconds"] = sum(times.values())
            offer["route_seconds_by_kind"] = dict(times)
            # Final boss duration is diagnostic only. Keep its clear probability above.
            offer["tie_seconds"] = sum(weight * rows[key]["seconds"] for key, weight in shared.items()
                                       if key[:2] != (5, "boss"))
        leader = max(contenders, key=value_rank)
        leader_battles = by_option[leader["option"]]
        point_window = abs(leader["points"]) * RELIC_TIE_POINTS_FRACTION
        contenders = [
            offer for offer in contenders
            if leader["points"] - offer["points"] <= point_window
            and unlock_value(offer) >= unlock_value(leader)
            and leader.get("relay_boss_gain", 0.) - offer.get("relay_boss_gain", 0.) <= point_window
            and abs(offer["route_clear"] - leader["route_clear"]) <= RELIC_TIE_CLEAR_WINDOW
            and all(abs(leader_battles[key]["win"] - by_option[offer["option"]][key]["win"])
                    <= RELIC_TIE_CLEAR_WINDOW for key in common)
        ]
        fastest = min(offer["tie_seconds"] for offer in contenders)
        contenders = [offer for offer in contenders if offer["tie_seconds"] - fastest <= RELIC_CLOSE_SECONDS]
    pick = max(contenders, key=value_rank)["option"]
    upgraded = prefer_higher_relic(offers, pick)
    if upgraded != pick:
        next(row for row in offers if row["option"] == upgraded)["higher_star_over"] = pick
    return upgraded


def horizon(area, col, plan, area_map, bosses, extreme_route):
    """Keep the mapped suffix and use area counts from complete historical routes elsewhere."""
    data = model()
    extreme_representatives = data.get("extreme_representatives", {})
    encounters = []
    for zone in range(area, 6):
        mapped = None
        if zone == area and plan and area_map and area_map.complete:
            mapped = [area_map.rows.get(tile, {}).get(row) for tile, row in plan.path if tile > col]
        counts = Counter(mapped or ())
        remaining = len(mapped) if mapped is not None else max(0, AREA_TILES[zone-1] - (col if zone == area else 0))
        known = remaining - counts[None] if mapped is not None else 0
        for kind in ("normal", "extreme"):
            if kind == "extreme" and extreme_route == "avoid" and not mapped:
                continue
            inferred = data["visits"][str(zone)][kind] / AREA_TILES[zone-1]
            count = counts[kind] + max(0, remaining - known)*inferred
            if count > 0:
                quests = extreme_representatives.get(str(zone)) if kind == "extreme" else None
                if quests:
                    visits = count / len(quests)
                    encounters.extend(Encounter(zone, kind, quest, visits=visits) for quest in quests)
                else:
                    quest = data["representatives"][str(zone)].get(kind)
                    if quest is not None:
                        encounters.append(Encounter(zone, kind, quest, visits=count))
        if zone in (3, 5) and zone in bosses and (zone != area or remaining):
            encounters.append(bosses[zone])
    return encounters


def context(encounter, side=None):
    task = model()["quests"].get(str(encounter.quest), {})
    guide = dict(encounter.guide or {})
    if task:
        defs = dict(pdef=task[3], mdef=task[4])
        guide["stats"] = {**(guide.get("stats") or {}), **defs}
    if encounter.kind == "normal":
        guide["road_opening"] = True
    targets = guide.get("targets") or (("multi" if task and task[5] > 1 else "single") if task else
                                      ("single" if encounter.kind == "boss" else "multi"))
    profile = "fast" if encounter.kind == "normal" else "burst"
    return rc._TrialRow(1, side or guide.get("side"), targets, profile, guide, {})


def features(encounter, row, team, mods, *, historical=True):
    task = model()["quests"].get(str(encounter.quest))
    hp, p_atk, m_atk, p_def, m_def, slots, limit = task or (1, 0, 0, 0, 0, 1, 90)
    if not team:
        return ()
    units = [row.units[name] for name in team]
    weights = st.ability_tweak({**row.guide, "relic_mods": mods}, row.side, row.targets)
    front = min(units, key=lambda u: u.pos if u.pos is not None else float("inf"))
    hit = (row.guide.get("hits") or {}).get("type")
    _, team_value = row.evaluate(team)
    order = {"normal": 0, "extreme": 1, "boss": 2}
    return (
        len(units), encounter.area, order[encounter.kind], log1p(hp), log1p(max(p_atk, m_atk)),
        log1p((p_def+m_def)/2), slots, limit/90.0,
        st.ability_value(units, row.targets, weights), team_value/100.0,
        sum(st.ability_score(u, "d1" if row.targets == "single" else "d3") for u in units)/100,
        sum(st.ability_score(u, "opening_aoe") for u in units)/100,
        st.tank_score(front, hit)/100.0, sum(st.ability_score(u, "heal") for u in units)/100,
        log1p(mods.get("weak_tier", 0)), log1p(mods.get("guard_tier", 0)),
        log1p(mods.get("power_tier", 0)), log1p(mods.get("speed_tier", 0)),
        log1p(mods.get("crit_tier", 0)), max(0, mods.get("start_tp", 0))/1000.0, int(historical),
    )


def prediction(encounter, row, team, mods):
    vector = features(encounter, row, team, mods)
    if not vector:
        return 0., 90.
    coefficients = model()["heads"]
    standardized = [max(-4., min(4., (x-m)/s))
                    for x, m, s in zip(vector, coefficients["mean"], coefficients["scale"], strict=True)]
    logit = coefficients["win_bias"] + sum(x*w for x, w in zip(standardized, coefficients["win"], strict=True))
    eta = coefficients["time_bias"] + sum(x*w for x, w in zip(standardized, coefficients["time"], strict=True))
    limit = (model()["quests"].get(str(encounter.quest)) or [None]*6+[90])[6]
    return 1/(1+exp(-max(-12., min(12., logit)))), max(1., min(limit, eta))


def battle_points(kind, difficulty=5):
    rewards_character = kind in ("normal", "extreme")
    return score.score(1, 0, rewards_character, kind == "extreme",
                       kind == "normal", kind == "extreme", kind == "boss", difficulty)


def relic_utility_bonus(bag, item, *, has_shop, encounters, battles=None):
    """Value an offered relic's shop savings or protection against one loss."""
    item = str(item)
    if item == "40003" and has_shop:
        return .10 * min(SHOP_CAP, max(bag.gold, 4000)) / COIN_RATE
    if item != "50002":
        return 0.

    non_boss = ("normal", "extreme")
    riskiest = min((b for b in battles or () if b["kind"] in non_boss),
                  key=lambda b: (b["win"], b["kind"] != "extreme"), default=None)
    if riskiest is None:
        # Without a forecast, use a conservative 10% loss chance for one remaining fight.
        points = max((battle_points(e.kind) for e in encounters if e.kind in non_boss), default=0.)
        loss_chance = .10
    else:
        points = riskiest.get("direct_points", battle_points(riskiest["kind"]))
        loss_chance = 1 - riskiest["win"]
    return min(.5 * loss_chance * points, battle_points("extreme"))


class Value:
    """Compare legal one-member changes with common opponent and inventory assumptions."""

    def __init__(self, units, roster, encounters, bag, *, score_if_clear, difficulty=5, has_shop=True):
        self.units = units
        self.roster = tuple(sorted(set(roster)))
        self.encounters = tuple(encounters)
        self.bag = bag
        self.difficulty = difficulty
        self.terminal = score_if_clear
        self.has_shop = has_shop
        self._states = {}
        self._teams = {}
        self._forecasts = {}

    def _states_for(self, bag, count):
        key = bag, count
        if key in self._states:
            return self._states[key]
        mods = bag.mods(count)
        units = {name: replace(u, abilities=abilities.AccountRewardProfile(
            relic_combat.adjust_scores(u.abilities or {}, mods)))
                 for name, u in self.units.items()}
        states = []
        for e in self.encounters:
            positions = (e.guide or {}).get("sides") or ()
            rows = []
            for i in range(e.teams):
                row = context(e, positions[i] if i < len(positions) else None)
                row.number, row.units = i+1, units
                row.guide["relic_mods"] = mods
                rows.append(row)
            states.append((e, rows, mods))
        self._states[key] = states
        return states

    def _trial(self, e, rows, teams, mods, offer=None):
        def result(lineups):
            rates = []
            for row, team in zip(rows, lineups, strict=True):
                key = id(row), tuple(sorted(team))
                if key not in self._forecasts:
                    self._forecasts[key] = prediction(e, row, key[1], mods)
                rates.append(self._forecasts[key])
            p, eta = rates[0]
            # Reserve legal second/third parties. A later fresh-team model
            # prediction does not certify damage or inherited state.
            reserves = [(party_p * len(team) / 5, party_eta) for team, (party_p, party_eta)
                        in zip(lineups[1:], rates[1:])]
            cover = sum(weight for weight, _ in reserves)
            additional = (1-p)*min(.25, .12*cover)
            relay_eta = eta
            if additional:
                # The single-team model does not predict when a losing team runs out of time.
                limit = model()["quests"].get(str(e.quest), [0]*6 + [90])[6]
                later = sum(weight * (i * limit + seconds)
                            for i, (weight, seconds) in enumerate(reserves, 1)) / cover
                relay_eta = (p * eta + additional * later) / (p + additional)
            return p + additional, eta, relay_eta

        def utility(pair):
            p, eta, _ = pair
            gold = victory_gold(e.kind, eta)
            ceiling = max(0, SHOP_CAP-self.bag.gold) if self.has_shop else 0
            return p*(direct_points + min(gold, ceiling)/COIN_RATE)*e.visits

        direct_points = battle_points(e.kind, self.difficulty)
        if e.kind == "boss":
            # Credit part of the current run to the boss that gates it.
            direct_points += self.terminal * (.3 if e.area == 3 else 1.)
        best = result(teams)
        if offer is not None:
            variants = []
            for i, (row, team) in enumerate(zip(rows, teams, strict=True)):
                for lineup, out in rc._placements(team, offer):
                    variants.append((row.rank(lineup), i, lineup, out))
            # Reuse the same legal candidates as the role/position formation model.
            for _, i, lineup, out in sorted(variants, key=lambda v: v[0], reverse=True)[:6]:
                change = list(teams)
                change[i] = lineup
                scored = result(change)
                if utility(scored) > utility(best):
                    best = scored
                if out is not None:
                    for j, other in enumerate(rows):
                        if i == j:
                            continue
                        transfer = max(rc._placements(teams[j], out), key=lambda x: other.rank(x[0]), default=None)
                        if transfer:
                            moved = list(change)
                            moved[j] = transfer[0]
                            scored = result(moved)
                            if utility(scored) > utility(best):
                                best = scored
        p, eta, relay_eta = best
        gold = p * victory_gold(e.kind, eta) * e.visits if self.has_shop else 0.
        return dict(kind=e.kind, area=e.area, enemy=e.enemy, quest=e.quest, teams=e.teams, visits=e.visits,
                    win=p, seconds=eta, relay_seconds=relay_eta,
                    points=p*direct_points*e.visits, direct_points=direct_points, gold=gold)

    def evaluate(self, roster=None, bag=None, *, offer=None, draft=(), preferred=()):
        roster = self.roster if roster is None else tuple(sorted(set(roster)))
        bag = self.bag if bag is None else bag
        count = len(roster) + len(draft) + int(offer is not None and offer not in roster)
        states = self._states_for(bag, count)
        key = bag, count, roster, tuple(preferred)
        if key not in self._teams:
            self._teams[key] = [
                [roster] if len(roster) <= 5 and len(rows) == 1
                else rc._baseline(rows, roster, preferred if e.kind == "normal" else ())
                for e, rows, _ in states]
        evidence = []
        for (e, rows, mods), teams in zip(states, self._teams[key], strict=True):
            formed = self._draft_teams(rows, teams, draft) if draft else teams
            evidence.append(self._trial(e, rows, formed, mods, offer if offer not in roster else None))
        coins = min(sum(r["gold"] for r in evidence), max(0, SHOP_CAP-bag.gold))
        return sum(r["points"] for r in evidence) + coins/COIN_RATE, evidence

    @staticmethod
    def _draft_teams(rows, teams, draft):
        """Expand the existing parties without spending a recruit twice."""
        formed = []
        free = set(draft)
        for row, team in zip(rows, teams, strict=True):
            chosen = list(team)
            for name in sorted(free):
                choices = [chosen, *(lineup for lineup, _ in rc._placements(chosen, name))]
                chosen = max(choices, key=row.rank)
            formed.append(chosen)
            free.difference_update(chosen)
        return formed

    def additions(self, names, preferred=()):
        base, before = self.evaluate(preferred=preferred)
        values = {}
        for name in dict.fromkeys(names):
            if not name or name in self.roster or name not in self.units:
                continue
            value, after = self.evaluate(offer=name, preferred=preferred)
            values[name] = dict(gain=value-base + score.score(0, 0, 1, 0, 0, 0, 0, self.difficulty),
                                battles=after)
        return before, values


def pick_opening(value, names, fallback):
    groups = list(combinations(range(len(names)), 3))
    native = tuple(sorted(fallback))
    opening = next((state for state in value._states_for(value.bag, 3) if state[0].kind == "normal"), None)
    if native not in groups or opening is None:
        return None
    encounter, rows, mods = opening
    row = rows[0]
    original = tuple(names[i] for i in native)
    if not all(original) or len(set(original)) != 3:
        return None
    safe_p, _ = prediction(encounter, row, original, mods)
    guards = set()
    if any(e.kind == "boss" for e in value.encounters):
        for role in ("tank", "heal"):
            anchors = {i for i in native if abilities.official_role(names[i]) == role}
            if len(anchors) == 1:
                guards.update(anchors)
    ranked = []
    for group in groups:
        squad = tuple(names[i] for i in group)
        if not all(squad) or len(set(squad)) != 3 or len(set(group) & set(native)) < 2 or not guards.issubset(group):
            continue
        p, _ = prediction(encounter, row, squad, mods)
        # Keep the existing opening core and protect first-battle clears.
        if group != native and p < safe_p - .02:
            continue
        total, evidence = value.evaluate(squad)
        ranked.append((group, total, evidence))
    group, points, battles = max(ranked, key=lambda r: (r[1], r[0] == native))
    return list(group), dict(points=points, battles=battles, alternatives=len(ranked))


def pick_recruit(value, names, preferred=()):
    before, offers = value.additions(names, preferred)
    valid = [i for i, name in enumerate(names) if name in offers]
    if not valid:
        return None
    pick = max(valid, key=lambda i: offers[names[i]]["gain"])
    return pick, dict(baseline=before, offers=offers)


def pick_mark(value, options, pools, *, draw_count=MARK_DRAWS, fallback=None):
    if any(len(set(pools.get(key, ()))) < draw_count for key in options):
        return None
    if any(name in value.roster or name not in value.units for key in options for name in pools[key]):
        return None
    baseline, before = value.evaluate()
    estimates = {}
    for key in options:
        population = set(pools[key])
        drafts = mark_drafts(population, draw_count=draw_count)
        if not drafts:
            return None
        gains = [value.evaluate(draft=draft)[0]-baseline for draft in drafts]
        direct = score.score(0, 0, draw_count, 0, 0, 0, 0, value.difficulty)
        battle_gain = sum(gains)/len(gains)
        estimates[key] = dict(gain=battle_gain+direct, battle_gain=battle_gain, count=len(population),
                              draws=len(drafts), top=list(drafts[max(range(len(gains)), key=gains.__getitem__)]))
    best = max(range(len(options)), key=lambda i: (estimates[options[i]]["gain"], i == fallback))
    return best, dict(baseline=before, pools=estimates, draw_count=draw_count)


def _mark_stratum(name):
    profile = abilities.profile(name)
    return abilities.official_role(name) or "", max(profile.values(), default=0), name


def mark_drafts(names, *, draw_count=MARK_DRAWS, seed=260608):
    population = tuple(sorted(set(names)))
    if comb(len(population), draw_count) <= MARK_SAMPLES:
        return list(combinations(population, draw_count))
    rng = Random(seed)
    # Spread the remainder across role and ability ranks. Shuffle only after
    # allocating seats: a draft can still contain several members of one role.
    n = len(population)
    ordered = sorted(population, key=_mark_stratum)
    seats = MARK_SAMPLES * draw_count
    shift = rng.randrange(n)
    allocated = [ordered[(i * n + shift) // seats] for i in range(seats)]
    for _ in range(32):
        rng.shuffle(allocated)
        groups = [tuple(sorted(allocated[i:i+draw_count])) for i in range(0, seats, draw_count)]
        if len(set(groups)) == MARK_SAMPLES and all(len(set(g)) == draw_count for g in groups):
            return groups
    # Crowded small pools rarely admit a valid random partition. Choose
    # least-used combinations first, with seeded tie breaking.
    if n <= MARK_SAMPLES:
        remaining = list(combinations(population, draw_count))
        rng.shuffle(remaining)
        counts = Counter()
        groups = []
        for _ in range(MARK_SAMPLES):
            draft = min(remaining, key=lambda group: sum(counts[x] for x in group))
            groups.append(draft)
            remaining.remove(draft)
            counts.update(draft)
        return groups
    drafts = {}
    while len(drafts) < MARK_SAMPLES:
        draft = tuple(sorted(rng.sample(population, draw_count)))
        drafts[draft] = None
    return list(drafts)


def pick_relic(value, options, fallback, *, progress_possible=True):
    baseline, before = value.evaluate()
    direct = score.score(0, 0, 0, 1, 0, 0, 0, value.difficulty)
    offers = []
    for index, (series, stars, item) in enumerate(options):
        after = value.bag.add(series, stars, item)
        total, battles = value.evaluate(bag=after)
        unlocks = value.bag.next_unlock(after, series)
        progress, unlock_value = value.bag.set_gains(after, series)
        outlook = tier_outlook(value.bag, after, series, getattr(value, "encounters", ()), getattr(value, "has_shop", False)) if progress_possible else 0.
        progress = progress + outlook if progress_possible else 0.
        battle_gain = max(0., total - baseline)
        # Add only the part of the unlocked effect that the forecast did not cover.
        unlock_bonus = relic_unlock_shortfall(unlock_value, battle_gain)
        base_gain = battle_gain + direct
        # An uncalibrated supplemental projection should not overturn a modeled pick
        # by attributing a worse route to a relic with no predicted gain.
        route_battles = [
            dict(b, win=max(b["win"], prior["win"]),
                 seconds=min(b.get("relay_seconds", b["seconds"]), prior.get("relay_seconds", prior["seconds"])))
            for prior, b in zip(before, battles, strict=True)
        ]
        utility_bonus = 0.
        if str(item) in ("40003", "50002"):
            utility_bonus = relic_utility_bonus(value.bag, item, has_shop=value.has_shop,
                                               encounters=value.encounters, battles=route_battles)
        points = base_gain + progress + unlock_bonus + utility_bonus
        offers.append(dict(option=index, id=item, series=series, stars=stars, unlocks=unlocks,
                           set_unlock_value=unlock_value, battles=battles,
                           route_battles=route_battles, points=points, utility_bonus=utility_bonus,
                           battle_gain=battle_gain, base_gain=base_gain, set_progress=progress, tier_outlook=outlook, set_unlock_bonus=unlock_bonus,
                           gain=points))
    pick = rank_relic_offers(offers, fallback)
    return pick, dict(baseline=before, offers=offers)
