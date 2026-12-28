"""招募增量复评。仅使用招募时可见信息，在 L1/L2 的单个工作线程内计算。"""

from importlib import import_module
from time import monotonic
import random

import numpy as np

# 相对现有提案的预测胜率约束。数值为概率差，非百分数。
MAX_DROP = 0.02
MID_BOSS_MAX_DROP = 0.01
NON_TIE_MIN_GAIN = 0.05
REVIEW_SECONDS = 2.5


# 包内模型不直接提供新人相对旧队的增量。所有选项共用旧队、同一环境向量。
def _compare(model, state, deadline):
    """For each enemy score old teams once. New teams must field the offered hero."""
    runtime = import_module(type(model).__module__.rsplit(".", 1)[0] + ".l2_journey_independent")
    rosters = {i: tuple(map(tuple, r[0])) for i, r in state["options"]}
    if len(rosters) < 2:
        return None
    base = tuple(sorted(set.intersection(*(set(r) for r in rosters.values()))))
    if len(base) < 4:
        return None
    if any(len(set(r)) != len(base) + 1 for r in rosters.values()):
        return None
    add = {i: next(iter(set(r) - set(base))) for i, r in rosters.items()}
    results = {i: [] for i in rosters}
    v5 = model.forecast.v5
    for q, _, _, _ in state["encounters"]:
        if monotonic() >= deadline:
            raise TimeoutError

        # Every roster has the same post-reward member count. The bench summary
        # is fixed to the observed roster, not an impossible union's head count.
        def view(r):
            return model.opening(
                dict(state, roster=r, owned_count=max(len(r), len(base) + 1), allow_partial=True), q
            )

        _, orig = view(base)
        choices = {}
        common = set(model.candidates(orig, runtime.ROAD_LIMIT)) if len(base) >= 5 else set()
        for i, r in rosters.items():
            _, b = view(r)
            generated = model.candidates(b, runtime.ROAD_LIMIT)
            common.update(t for t in generated if add[i] not in t)
            choices[i] = {t for t in generated if add[i] in t}
        assert all(set(t) <= set(base) for t in common)
        # Include controlled one-for-one substitutions even for a hero missed by the cheap generator.
        if common:
            anchors = model.candidates(orig, min(4, runtime.ROAD_LIMIT))[:3]
            for i in add:
                for team in anchors:
                    for member in team:
                        choices[i].add(tuple(sorted((set(team) - {member}) | {add[i]})))
        teams = sorted(common) + sorted(set().union(*choices.values()))
        union = tuple(sorted(set().union(*map(set, rosters.values()))))
        opening, battle = view(union)
        matrix, raw = v5.arrays(opening, battle, teams)
        env = v5.context.environment(orig, q)
        # V5 每个槽位有两组面板特征，七个槽位和五个统计量之后才是环境特征。
        start = 7 * 2 * len(next(iter(battle.rows.values()))) + 5
        matrix[:, start : start + len(env)] = env
        n = len(env) - raw["context"].shape[1]
        if n <= 0 or 2 * n > len(env):
            raise ValueError("unexpected V5 context layout")
        raw["context"][:, :n] = np.where(env[n : 2 * n] == 0, env[:n], np.nan)
        raw["context"][:, n:] = env[2 * n :]
        scores = v5.predict(matrix, raw)
        ids = {t: j for j, t in enumerate(teams)}
        old = list(range(len(common)))
        old_idx = old[runtime.select_calibrated(scores[old])] if old else None
        for i in rosters:
            available = old + sorted(ids[t] for t in choices[i])
            assert available
            pick = available[runtime.select_calibrated(scores[available])]
            if old and scores[pick][0] < scores[old_idx][0] - 0.005:
                pick = old_idx
            is_new = add[i] in teams[pick]
            if not is_new:
                pick = old_idx
            assert set(teams[pick]) <= set(rosters[i])
            results[i].append(
                dict(
                    q=q,
                    win=float(scores[pick][0]),
                    anchor=teams[old_idx] if old else (),
                    old_win=float(scores[old_idx][0]) if old else 0.0,
                    field=is_new,
                )
            )
    return results


def _estimate(policy, snapshot, seed, available, before_mid_boss, ties, deadline):
    """三区首领前评估全队和扩池潜力，之后只在持平候选之间决胜。"""
    state = policy._inputs(snapshot)
    critical = list({r[0]: r for r in state["encounters"] if str(r[0])[4] in "23" and r[1] > 0}.values())
    chosen = seed
    if not critical:
        return chosen, dict(skip="no_critical")
    forecasts = _compare(policy._l1, dict(state, encounters=critical), deadline)
    if not forecasts or seed not in forecasts:
        return chosen, dict(skip="pool")

    def avg(xs):
        return sum(xs) / max(1, len(xs))

    def gain(b):
        return max(0, b["win"] - b["old_win"]) if b["field"] else 0.0

    def gains(z):
        return {i: [gain(b) for b in rows] for i, rows in z.items()}

    base = set.intersection(*(set(map(tuple, r[0])) for i, r in state["options"]))
    excluded = {u for i, r in state["options"] for u, k in r[0]}
    deck = [t for t in available if t[0] not in excluded]
    random.Random("future-1228/" + str(sorted(base))).shuffle(deck)
    # 国服任务号第四位为区，第五位为普通、极难或首领。
    boss = [r for r in critical if str(r[0])[4] == "3"]
    mid = [r for r in boss if str(r[0])[3] == "3"]
    final = [r for r in boss if str(r[0])[3] == "5"]
    hard = [r for r in critical if str(r[0])[4] == "2"]

    def probe(extra, removed, quests):
        variants = [
            (i, [tuple(sorted((set(map(tuple, r[0])) - removed) | set(extra)))]) for i, r in state["options"]
        ]
        return _compare(policy._l1, dict(state, options=variants, encounters=quests), deadline)

    def anchor(z, q):
        return set(next(b["anchor"] for b in z[seed] if b["q"] == q))

    reserve = {}
    if final and len(base) >= 10:
        q = final[-1][0]
        first = anchor(forecasts, q)
        reserve = probe([], first, final[-1:])
    delta = {
        i: [b["win"] - a["win"] for b, a in zip(rows, forecasts[seed], strict=True)]
        for i, rows in forecasts.items()
    }
    safe = [i for i in forecasts if min(delta[i]) >= -MAX_DROP]
    immediate = gains(forecasts)
    second = {i: gain(reserve[i][0]) if reserve else 0 for i in forecasts}
    diag = dict(
        q=[r[0] for r in critical],
        delta=delta,
        now=immediate,
        second=second,
        has_second=bool(reserve),
        safe=safe,
    )
    if ties and not before_mid_boss:
        worlds = (
            [gains(probe(deck[j : j + 6], set(), hard[-1:] + boss[-1:])) for j in (0, 6)]
            if len(base) < 40
            else []
        )
        scores = {
            i: 0.5 * avg(gs)
            + 0.01 * avg([v >= 0.03 for v in gs])
            + 0.25 * avg([avg(z[i]) for z in worlds])
            + 0.15 * second[i]
            for i, gs in immediate.items()
        }
        best = max([i for i in safe if i in ties], key=lambda i: (scores[i], i == seed))
        if scores[best] - scores[seed] >= 0.005:
            chosen = best
        diag.update(ties=ties, blend_scores=scores, blend_worlds=worlds)
    if before_mid_boss:
        third = {}
        if reserve and len(base) >= 15:
            blocked = first | anchor(reserve, q)
            assert len(blocked) == 10
            third = probe([], blocked, final[-1:])
        # Sample with visible account templates only. Near-term and later growth.
        tests = hard[:1] + mid[:1] + final[-1:]
        worlds = []
        if len(base) < 40:
            for j, n in [(0, 3), (3, 5), (8, 7), (15, 9)]:
                worlds.append(gains(probe(deck[j : j + n], set(), tests)))

        def weight(r):
            return 3 if str(r[0])[3:5] == "33" else 1.5 if str(r[0])[4] == "3" else 1

        def score(i):
            cur = sum(weight(r) * g for r, g in zip(critical, immediate[i])) / sum(map(weight, critical))
            wall = max((g for g, b in zip(immediate[i], forecasts[i]) if b["old_win"] < 0.85), default=0.0)
            broad = avg([min(g, 0.10) for g in immediate[i]])
            growth = avg(
                [sum(weight(r) * g for r, g in zip(tests, z[i])) / sum(map(weight, tests)) for z in worlds]
            )
            return (
                0.35 * cur
                + 0.15 * wall
                + 0.10 * broad
                + 0.25 * growth
                + 0.10 * second[i]
                + 0.05 * (gain(third[i][0]) if third else 0)
            )

        scores = {i: score(i) for i in forecasts}
        legal = [
            i
            for i in safe
            if all(d >= -MID_BOSS_MAX_DROP for d, r in zip(delta[i], critical) if str(r[0])[3:5] == "33")
        ]
        best = max(legal, key=lambda i: (scores[i], i == seed))
        # 平局外必须有新人在当前关键战的直接胜率证据。
        if scores[best] - scores[seed] >= 0.006 and (best in ties or max(delta[best]) >= NON_TIE_MIN_GAIN):
            chosen = best
        diag.update(deep_scores=scores, worlds=worlds, third=gains(third), legal=legal)
    return chosen, diag


def _plain(pick, review, names):
    """去掉压池偏好，保留原有自有优先和有效模型提名。"""
    if review.get("reason") not in ("mark_thinning", "model_priority"):
        return pick, []
    candidates = review["candidates"]
    pool = [i for i in candidates if review["ownership"][names[i]] is True] or candidates
    model = review["model_pick"]
    return (model if model in pool else pool[0]), pool


def refine(flow, names, state, result, *, deadline=None):
    pick, details = result
    review = details.get("recruit_review") or {}
    if review.get("reason") in ("journey", "l1l2_hard_clear", "l1l2_normal_speed", "owned"):
        return result
    seed, ties = _plain(pick, review, names)
    evidence = {"before": pick, "seed": seed}
    if ties:
        reason = "model_priority" if seed == review["model_pick"] else "owned"
        review = dict(review, reason=reason)
        review.pop("mark_thinning", None)
        details = dict(details, recruit_review=review)
    if not state or state.get("l1_unavailable") or details.get("timed_out"):
        return seed, details
    if not state.get("encounters") or len(state.get("options", ())) < 2:
        return seed, details
    critical = [str(q) for q, p, *_ in state["encounters"] if p > 0 and str(q)[4] in "23"]
    early = any(q[3:5] == "33" for q in critical)
    if not critical or not (early or ties):
        return seed, details
    start = monotonic()
    end = min(start + REVIEW_SECONDS, deadline if deadline is not None else start + REVIEW_SECONDS)
    job = None
    try:
        if end <= start:
            raise TimeoutError
        model = flow.combined_policy
        versions = {}
        eligible = flow.chars.attrs.keys() - flow.chars.mark_excluded - set(names) - flow.run_units.keys()
        labels, _ = model.reward_labels(flow.advisor, flow.chars.owns, eligible, versions=versions)
        if versions:
            state = dict(state, unit_versions={**versions, **state.get("unit_versions", {})})
        job = model._worker.submit(
            _estimate, model, state, seed, sorted(set(labels.values())), early, ties, end
        )
        best, diag = job.result(timeout=max(0.0, end - monotonic()))
        if best not in dict(state["options"]) or not names[best]:
            raise ValueError("invalid recruit")
        evidence.update(diag, early=early)
        if best != seed:
            review = dict(
                review, model_pick=review.get("model_pick", details.get("l1l2", seed)), reason="long_term"
            )
            details = dict(details, recruit_review=review)
    except TimeoutError:
        if job is not None:
            job.cancel()
        best = seed
        evidence["skip"] = "timeout"
    except Exception as exc:
        # 模型包升级、缺少版本数据时保留已有合法选择，记录降级原因。
        best = seed
        evidence.update(skip="unavailable", error=type(exc).__name__, message=str(exc)[:180])
    evidence["ms"] = round((monotonic() - start) * 1000, 2)
    return best, dict(details, recruit_horizon_review=evidence)
