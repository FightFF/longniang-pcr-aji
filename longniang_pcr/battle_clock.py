"""Schedule actions and Union Burst interrupts on the battle clock."""

from heapq import heappop, heappush
from itertools import count

TP_CAP = 1000.0
TP_ACTION = 90.0


def grant_action_tp(actor, time):
    actor.tp = min(TP_CAP, actor.tp + TP_ACTION * (1 + actor.stat("tpup", time) / 100.0))


def spend_ub_tp(actor, time):
    actor.tp = TP_CAP * min(0.9, max(0.0, actor.stat("tpred", time)) / 100.0)


def run_cut_in(build_effects):
    """Resolve a cut-in's cue order while the enclosing battle clock is frozen."""
    queue = []
    order = count()

    def schedule(effects):
        cue = next(effects, None)
        if cue is not None:
            heappush(queue, (cue, next(order), effects))

    schedule(build_effects(schedule))
    while queue:
        _, _, effects = heappop(queue)
        schedule(effects)


def next_actor_action(live, allies, time):
    actor = min(live, key=lambda candidate: candidate.next_time)
    when = actor.next_time
    interrupt = False
    for ally in allies:
        if ally.alive and ally.tp >= TP_CAP and "ub" in ally.sk:
            ready = max(time, ally.entry_ready, ally.stun_until, ally.ub_ready_after)
            if ready < when or (ready == when and not interrupt):
                actor, when, interrupt = ally, ready, True
    return actor, when, interrupt
