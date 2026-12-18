"""Use verified occupied slots only on a fresh ordinary single-team encounter."""
import numpy as np

# Runner/Human tap medians in real seconds, same screen, no auto-equipment.
# Index is number removed. Three starters always need two additional taps.
_COST = {5: (0., 2.1632, 4.2082, 6.2508, 8.2965, 10.3419),
         3: (2.1632, 4.2082, 6.2508, 8.2965)}
_WATER = "110301"


def capture(state, mods, ids, area):
    previous = mods.get("road_previous")
    number = mods.get("road_battle")
    if (not isinstance(previous, (list, tuple)) or len(previous) not in _COST
            or not all(isinstance(name, str) and name for name in previous)
            or len(set(previous)) != len(previous) or type(number) is not int or number < 2
            or not state.get("road_quests") or state.get("partial_inputs") or state.get("l1_unavailable")
            or mods.get("attempt") or mods.get("tries") or len(ids) != state["owned_count"]):
        return
    roster = dict(state["l1_state"]["roster"])
    if len(roster) != len(ids) or len(roster) <= 5:
        return
    prior = sorted(str(uid) for uid, name in ids.items() if name in previous)
    if len(prior) != len(previous) or any(u not in roster for u in prior):
        return
    if len(prior) == 3 and not (area == 1 and number == 2 and _WATER in prior
                                and roster[_WATER] == "account"):
        return
    state["road_previous"] = prior


def rerank(pool, prior, window):
    old = int(pool["picks"][0])
    win, wipe, timeout = pool["win"], np.asarray(pool["risk"]), pool["risk"].timeout
    if win[old] < .98 or wipe[old] > .03 or timeout[old] > .01:
        return pool
    old_team = dict(pool["teams"][old])
    dropped = set(prior).difference(old_team)
    if not dropped or (len(prior) == 3 and dropped != {_WATER}):
        return pool
    score, seconds, pace = pool["score"], pool["seconds"], pool["pace"]
    # Keep the old score window. A narrow second-fight exception allows the best
    # keep-three option within .02 of the old winner. Neither waives risk checks.
    keep_three = len(prior) == 3
    floor = score[old] - .020 if keep_three else score.max() - window
    viable = np.flatnonzero((score >= floor) & (win >= max(.98, win[old] - .003))
                            & (wipe <= np.minimum(.03, wipe[old] + .005))
                            & (timeout <= np.minimum(.01, timeout[old] + .002))
                            & (seconds <= seconds[old] + (4.5 if keep_three else 2.)))
    cost = _COST[len(prior)]
    # Keep half the formation adjustment. A replacement still needs at least
    # 0.25 s net saving on a 3x estimate, with the raw game-time loss capped above.
    def elapsed(i, removals):
        return (seconds[i] + pace[i]) / 6 + cost[removals]
    before = elapsed(old, len(dropped))
    choices = []
    for i in viable:
        removals = len(set(prior).difference(dict(pool["teams"][i])))
        if removals < len(dropped):
            total = elapsed(i, removals)
            if total <= before - .25:
                choices.append((total, -score[i], int(i)))
    if not choices:
        return pool
    total, _, first = min(choices)
    picks = pool["picks"]
    return dict(pool, picks=[first, *(int(i) for i in picks if i != first)][:len(picks)],
                road_cost=dict(original=old, seconds_saved=float(before - total),
                               removed_before=len(dropped), removed_after=len(set(prior)-dict(pool["teams"][first]).keys())))


def install(model):
    pool = model.pool

    def evaluate(state, teams=None, *, eligible=None):
        result = pool(state, teams, eligible=eligible)
        if (teams is None and eligible is None and result["kind"] == "road"
                and state.get("road_previous") and state.get("road_quests")
                and not any(state.get(k) for k in ("partial_inputs", "unavailable", "attempt", "tries"))
                and len(state["roster"]) == state["owned_count"]):
            return rerank(result, state["road_previous"], model.rules["window_road"])
        return result
    model.pool = evaluate
