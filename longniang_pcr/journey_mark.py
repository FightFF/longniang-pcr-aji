"""Batch L1/L2 reward previews and retain boss forecasts for itinerary review."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial
from importlib import import_module
from zipfile import ZipFile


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


def reward(model, state, check):
    frozen = import_module(type(model).__module__)
    select_reward = (getattr(frozen, "select_reward", None)
                     or import_module(f"{frozen.__package__}.l2_journey_independent").select_reward)
    preview = partial(model.reward_previews, check=check)
    if state["decision"] in ("mark", "role_mark") and getattr(model.forecast, "v5", None) is not None:
        runtime = import_module(f"{frozen.__package__}.l2_journey_independent")
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="mark-predict") as worker:
            preview = partial(_batch_preview, runtime=runtime, check=check, fallback=preview, worker=worker)
            return _rank(select_reward, model, state, preview, lambda quest: model.tasks[quest]["kind"])
    return _rank(select_reward, model, state, preview, lambda quest: model.tasks[quest]["kind"])


def _batch_preview(model, state, encounter, rosters, *, runtime, check, fallback, worker):
    """V5.3 only. Generate legal teams per draw, share actor features within one quest."""
    import numpy as np

    quest, visits, points, gold = encounter
    labels = dict(member for roster in rosters for member in roster)
    if (len(rosters) < 4 or any(len(r) < 5 for r in rosters)
            or any(labels[u] != p for r in rosters for u, p in r)):
        return fallback(model, state, encounter, rosters)
    v5 = model.forecast.v5
    seconds = model.tasks[quest]["seconds"]
    check()
    answers = {}

    def collect(entries, job):
        scores = job.result()
        cursor = 0
        for roster, candidates, _, _ in entries:
            block = scores[cursor:cursor + len(candidates)]
            best = runtime.select_calibrated(block)
            answers[roster] = runtime.reward_value(quest, candidates[best], *block[best], seconds, visits, points, gold)
            cursor += len(candidates)

    pending = None
    for offset in range(0, len(rosters), 8):
        batch = rosters[offset:offset + 8]
        entries = []
        teams = {}
        for roster in batch:
            check()
            _, battle = model.opening(dict(state, roster=roster, owned_count=len(roster), allow_partial=True), quest)
            candidates = model.candidates(battle, runtime.ROAD_LIMIT)
            indices = [teams.setdefault(team, len(teams)) for team in candidates]
            entries.append((roster, candidates, indices, v5.context.environment(battle, quest)))
        check()
        union = tuple(sorted({member for team in teams for member in team}))
        opening, shared = model.opening(dict(state, roster=union, owned_count=len(union), allow_partial=True), quest)
        # V5 tree_features packs five padded actors, five flags, means, maxima, then environment.
        # scaled() doubles every actor column with its missing-value flag.
        start = 7 * 2 * len(next(iter(shared.rows.values()))) + 5
        matrix, raw = v5.arrays(opening, shared, list(teams))
        # A team can occur under different bench compositions. Restore both context
        # blocks before inference, even for an identical five-player lineup.
        index = [i for _, _, ids, _ in entries for i in ids]
        matrix = matrix[index]
        raw = {key: values[index] for key, values in raw.items()}
        cursor = 0
        for _, candidates, _, env in entries:
            rows = slice(cursor, cursor + len(candidates))
            matrix[rows, start:start + len(env)] = env
            n = len(env) - raw["context"].shape[1]
            raw["context"][rows, :n] = np.where(env[n:2*n] == 0, env[:n], np.nan)
            raw["context"][rows, n:] = env[2*n:]
            cursor += len(candidates)
        if pending:
            collect(*pending)
        check()
        pending = entries, worker.submit(v5.predict, matrix, raw)
    if pending:
        collect(*pending)
    return answers


def _rank(select, model, state, preview, task_kind):
    boss_quests = state.get("relay_boss_quests", ())
    if not boss_quests:
        return select(model, state, preview=preview, task_kind=task_kind)

    forecasts = {}

    def record(model, state, encounter, rosters):
        predictions = preview(model, state, encounter, rosters)
        if encounter[0] in boss_quests:
            forecasts[encounter[0]] = predictions
        return predictions

    pick, details = select(model, state, preview=record, task_kind=task_kind)
    _attach_boss_estimates(details, state["options"], forecasts)
    return pick, details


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

