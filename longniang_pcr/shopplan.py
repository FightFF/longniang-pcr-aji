"""按商品分值和离店余钱的期望价值，计算当前商店的下一步。"""

from __future__ import annotations

from dataclasses import dataclass, field
from itertools import combinations, product, takewhile
from typing import Collection, Sequence

import numpy as np

from .economy import Forecast
from .strategy import (
    SERIES_WEIGHT,
    SHOP_BASE,
    SHOP_POINTS,
    SHOP_REFRESH_COSTS,
    SHOP_ROLE_ORDER,
    SHOP_TRAP,
)

POINTS = SHOP_POINTS
# Prefer a completed high tier to leftover spend when settlement value is equal.
SHOP_TIERS = {4: 1., 9: 4., 15: 8.}
STAR_P = {1: 0.55, 2: 0.33, 3: 0.12}
INCOME_PER_AREA = 4700
SHOP_P = 0.85
TRAP_AREA = 4
LAST_AREA = 5


@dataclass(frozen=True)
class Goods:
    kind: str
    stars: int
    price: int
    points: int

    @property
    def label(self) -> str:
        return f"★{self.stars}遗物" if self.kind == "relic" else "随机印记"


@dataclass
class ShopChoice:
    act: str
    goods: Goods | None = None
    plan: list[tuple[Goods, int]] = field(default_factory=list)
    value: float = 0.0
    why: str = ""


def price_factor(items: Sequence[Sequence]) -> float:
    """取最多标价支持的价格系数。售罄商品的标价也可用于判断。"""
    ratios = []
    for kind, stars, _series, _role, price, _state in items:
        base = SHOP_BASE.get((kind, stars if kind == "relic" else None))
        if base and price and 0.6 <= price / base <= 1.6:
            ratios.append(price / base)
    if not ratios:
        return 1.0
    tolerance = 0.015 + 1e-12
    best = max(
        ratios,
        key=lambda r: (sum(abs(other - r) <= tolerance for other in ratios), -abs(r - 1)),
    )
    return 1.0 if abs(best - 1) <= tolerance else round(best, 4)


def is_trap(items: Sequence[Sequence], factor: float | None = None) -> bool:
    f = price_factor(items) if factor is None else factor
    return any(
        kind == "relic" and (stars == 4 or (price is not None and price >= SHOP_TRAP * f))
        for kind, stars, _series, _role, price, _state in items
    )


def _buyable(item: Sequence, skip: set[tuple]) -> Goods | None:
    kind, stars, series, role, price, state = item
    if state != "buy" or kind not in POINTS or price is None or price <= 0:
        return None
    if kind == "relic" and (kind, stars) not in SHOP_BASE:
        return None
    if (kind, stars, series, role, price) in skip:
        return None
    return Goods(kind, stars if kind == "relic" else 0, price, POINTS[kind])


def goods_of(items: Sequence[Sequence], skip: Collection[tuple] = ()) -> list[Goods]:
    skipped = set(skip)
    return [goods for item in items if (goods := _buyable(item, skipped)) is not None]


def choose_item(items: Sequence[Sequence], goods: Goods, coins: int, skip: Collection[tuple] = (),
                series_points: dict[str, int] | None = None,
                role_order: Sequence[str] | None = None) -> int | None:
    """给 DP 选出的商品类型挑一个具体购买槽位。"""
    skipped = set(skip)
    candidates = []
    for i, item in enumerate(items):
        if _buyable(item, skipped) != goods or goods.price > coins:
            continue
        _, _, series, role, _, _ = item
        if goods.kind == "relic":
            bonus = 0.0
            if series_points is not None and series is not None and series in SERIES_WEIGHT:
                before = series_points.get(series, 0)
                after = before + goods.stars
                for step, weight in SHOP_TIERS.items():
                    if before < step <= after:
                        bonus += weight
                    elif 1 <= step - after <= 2:
                        bonus += weight / (step - after + 1)
            candidates.append((-bonus, -SERIES_WEIGHT.get(series, SERIES_WEIGHT[None]), i))
        else:
            order = role_order or SHOP_ROLE_ORDER
            rank = order.index(role) if role in order else len(order)
            candidates.append((0.0, rank, i))
    return min(candidates)[-1] if candidates else None


def _bundle_slot(items, choice, coins, skip, levels, default):
    """在同一份购买预算内比较具体槽位组合，避免先买散件错过套装。"""
    if not levels or choice.goods.kind != "relic":
        return 0., default
    skipped = set(skip)
    groups = []
    for goods, count in choice.plan:
        if goods.kind == "relic":
            slots = [i for i, item in enumerate(items) if _buyable(item, skipped) == goods]
            groups.append(combinations(slots, count))
    best, slot = (0., 0, 0.), default
    for bundle in product(*groups):
        added = {}
        for group in bundle:
            for i in group:
                _, stars, series, _, _, _ = items[i]
                if series and series in SERIES_WEIGHT:
                    added[series] = added.get(series, 0) + stars
        gain = sum(weight for series, points in added.items() for step, weight in SHOP_TIERS.items()
                   if levels.get(series, 0) < step <= levels.get(series, 0) + points)
        if not gain:
            continue
        # 第一组对应本次要买的商品。只改变同价同星的槽位，不改变本批支出。
        indices = bundle[0]
        rank = (gain, int(default in indices), sum(SERIES_WEIGHT[s] * n for s, n in added.items()))
        if rank > best:
            best = rank
            if default in indices:
                slot = default
            else:
                index = choose_item([items[i] for i in indices], choice.goods, coins, skip, levels)
                slot = indices[index]
    return best[0], slot


def refresh_shelves(trap: bool, area: int, f: float) -> list[tuple[float, list[Goods]]]:
    def priced(kind: str, stars: int | None) -> Goods:
        return Goods(kind, stars or 0, round(SHOP_BASE[kind, stars] * f), POINTS[kind])

    randoms = [priced("random", None)] * (2 if trap or area >= LAST_AREA else 3)
    relics = {s: priced("relic", s) for s in range(1, 5)}
    if trap:
        return [(1.0, [relics[3]] + [relics[4]] * 5 + randoms)]
    probabilities: dict[tuple[int, ...], float] = {}
    for a, b, c in product(STAR_P, repeat=3):
        stars = tuple(sorted((a, b, c)))
        probabilities[stars] = probabilities.get(stars, 0.0) + STAR_P[a] * STAR_P[b] * STAR_P[c]
    return [(p, [relics[s] for s in stars] + randoms) for stars, p in probabilities.items()]


def _expected(shelves: Sequence[tuple[float, Sequence[Goods]]], tail: np.ndarray) -> np.ndarray:
    """随机货架上的最优购买期望。数组以整数金币余额为下标。"""
    expected = np.zeros_like(tail)
    for probability, shelf in shelves:
        best = tail.copy()
        for goods in shelf:
            cost = goods.price
            if cost < len(best):
                np.maximum(best[cost:], goods.points + best[:-cost], out=best[cost:])
        expected += probability * best
    return expected


def _allowed(costs: Sequence[int], refresh_max: int | None) -> tuple[int, ...]:
    # 必须先完成这次刷新，才能看到后一次的刷新按钮。
    return tuple(takewhile(lambda fee: fee > 0 and (refresh_max is None or fee <= refresh_max), costs))


def _last_shelf(shelves, coins, later_fees):
    """末店刷新后的期望得分和同分时的最小期望余款。无收益的刷新不计入消费。"""
    balances = np.arange(coins + 1, dtype=float)
    score = np.zeros_like(balances)
    left = balances.copy()
    for fee in (*reversed(later_fees), None):
        expected = np.zeros_like(score)
        remainder = np.zeros_like(left)
        for probability, shelf in shelves:
            best, unused = score.copy(), left.copy()
            for goods in shelf:
                cost = goods.price
                if not 0 < cost <= coins:
                    continue
                candidate = best[:-cost] + goods.points
                better = (candidate > best[cost:] + 1e-6) | (
                    (np.abs(candidate - best[cost:]) <= 1e-6) & (unused[:-cost] < unused[cost:]))
                unused[cost:] = np.where(better, unused[:-cost], unused[cost:])
                best[cost:] = np.maximum(candidate, best[cost:])
            expected += probability * best
            remainder += probability * unused
        if fee is None:
            return expected, remainder
        score.fill(0.)
        left = balances.copy()
        if fee <= coins:
            score[fee:] = expected[:-fee]
            left[fee:] = np.where(expected[:-fee] > 1e-6, remainder[:-fee], balances[fee:])


def _after_purchases(shelves: Sequence[tuple[float, Sequence[Goods]]], leave: np.ndarray,
                     costs: Sequence[int]) -> np.ndarray:
    tail = leave
    for fee in reversed(costs):
        if fee < len(leave):
            refreshed = _expected(shelves, tail)
            tail = leave.copy()
            np.maximum(tail[fee:], refreshed[:-fee], out=tail[fee:])
    return tail


def future_value(area: int, f: float, coins: int, income: int = INCOME_PER_AREA,
                 shop_p: float = SHOP_P, *, refresh_max: int | None = None,
                 forecast: Forecast | None = None) -> np.ndarray:
    """返回离店后每种金币余额在后续区域可换到的期望分数。"""
    if area >= LAST_AREA or shop_p == 0:
        return np.zeros(coins + 1)
    costs = _allowed(SHOP_REFRESH_COSTS, refresh_max)
    if forecast is None:
        forecast = ((income, shop_p, 0),) * (LAST_AREA - area)
    steps = [(*step, 0) if len(step) == 3 else step for step in forecast]
    if len(steps) != LAST_AREA - area or any(
            not 0 <= radius <= n or extra < 0 or not 0 <= p <= 1 for n, p, extra, radius in steps):
        raise ValueError("后续商店收入或到店概率无效")
    # 末店前可能多打一场极难。两种收入情景共同估值，避免单一余额刚好卡在标价边界。
    leave = np.zeros(coins + sum(n + extra + radius for n, _, extra, radius in steps) + 1)
    for next_area in range(LAST_AREA, area, -1):
        gain, chance, extra, radius = steps[next_area - area - 1]
        if chance:
            shelves = refresh_shelves(next_area == TRAP_AREA, next_area, f)
            visit = _expected(shelves, _after_purchases(shelves, leave, costs))
            leave = chance * visit + (1 - chance) * leave
        if radius:
            # 对每个可能的收入求最优购买分再平均。前缀和避免按每枚金币重复规划。
            width = 2 * radius + 1
            total = np.cumsum(np.r_[0., leave[gain - radius:]])
            leave = (total[width:] - total[:-width]) / width
        else:
            leave = leave[gain:]
        if extra:
            leave = .5 * (leave[:-extra] + leave[extra:])
    return leave


class Planner:
    """为一家商店保存货架模型与续局期望，可用最新余额重复决策。"""

    def __init__(self, coins: int, f: float = 1.0, area: int = LAST_AREA, trap: bool = False,
                 F: np.ndarray | None = None, shelves: Sequence[tuple[float, Sequence[Goods]]] | None = None,
                 refresh_costs: Sequence[int] = SHOP_REFRESH_COSTS, *,
                 forecast: Forecast | None = None):
        self.forecast = forecast
        self.coins = coins
        self.f = f
        self.area = area
        self.trap = trap
        self.costs = tuple(refresh_costs)
        self.shelves = refresh_shelves(trap, area, f) if shelves is None else shelves
        self._leave = None if F is None else np.asarray(F, dtype=float)[:coins + 1]
        if self._leave is not None and self._leave.shape != (coins + 1,):
            raise ValueError("离店分值表必须覆盖 Planner 的金币范围")
        self._future: dict[tuple[int, ...], np.ndarray] = {}
        self._refreshed: dict[tuple[tuple[int, ...], tuple[int, ...]], np.ndarray] = {}
        self._unused: dict[tuple[tuple[int, ...], tuple[int, ...]], np.ndarray] = {}

    def decide(self, goods: Sequence[Goods], coins: int, refreshes: int = 0, can_refresh: bool = True,
               refresh_cost: int | None = None, refresh_max: int | None = None, *,
               unlocks: dict[Goods, float] | None = None, bundle_gain=None) -> ShopChoice:
        """选择本批的最优购买组合，再按剩余金币比较刷新和离店。"""
        if not 0 <= coins <= self.coins:
            raise ValueError("余额必须在 Planner 建表范围内")
        future_costs = _allowed(SHOP_REFRESH_COSTS, refresh_max)
        leave = self._leave
        if leave is None:
            if future_costs not in self._future:
                self._future[future_costs] = future_value(self.area, self.f, self.coins, refresh_max=refresh_max, forecast=self.forecast)
            leave = self._future[future_costs]

        # 后续区域商店全部禁用时，当前店也是最后一次消费机会。
        final = not np.any(leave) and (self.area >= LAST_AREA or
                (self.forecast is not None and all(step[1] == 0 for step in self.forecast)))
        costs = self.costs[max(0, refreshes):] if can_refresh else ()
        if costs and refresh_cost is not None:
            costs = (refresh_cost, *costs[1:])
        costs = _allowed(costs, refresh_max)
        fee = costs[0] if costs else coins + 1
        refreshed = None
        if fee <= coins:
            cache_key = (future_costs, costs[1:])
            if cache_key not in self._refreshed:
                if final:
                    self._refreshed[cache_key], self._unused[cache_key] = _last_shelf(
                        self.shelves, self.coins, costs[1:])
                else:
                    tail = _after_purchases(self.shelves, leave, costs[1:])
                    self._refreshed[cache_key] = _expected(self.shelves, tail)
            refreshed = self._refreshed[cache_key]

        def continuation(left: int) -> tuple[float, bool]:
            stay = float(leave[left])
            if refreshed is not None and left >= fee:
                go = float(refreshed[left - fee])
                if go > stay + 1e-6:
                    return go, True
            return stay, False

        quantities: dict[Goods, int] = {}
        for g in goods:
            if g.price <= coins:
                quantities[g] = quantities.get(g, 0) + 1
        best_key = (float("-inf"),)
        for counts in product(*(range(n + 1) for n in quantities.values())):
            cost = sum(g.price * n for g, n in zip(quantities, counts))
            if cost > coins:
                continue
            points = sum(g.points * n for g, n in zip(quantities, counts))
            left = coins - cost
            tail_value, refresh = continuation(left)
            value = points + tail_value
            # 同等期望总分下，末店先减少最终余款，前面的店保留后续购买力。
            unlock = max((unlocks.get(g, 0) for g, n in zip(quantities, counts) if n),
                         default=0) if unlocks else 0
            unused = self._unused[cache_key][left-fee] if final and refresh else left
            tier_gain = 0.
            if bundle_gain and points and round(value, 6) >= best_key[0]:
                bundle = [(g, n) for g, n in zip(quantities, counts) if g.kind == "relic" and n]
                if bundle:
                    tier_gain = bundle_gain(bundle)
            key = (round(value, 6), -round(float(unused), 6) if final else 0, points,
                   tier_gain if tier_gain >= SHOP_TIERS[9] else 0., unlock, -cost)
            if key > best_key:
                best_key = key
                best = (counts, left, points, value, refresh)

        counts, left, points, value, refresh = best
        plan = [(g, n) for g, n in zip(quantities, counts) if n]
        plan.sort(key=lambda pair: (-(unlocks or {}).get(pair[0], 0), pair[0].price / pair[0].points,
                                    pair[0].price))
        if plan:
            what = "、".join(f"{g.label}×{n}" for g, n in plan)
            then = f"再花 {fee} 金币刷新" if refresh else "然后离店"
            reason = "同分优先套装组合，" if best_key[3] else ("末店同分优先少剩金币，" if final else "")
            return ShopChoice("buy", plan[0][0], plan, value,
                              f"{reason}这批买 {what}（{points} 分），剩 {left:,} 金币，{then}")
        if refresh:
            return ShopChoice("refresh", value=value, why=f"花 {fee} 金币刷新，期望多得 {value - leave[coins]:.1f} 分")
        why = f"按期望离店，剩 {coins:,} 金币"
        if refreshed is not None and coins >= fee:
            loss = float(leave[coins] - refreshed[coins - fee])
            why += f"（花 {fee} 金币刷新预计少得 {loss:.1f} 分）" if loss >= 0.05 else "（刷新无额外预期收益）"
        return ShopChoice("leave", value=value, why=why)


def choose_shop_plan(items: Sequence[Sequence], coins: int | None, can_refresh: bool, refreshes_done: int = 0,
                     area: int = LAST_AREA, skip: Collection[tuple] = (), factor: float | None = None,
                     refresh_cost: int | None = None, refresh_max: int | None = SHOP_REFRESH_COSTS[-1],
                     series_points: dict[str, int] | None = None,
                     planner: Planner | None = None, *,
                     forecast: Forecast | None = None,
                     role_order: Sequence[str] | None = None) -> tuple[str, int | None, str, Planner]:
    """返回动作、当前槽位、说明和可在同一家店继续使用的 Planner。"""
    if planner is not None and (planner.area != area or planner.forecast != forecast):
        planner = None
    f = factor if factor is not None else (planner.f if planner is not None else price_factor(items))
    trap = is_trap(items, f) or (planner is not None and planner.trap)
    if planner is None or planner.f != f or planner.trap != trap or (coins is not None and coins > planner.coins):
        planner = Planner(coins or 0, f, area, trap, forecast=forecast)
    if coins is None:
        return "leave", None, "金币数未知，无法按期望分数决策", planner
    goods = goods_of(items, skip)
    unlocks = {}
    if series_points:
        for g in set(goods):
            if g.kind != "relic":
                continue
            slot = choose_item(items, g, coins, skip, series_points)
            if slot is None or items[slot][2] not in SERIES_WEIGHT or not items[slot][2]:
                continue
            before = series_points.get(items[slot][2], 0)
            unlocks[g] = sum(weight for step, weight in SHOP_TIERS.items() if before < step <= before + g.stars)
    def bundle_gain(bundle):
        probe = ShopChoice("buy", bundle[0][0], bundle)
        return _bundle_slot(items, probe, coins, skip, series_points, None)[0]

    choice = planner.decide(goods, coins, refreshes_done, can_refresh, refresh_cost, refresh_max,
                            unlocks=unlocks, bundle_gain=bundle_gain if series_points else None)
    idx = choose_item(items, choice.goods, coins, skip, series_points, role_order) if choice.goods is not None else None
    if idx is not None:
        _, joint = _bundle_slot(items, choice, coins, skip, series_points, idx)
        if joint != idx:
            choice.why += "（同预算优先组合跨档）"
            idx = joint
    return choice.act, idx, choice.why, planner
