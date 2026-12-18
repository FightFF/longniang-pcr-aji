"""Offline-derived series progress. No simulator, clicks or changes to live scores."""
import json
from functools import lru_cache
from statistics import mean

from . import journey_policy as jp, relics


@lru_cache(maxsize=1)
def history():
    doc = json.loads((jp.PROJECT_ROOT / "data/relic_progress.json").read_bytes())
    if doc["version"] != relics.catalog()["version"]:
        raise ValueError("relic version mismatch")
    return doc["remaining"]


def credit(series, before, amount, future, tier_values):
    def potential(n, start, cut):
        if n >= cut:
            return 1.
        if n <= start or not future:
            return 0.
        return (n-start)/(cut-start)*mean(n+extra >= cut for extra in future)

    rows = []
    for n in range(before+1, before+amount+1):
        row = dict(point=n, tier=None, progress=0., unlock=0.)
        start = 0
        for cut, value in zip(jp.THRESHOLDS, tier_values, strict=True):
            if n <= cut:
                row["tier"] = cut
                diff = potential(n, start, cut)-potential(n-1, start, cut)
                row["unlock" if n == cut else "progress"] = value*diff
                break
            start = cut
        rows.append(row)
    return rows


def score(rows, cards, horizon, fallback, remaining):
    if not horizon or len(cards) != 3 or len(rows) != 3 or {r["option"] for r in rows} != {0,1,2}:
        return dict(status="incomplete")
    anchor = horizon[0]
    key = f"{anchor['area']}/{anchor['kind']}"
    if key == "5/boss" or not any(r.get("set_progress") for r in rows):
        return dict(status="no_progress", anchor=key)
    if not remaining.get(key):
        return dict(status="no_history", anchor=key)
    offers = []
    summary = []
    for row in rows:
        card = cards[row["option"]]
        meta = relics.catalog()["items"].get(str(card.get("id")))
        if not meta or not card.get("points_exact") or card.get("delta_estimated"):
            return dict(status="uncertain_card")
        family = meta["series"]
        before, after = card["points_before"], card["points_after"]
        crossed = [cut for cut in jp.THRESHOLDS if before < cut <= after]
        if (str(row.get("id")) != str(card["id"]) or family != row.get("series")
                or family != card["series"] or after-before != meta["points"]
                or crossed != list(row["unlocks"])):
            return dict(status="inconsistent_card")
        future = remaining[key][family]
        if not future:
            return dict(status="no_history", anchor=key)
        values = [jp.RELIC_SET_POINT_VALUE*w for w in jp.SET_EFFECT_PRIORITY[family]]
        steps = credit(family, before, meta["points"], future, values)
        # The live score already accounts for the whole segment that unlocks a tier.
        progress = sum(s["progress"] for s in steps if s["tier"] not in crossed)
        points = row["points"]-row["set_progress"]+progress
        offers.append(dict(row, points=points))
        summary.append(dict(slot=row["option"]+1, id=card["id"], series=family, before=before,
                            added=meta["points"], after=after, unlocks=crossed,
                            old_progress=row["set_progress"], progress=progress,
                            old_points=row["points"], points=points))
    pick = jp.rank_relic_offers(offers, fallback)
    return dict(status="ok", anchor=key, selected_slot=fallback+1, shadow_slot=pick+1,
                changed=pick != fallback, cards=summary)


def observe(details, cards, selected):
    try:
        rows = details.get("decisions") or details.get("offers") or []
        if not rows:
            return dict(status="no_forecast")
        return score(rows, cards, details.get("reward_horizon"), selected, history())
    except Exception as exc:
        # Optional telemetry must never block unattended reward collection.
        return dict(status="unavailable", error=type(exc).__name__)
