"""Final reward choice from pre-click trial results, shared with the replay."""


def select_reward(initial, indices, results, known_boss, later_trial=None):
    road = results["road"]["rows"]
    boss = results["boss"]["rows"]
    best = results["boss"]["best"]
    if known_boss and any(any(boss[i]["gap_gain"] or ()) for i in best):
        return max(best, key=lambda i: (road[i]["gain"], i == initial))

    def gain(i):
        return road[i]["gain"] + (boss[i]["gain"] if known_boss else 0)

    if any(gain(i) or any(road[i]["gap_gain"] or ()) for i in indices):
        return max(indices, key=lambda i: (gain(i), i == initial))

    pool = indices
    later = results.get("later_boss")
    if later is None and later_trial:
        later = results["later_boss"] = later_trial()
    if later and any(later["rows"][i]["gain"] > 0 or any(later["rows"][i]["gap_gain"] or ())
                     for i in later["best"]):
        pool = later["best"]

    def replacement(i):
        values = [road[i]["fielded_delta"]]
        if known_boss:
            values.append(boss[i]["fielded_delta"])
        known = [v for v in values if v is not None]
        return sum(known) / len(known) if known else float("-inf")

    pick = max(pool, key=lambda i: (replacement(i), i == initial))
    results["fallback"] = dict(method="later_boss" if pool is not indices else "fielded_replacement",
                               pool=list(pool), pick=pick)
    return pick


def confirmed_team_reward(initial, results):
    winners = set(results["road"]["best"]) & set(results["boss"]["best"])
    return winners.pop() if len(winners) == 1 and initial not in winners else initial
