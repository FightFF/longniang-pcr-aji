"""难度 5。只用本局已结算的游戏内秒数，不能用模拟器墙钟时间。"""

import json
from pathlib import Path
from statistics import median

GOLD_PER_SECOND = 15
# 对后续路段的总耗时留出正负 30 秒。末店权重是策略参数，不是实测到达率。
INCOME_RADIUS = 30 * GOLD_PER_SECOND
LAST_SHOP_WEIGHT = .88
# 若每局独立且到店率仅 85%，连续 20 次命中概率约 3.9%。短连胜不抬高预算。
STABLE_VISITS = 20
Forecast = tuple[tuple[int, float, int] | tuple[int, float, int, int], ...]


def victory_gold(kind, seconds):
    """普通战和极难战的基础收入，不含事件、公会等奖励。"""
    if kind not in ("normal", "extreme"):
        return 0
    return (450 if kind == "extreme" else 0) + GOLD_PER_SECOND * (90 - min(90, max(0, seconds)))


def road_income(fights):
    def pace(kind, prior):
        samples = [b["game"] for b in fights if b.get("win") and b.get("kind") == kind
                   and type(b.get("game")) in (int, float) and 0 < b["game"] <= 90]
        return median([prior, *samples[-5:]])

    normal = victory_gold("normal", pace("normal", 12))
    return normal, victory_gold("extreme", pace("extreme", 26))


def last_shop_history(run_dir):
    """仅查看此前行程的结尾。没有完整行程证据时不提高预留。"""
    if not isinstance(run_dir, Path):
        return ()
    visits = []
    try:
        prior = sorted((p for p in run_dir.parent.glob("*_clear*") if p.name < run_dir.name), reverse=True)
    except OSError:
        return ()
    for folder in prior[:32]:
        try:
            with (folder / "events.jsonl").open("rb") as stream:
                stream.seek(max(0, stream.seek(0, 2) - 65536))
                lines = stream.read().splitlines()
        except OSError:
            continue
        for line in reversed(lines):
            if b'"done"' not in line:
                continue
            try:
                row = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if not isinstance(row, dict) or row.get("kind") != "done":
                continue
            shops = row.get("shops")
            if (row.get("at_final") is not True or row.get("took_over") is not False
                    or not isinstance(shops, list) or not all(isinstance(s, dict) for s in shops)
                    or not any(s.get("area") in (3, 4) for s in shops)):
                continue
            visits.append(any(s.get("area") == 5 and not s.get("unresolved")
                              and s.get("bought") for s in shops))
            if len(visits) == STABLE_VISITS:
                return tuple(visits)
    return tuple(visits)


def shop_forecast(area, fights, avoid_extreme=False, banned=(), *, auto_route=True, history=()):
    """每段从上一家店到本区商店。跨过禁用店仍累计路上的收入。"""
    if not auto_route:
        return tuple((4700, 0. if z in banned else .85, 0) for z in range(area + 1, 6))
    normal, hard = road_income(fights)
    # 连续 20 局成功利用末店才使用较高预留，最近一次漏店立即取消。
    reliable = len(history) >= STABLE_VISITS and all(history[:STABLE_VISITS])
    if avoid_extreme:
        hard = 0
    # 12 月 12 日前的相邻店记录。二区至三区通常含事件，三区至四区另有中间首领。
    # 最后一段有时能多打一场极难，保留两场和三场两种收入。
    income = {2: 2 * normal, 3: normal + 2 * hard + 1800,
              4: normal + 2 * hard + 3750, 5: normal + 2 * hard + 450}
    # 第四项为收入波动半径，旧版三项记录按固定收入回放。
    def probability(zone):
        if zone in banned:
            return 0.
        return (.95 if reliable else LAST_SHOP_WEIGHT) if zone == 5 else .85

    return tuple((round(income.get(z, 0)), probability(z), round(hard) if z == 5 else 0,
                  min(INCOME_RADIUS, round(income.get(z, 0))))
                 for z in range(area + 1, 6))
