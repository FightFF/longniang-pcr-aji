"""按剩余路线计算遗物的道中金币能兑换多少购物分。"""

from math import isclose, isfinite

from .economy import INCOME_RADIUS, shop_forecast
from .plan import COIN_RATE, SHOP_CAP
from .shopplan import future_value


def _schedule(flow):
    area = flow.area
    rules = getattr(flow, "reroll", {})
    banned = rules.get("no_shop_areas", ()) if (getattr(getattr(flow, "tier", None), "reroll", False)
                                               or rules.get("no_shop_always")) else ()
    forecast = shop_forecast(area - 1, (), banned=banned, history=getattr(flow, "_shop_history", ()))
    chances = [step[1] for step in forecast]
    board, plan = getattr(flow, "area_map", None), getattr(flow, "plan", None)
    fractions = {}
    if board and board.complete and plan:
        path = [board.rows.get(col, {}).get(row) for col, row in plan.path if col > flow.col]
        if "shop" not in path:
            chances[0] = 0.
        elif area not in banned:
            chances[0] = 1.
            before = path[:path.index("shop")]
            for kind in ("normal", "extreme"):
                if path.count(kind):
                    fractions[kind] = before.count(kind) / path.count(kind)
    return chances, fractions


def reprice(flow, bag, encounters, details):
    """替换冻结模型中的单店金币折分。证据不足时保留原分，不能重复加分。"""
    area = getattr(flow, "area", None)
    if (area not in range(1, 6) or not 0 <= bag.gold <= 100000 or
            getattr(flow, "hud", {}).get("coins") is None):
        return details
    pending = getattr(flow, "pending_victory_gold", 0)
    balance = bag.gold + pending
    rows = list(details["decisions"])
    baseline = details.get("relic_baseline_points")
    if baseline is not None:
        rows.append(dict(points=baseline, battles=details.get("relic_baseline_battles")))
    if not rows or any(not row.get("battles") for row in rows):
        return details
    chances, fractions = _schedule(flow)
    zones = {e.quest: e for e in encounters}
    factor = getattr(flow, "shop_factor", None) or 1.
    cap = getattr(flow, "shop_refresh_max", 600)
    if not .6 <= factor <= 1.6:
        return details

    def value(income):
        # 只估计模型已覆盖的胜场收入。商店间的收入不能提前用于当前货架。
        steps = tuple((n, chance, 0, min(n, INCOME_RADIUS))
                      for n, chance in zip(income, chances))
        return float(future_value(area - 1, factor, balance, refresh_max=cap, forecast=steps)[-1])

    priced = []
    reference = None
    for row in rows:
        income = [0.] * len(chances)
        direct = raw = 0.
        for battle in row["battles"]:
            encounter = zones.get(battle["quest"])
            if encounter is None or "coins" not in battle or "points" not in battle:
                return details
            direct += battle["points"]
            coins = battle["coins"]
            if not isfinite(coins) or not 0 <= coins <= 1800 * encounter.visits + .01:
                return details
            raw += coins
            if encounter.kind == "boss":
                continue
            index = encounter.area - area
            if not 0 <= index < len(income):
                return details
            before = fractions.get(encounter.kind, 1.) if not index else 1.
            income[index] += coins * before
            if index + 1 < len(income):
                income[index + 1] += coins * (1 - before)
        old = min(raw, max(0, SHOP_CAP - bag.gold)) / COIN_RATE
        if not isclose(row["points"], direct + old, abs_tol=.001):
            return details
        if reference is None:
            reference = value([0] * len(chances))
        coins_by_area = [round(n) for n in income]
        shopping = value(coins_by_area) - reference
        priced.append(dict(row, points=direct + shopping, frozen_points=row["points"],
                           shop_income=coins_by_area, shop_points=shopping, old_shop_points=old))
    result = dict(details, shop_areas=list(range(area, 6)), shop_weights=chances,
                  shop_before_fraction=fractions, shop_factor=factor, shop_observed_gold=bag.gold,
                  shop_pending_gold=pending)
    if baseline is not None:
        result["relic_baseline_points"] = priced.pop()["points"]
    return dict(result, decisions=priced)
