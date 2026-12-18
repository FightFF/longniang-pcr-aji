"""Batch the frozen V5.3 actor features without changing the learned columns."""
from functools import partial, lru_cache
from datetime import datetime, timezone, timedelta
import json
from pathlib import Path
from importlib import import_module

import numpy as np

from . import alpha, alpha_combat, journey_mark


def install(model):
    cards = model.forecast.cards
    context = import_module(type(cards).__module__)
    cards.team = partial(team_features, cards, len(context.METRICS), cards.team)
    forecast = model.forecast.v5
    forecast.predict = partial(journey_mark._parallel_predict, forecast)
    model._block = partial(score_block, forecast)


def score_block(forecast, opening, battle, teams, *, ranking=True):
    matrix, raw = forecast.arrays(opening, battle, teams)
    return forecast.predict(matrix, raw, ranking=ranking)


def team_features(cards, width, original, battle, teams, q, enemies, *, extended=False):
    if not extended or not teams:
        return original(battle, teams, q, enemies, extended=extended)
    layout = tuple(q["layout"])
    panels = [enemies[str(slot["enemy_id"])]["panel"] for slot in q["slots"]]
    situation = [sum(row[key] for row in panels) for key in ("hp", "virtual_hp", "atk", "magic_str")]
    situation[0] = max(1, situation[0])
    size = len(teams[0])
    positions = {u: i for i, u in enumerate(battle.order)}
    actors, amounts, durations = [], [], []
    for uid in battle.order:
        card = cards.profile(uid, battle.pool[uid], layout)
        row = battle.rows[uid]
        w, z = cards.damage_windows(card, row)
        maxima, weighted = cards._effect_summary(card, row, size, layout, extended=True)
        actors.append(np.concatenate((w / situation[0], z / situation[0], maxima[:, :width].ravel())))
        amounts.append(np.nan_to_num(maxima, nan=0.))
        durations.append(weighted)
    # Missing windows promote only the teams containing them to float64 in V5.3.
    # Preserve that per-team reduction precision even in a mixed panel batch.
    group = np.sort([[positions[u] for u, _ in team] for team in teams], axis=1)
    raw = np.asarray(actors)
    players = np.asarray([np.concatenate((np.log1p(a), np.isnan(a))) for a in actors])[group]
    if size < 5:
        padding = np.repeat([0., 1.], raw.shape[1])
        players = np.concatenate((players, np.broadcast_to(padding, (len(group), 5-size, len(padding)))), axis=1)
    windows = raw[group, :12]
    total = np.log1p(np.nansum(windows, axis=1))
    if raw.dtype == np.float64:
        single = np.asarray([a.dtype == np.float32 for a in actors])[group].all(axis=1)
        total[single] = np.log1p(np.nansum(windows[single].astype(np.float32), axis=1))
    maxima = np.asarray(amounts)[group]
    summary = np.column_stack((maxima[:, :, :, width:].max(axis=1).reshape(len(group), -1),
                               maxima.sum(axis=1).reshape(len(group), -1),
                               np.asarray(durations)[group].sum(axis=1).reshape(len(group), -1)))
    base = np.column_stack((players.reshape(len(group), -1), total, np.isfinite(windows).sum(axis=1),
                            np.broadcast_to(np.log1p(situation), (len(group), 4))))
    return np.column_stack((np.nan_to_num(base), np.log1p(summary))).astype(np.float32)


def bind_alpha(state, anchors):
    """Provide absolute and anchor-relative features for the next L2 head."""
    combat = state["alpha_combat"]
    if combat.get("status") != "complete" or combat.get("values") is None:
        state["alpha_vector"] = None
        return
    anchor = json.loads(anchors[state["growth"]])
    actual = state.get("account_growth", anchor)
    alpha.next_nodes(actual["LabyrinthEnhancedNodeIds"])
    values = alpha_combat.features(actual["LabyrinthEnhancedNodeIds"])
    if combat.get("schema") != 1 or values != combat["values"]:
        raise ValueError("Alpha snapshot differs from account growth")
    base = alpha_combat.features(anchor["LabyrinthEnhancedNodeIds"])
    state["alpha_vector"] = tuple((values[key], values[key]-base[key]) for key in alpha_combat.FIELDS)


def enable_damage_trial(model, offsets):
    """Isolated research instance only. Rebase damage proxies, never player stats or MZQ."""
    original = model.opening
    if getattr(model, "_damage_trial", False):
        raise ValueError("Damage trial already installed")
    model._damage_trial = True

    def opening(state, quest):
        request, battle = original(state, quest)
        vector = request.get("alpha_vector")
        if vector is None:
            return request, battle
        fields = dict(zip(alpha_combat.FIELDS, vector, strict=True))
        index = import_module(type(battle).__module__).INDEX
        for key, lane, column in (("phys_damage", "ATK", "p_attack"), ("magic_damage", "MGC", "m_attack")):
            value, change = fields[key]
            if not change:
                continue
            ratio = (offsets[lane]+value)/(offsets[lane]+value-change)
            i = index[column]
            for uid, row in battle.rows.items():
                if row[i] is not None:
                    row[i] *= ratio
                    battle.matrix[battle.index[uid], i] = row[i]
        return request, battle

    model.opening = opening


@lru_cache(maxsize=1)
def _calendar_data():
    root = Path(__file__).resolve().parents[1]
    # 2.0.3 的更新器只安装 data 下的运行资料。源码目录仍由 docs 维护日历。
    path = root / "data/unit-versions.json"
    if not path.is_file():
        path = root / "docs/unit-versions.json"
    return json.loads(path.read_bytes())


def version_calendar():
    return _calendar_data()["units"]


def version_open(uid, *, region="cn", now=None):
    """Regional version boundary only. The signed model must also contain the panel."""
    if region not in ("cn", "jp"):
        raise ValueError("Invalid region")
    row = version_calendar().get(str(uid)) or _calendar_data().get("released", {}).get(str(uid))
    if row is None:
        return True
    stamp = (row.get("confirmed_cn") or row["cn"]) if region == "cn" else row["jp"]
    if not stamp:
        return False
    tz = timezone(timedelta(hours=8 if region == "cn" else 9))
    start = datetime.fromisoformat(stamp).replace(tzinfo=tz)
    return (now or datetime.now(tz)) >= start


def research_cards_at(now):
    """JP timeline for offline studies only. This never contributes player labels."""
    root = Path(__file__).resolve().parents[1] / "reference-data"
    source = json.loads((root / "jp-preload.json").read_bytes())
    transfer = json.loads((root / "jp-l1-estimates.json").read_bytes())
    if (source["sha256"], source["model"], source["cn_sha256"]) != (
            transfer["jp"], transfer["model"], transfer["cn"]):
        raise ValueError("JP L1 source mismatch")
    calendar = {**version_calendar(), **_calendar_data().get("released", {})}
    for data in (source, transfer):
        data["cards"].update(data.get("archived", {}))
    return {uid: dict(kit=source["cards"][uid], prediction=row)
            for uid, row in transfer["cards"].items()
            if uid in calendar and row["jp_from"] and row["jp_from"] == calendar[uid]["jp"]
            and version_open(uid, region="jp", now=now)}


def pair_scores(model, inputs, pool, slate):
    """Reuse only full-roster predictions. Normalize ranking over the final slate."""
    n = len(pool["teams"])
    if slate[:n] != list(pool["teams"]):
        return model.pool(inputs, teams=slate)["score"]
    if len(slate) == n:
        return pool["score"]
    # Eligible-only scores include different bench features and cannot be reused.
    extra = model.pool(inputs, teams=slate[n:])
    runtime = import_module(type(model).__module__)
    win, risk, rank = (np.concatenate((pool[k], extra[k])) for k in ("win", "risk", "rank"))
    return runtime.scores(win, risk, runtime.standardized(rank), model.rules)
