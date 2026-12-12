"""Batch L1/L2 reward previews and retain boss forecasts for itinerary review."""

from functools import partial
from importlib import import_module


def reward(model, state, check):
    frozen = import_module(type(model).__module__)
    select_reward = (getattr(frozen, "select_reward", None)
                     or import_module(f"{frozen.__package__}.l2_journey_independent").select_reward)
    preview = partial(model.reward_previews, check=check)
    return _rank(select_reward, model, state, preview, lambda quest: model.tasks[quest]["kind"])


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

