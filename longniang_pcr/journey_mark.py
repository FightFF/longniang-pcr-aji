"""Batch L1/L2 reward previews and retain boss forecasts for itinerary review."""

from functools import partial
from importlib import import_module
from time import monotonic, perf_counter
from zipfile import ZipFile

REWARD_TIMEOUT = 15.0
MARK_RESERVE = .65  # One in-flight inference batch and worker hand-off.


def enable_reuse(model, path):
    """Run on the single policy worker. Reopen identical frozen folds with CPU allocation reuse."""
    import onnxruntime as ort

    v5 = model.forecast.v5
    with ZipFile(path) as archive:
        for i, session in enumerate(v5.sessions):
            options = session.get_session_options()
            options.enable_cpu_mem_arena = True
            options.enable_mem_pattern = True
            v5.sessions[i] = ort.InferenceSession(archive.read(f"forecast/fold-{i}/setnet.onnx"),
                                                  sess_options=options, providers=session.get_providers())


class _BudgetReached(Exception):
    pass


def _progressive(state, rank, preview, check, deadline):
    """Finish all encounters for every option before publishing a checkpoint."""
    options = state["options"]
    target = max(len(draws) for _, draws in options)
    cache = {}
    completed = []
    started = monotonic()

    def guard():
        check()
        if completed and monotonic() >= deadline:
            raise _BudgetReached

    def cached(model, inputs, encounter, rosters):
        guard()
        # Local to a single immutable decision. Bench, growth and relics never cross requests.
        table = cache.setdefault(tuple(encounter), {})
        missing = [r for r in rosters if r not in table]
        if missing:
            table.update(preview(model, inputs, encounter, missing, check=guard))
        return {r: table[r] for r in rosters}

    size = min(8, target)
    while True:
        partial_state = dict(state, options=[(i, draws[:size]) for i, draws in options])
        try:
            pick, details = rank(partial_state, cached)
        except _BudgetReached:
            break
        best = pick, details
        now = monotonic()
        completed.append(dict(draws=size, pick=pick, elapsed_ms=round((now-started)*1000, 2)))
        if size == target:
            break
        if now >= deadline:
            break
        # Never lower the target based on a slow first batch. Only insert a
        # second checkpoint when finishing all draws looks tight.
        projected = (now-started) * target / size
        size = min(target, 16) if size < 16 and projected > deadline-started else target
    pick, details = best
    return pick, dict(details, mark_rounds=completed, mark_target=target,
                      mark_budget_limited=completed[-1]["draws"] < target)


def reward(model, state, check):
    frozen = import_module(type(model).__module__)
    select_reward = (getattr(frozen, "select_reward", None)
                     or import_module(f"{frozen.__package__}.l2_journey_independent").select_reward)
    preview = partial(model.reward_previews, check=check)
    if state["decision"] in ("mark", "role_mark") and getattr(model.forecast, "v5", None) is not None:
        runtime = import_module(f"{frozen.__package__}.l2_journey_independent")
        timings = dict(input=0., candidates=0., features=0., inference=0., fallback=0.)
        preview = partial(_batch_preview, runtime=runtime, check=check, fallback=preview, timings=timings)
        started = perf_counter()
        def rank(inputs, predict):
            return _rank(select_reward, model, inputs, predict, lambda quest: model.tasks[quest]["kind"])

        if "_mark_deadline" in state and state["options"]:
            pick, details = _progressive(state, rank, preview, check, state["_mark_deadline"])
        else:
            pick, details = rank(state, preview)
        timings["review"] = max(0., perf_counter() - started - sum(timings.values()))
        details["mark_stage_ms"] = {name: round(elapsed * 1000, 2) for name, elapsed in timings.items()}
        return pick, details
    return _rank(select_reward, model, state, preview, lambda quest: model.tasks[quest]["kind"])


def _parallel_predict(v5, matrix, raw, *, with_damage=False, ranking=None):
    """Keep the frozen blend and fold order across battle, relay and reward."""
    import numpy as np

    # Reuse the frozen model's own five workers. The policy worker evaluates
    # both independent tree heads while the neural folds run on the same inputs.
    pool = import_module(type(v5).__module__)._FOLDS
    jobs = [pool.submit(v5._fold, session, norm, raw)
            for session, norm in zip(v5.sessions, v5.norm, strict=True)]
    try:
        logit = v5.predict_tree(matrix, "win")
        p = 1 / (1 + np.exp(-logit))
        seconds = v5.predict_tree(matrix, "time").clip(0, raw["limit"][:, 0])
        if with_damage:
            damage = v5.predict_tree(matrix, "damage").clip(0, 1)
        if ranking is not None:
            risk = 1 / (1 + np.exp(-v5.predict_tree(matrix, "wipe")))
            rank = v5.predict_tree(matrix, "rank") if ranking and "rank" in v5.trees else np.zeros(len(matrix))
        net = np.mean([job.result() for job in jobs], axis=0)
    finally:
        for job in jobs:
            job.cancel()
    delta = net[:, 0] - p
    p = (p + v5.rules["alpha"] * delta - v5.rules["gamma"] * np.abs(delta)).clip(0, 1)
    seconds = seconds + v5.rules["time_alpha"] * (net[:, 1] - seconds)
    values = np.column_stack((p, seconds, damage) if with_damage else (p, seconds))
    return values if ranking is None else (values, risk, rank)


def _batch_preview(model, state, encounter, rosters, *, runtime, check, fallback, timings):
    """V5.3 only. Generate legal teams per draw, share actor features within one quest."""
    import numpy as np

    quest, visits, points, gold = encounter
    check()
    labels = dict(member for roster in rosters for member in roster)
    if (len(rosters) < 4 or any(len(r) < 5 for r in rosters)
            or any(labels[u] != p for r in rosters for u, p in r)):
        started = perf_counter()
        answers = fallback(model, state, encounter, rosters, check=check)
        timings["fallback"] += perf_counter() - started
        return answers
    v5 = model.forecast.v5
    seconds = model.tasks[quest]["seconds"]

    entries = []
    teams = {}
    for roster in rosters:
        check()
        started = perf_counter()
        _, battle = model.opening(dict(state, roster=roster, owned_count=len(roster), allow_partial=True), quest)
        env = v5.context.environment(battle, quest)
        timings["input"] += perf_counter() - started
        started = perf_counter()
        candidates = model.candidates(battle, runtime.ROAD_LIMIT)
        indices = [teams.setdefault(team, len(teams)) for team in candidates]
        entries.append((roster, candidates, indices, env))
        timings["candidates"] += perf_counter() - started

    # The actor, formation and team features depend on quest and fielded units.
    # Each roster still supplies its own bench context to both prediction heads.
    check()
    started = perf_counter()
    union = tuple(sorted({member for team in teams for member in team}))
    opening, shared = model.opening(dict(state, roster=union, owned_count=len(union), allow_partial=True), quest)
    matrix, raw = v5.arrays(opening, shared, list(teams))
    # Tree features pack five padded actors, five flags, means and maxima before
    # environment. Each actor column has a matching missing-value flag.
    start = 7 * 2 * len(next(iter(shared.rows.values()))) + 5
    timings["features"] += perf_counter() - started

    answers = {}
    for offset in range(0, len(entries), 8):
        check()
        started = perf_counter()
        batch = entries[offset:offset + 8]
        index = [i for _, _, ids, _ in batch for i in ids]
        batch_matrix = matrix[index]
        batch_raw = {name: values[index] for name, values in raw.items()}
        cursor = 0
        for _, candidates, _, env in batch:
            rows = slice(cursor, cursor + len(candidates))
            batch_matrix[rows, start:start + len(env)] = env
            n = len(env) - batch_raw["context"].shape[1]
            batch_raw["context"][rows, :n] = np.where(env[n:2*n] == 0, env[:n], np.nan)
            batch_raw["context"][rows, n:] = env[2*n:]
            cursor += len(candidates)
        timings["features"] += perf_counter() - started
        started = perf_counter()
        if "_mark_deadline" in state:
            scores = _parallel_predict(v5, batch_matrix, batch_raw)
        else:
            scores = v5.predict(batch_matrix, batch_raw)
        timings["inference"] += perf_counter() - started
        check()
        cursor = 0
        for roster, candidates, _, _ in batch:
            block = scores[cursor:cursor + len(candidates)]
            best = runtime.select_calibrated(block)
            answers[roster] = runtime.reward_value(quest, candidates[best], *block[best], seconds, visits, points, gold)
            cursor += len(candidates)
    return answers


def _rank(select, model, state, preview, task_kind):
    # 冻结模型按剩余秒数计算金币。统一按国服战斗类型重算，避免重复计入极难奖励。
    if kinds := state.get("gold_kinds"):
        from .economy import victory_gold
        raw_preview = preview

        def preview(model, state, encounter, rosters):
            rows = raw_preview(model, state, encounter, rosters)
            quest, visits, _, rate = encounter
            if not rate or quest not in kinds:
                return rows
            return {key: dict(row, coins=visits * row["win"] * victory_gold(kinds[quest], row["seconds"]))
                    for key, row in rows.items()}

    boss_quests = state.get("relay_boss_quests", ())
    mark = state.get("review_upside") and state.get("decision") in ("mark", "role_mark")
    if not boss_quests and not mark:
        return select(model, state, preview=preview, task_kind=task_kind)

    forecasts = {}
    projections = []

    def record(model, state, encounter, rosters):
        predictions = preview(model, state, encounter, rosters)
        if mark:
            projections.append(predictions)
        if encounter[0] in boss_quests:
            forecasts[encounter[0]] = predictions
        return predictions

    pick, details = select(model, state, preview=record, task_kind=task_kind)
    if forecasts:
        _attach_boss_estimates(details, state["options"], forecasts)
    if mark and projections:
        pick, details = _mark_upside(pick, details, state, projections)
    return pick, details


def _mark_upside(pick, details, state, projections):
    """Reward repeatable upside only on close means and comparable win rates."""
    drafts = dict(state["options"])
    rows = details["decisions"]
    if len(rows) < 2 or min(len(drafts[r["option"]]) for r in rows) < 8:
        return pick, details
    metrics = {}
    for row in rows:
        i = row["option"]
        samples = [tuple(map(tuple, r)) for r in drafts[i]]
        if not all(r in p for r in samples for p in projections):
            return pick, details
        values = [sum(p[r]["points"] for p in projections) +
                  min(state["coin_ceiling"], sum(p[r]["coins"] for p in projections)) /
                  state["coin_rate"] for r in samples]
        wins = [sum(p[r]["win"] for r in samples) / len(samples) for p in projections]
        k = len(values) // 4
        metrics[i] = sum(sorted(values)[-k:]) / k, wins
    reference, wins = metrics[pick]
    ranked = []
    for row in rows:
        upper, rates = metrics[row["option"]]
        safe = all(a >= b - .005 for a, b in zip(rates, wins))
        bonus = min(20., max(0., upper - reference) * .25) if safe else 0.
        ranked.append(dict(row, mean_points=row["points"], upper_quarter=upper,
                           upside_bonus=bonus, points=row["points"] + bonus))
    best = max(ranked, key=lambda r: (r["points"], r["option"] == pick))
    return best["option"], dict(details, decisions=ranked, mean_pick=pick)


def _attach_boss_estimates(details, options, forecasts):
    drafts = dict(options)
    for row in details["decisions"]:
        rosters = [tuple(map(tuple, roster)) for roster in drafts[row["option"]]]
        estimates = []
        for quest, predictions in forecasts.items():
            battles = [predictions[r] for r in rosters]
            win = sum(b["win"] for b in battles)
            seconds = sum(b["seconds"] * b["win"] for b in battles) / win if win else 0.
            estimates.append(dict(quest=quest, win=win / len(battles), seconds=seconds,
                                  points=sum(b["points"] for b in battles) / len(battles)))
        row["boss_estimates"] = estimates

