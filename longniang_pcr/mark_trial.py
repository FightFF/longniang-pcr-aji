"""Compare random-character mark pools by bounded, encounter-specific team swaps."""

from . import recruit as rc, strategy as st


WEIGHTS = {"normal": 0.50, "extreme": 0.20, "boss": 0.30}
EPSILON = 1e-9


class Row(rc._TrialRow):
    """Reuse the recruitment lineup score and separate confirmed gaps from slot demand."""

    def evaluate(self, names):
        key = tuple(sorted(names))
        if key not in self.cache:
            gap, score = super().evaluate(key)
            team = [self.units[n] for n in key]
            # A flex lane is eligible for either row. One individual still occupies one slot.
            # The two-dealer reserve applies only to a row with a known damage lane.
            needs = (set(self.guide.get("need") or ()) | set(self.guide.get("always") or ())) - set(st.GUARD)
            missing_roles = sum(not any(u.kind == role for u in team) for role in needs)
            missing_tags = sum(not st.guide_effect_count(team, frozenset({tag}))
                               for tag in (self.guide.get("must") or ()))
            spread = self.guide.get("spread") or 0
            crowded = (st.crowd(team, spread) or 0) if spread and team else 0
            placed = [u.pos for u in team if u.pos is not None]
            far = (sum(pos - min(placed) > st.PACK_FAR for pos in placed)
                   if self.guide.get("pack") and placed else 0)
            self.cache[key] = ((*gap[:4], gap[4] if self.side in st.SIDES else 0,
                                *gap[5:], missing_roles, missing_tags, crowded, far), score)
        return self.cache[key]


class Encounter:
    def __init__(self, kind, enemy, rows, roster, preferred=()):
        self.kind, self.enemy, self.rows = kind, enemy, rows
        self.teams = rc._baseline(rows, roster, preferred)
        self.before = [row.evaluate(team) for row, team in zip(rows, self.teams)]
        self.order = sorted(range(len(rows)), key=lambda i: (self.before[i][0], -self.before[i][1]), reverse=True)
        self.hard_row = next((i for i in self.order if any(self.before[i][0][1:])), None)

    def best(self, name):
        after = list(self.before)
        best_rank = (False, tuple(tuple(-v for v in gap) for gap, _ in (after[i] for i in self.order)), 0.0)
        best_changes = []

        def consider(changes):
            nonlocal best_rank, best_changes
            for i, lineup, _, _ in changes:
                after[i] = self.rows[i].evaluate(lineup)
            # Reassignment must not create a new hole in a previously satisfied requirement.
            legal = all(all(b <= a for a, b in zip(self.before[i][0], after[i][0]))
                        for i, *_ in changes)
            if legal:
                fixed = self.hard_row is not None and not any(after[self.hard_row][0][1:])
                gaps = tuple(tuple(-v for v in after[i][0]) for i in self.order)
                gain = sum(after[i][1] - self.before[i][1] for i, *_ in changes)
                rank = (fixed, gaps, gain)
                if rank > best_rank:
                    best_rank = rank
                    best_changes = [dict(team=self.rows[i].number, lineup=lineup, added=added, removed=out,
                                         gap_before=self.before[i][0], gap_after=after[i][0])
                                    for i, lineup, added, out in changes]
            for i, *_ in changes:
                after[i] = self.before[i]

        for i, team in enumerate(self.teams):
            for lineup, out in rc._placements(team, name):
                first = (i, lineup, name, out)
                consider([first])
                if out is not None:
                    for j, other in enumerate(self.teams):
                        if i != j:
                            for receiving, displaced in rc._placements(other, out):
                                consider([first, (j, receiving, out, displaced)])
        fixed, _, gain = best_rank
        normalizer = max(st.ABILITY_POINTS, sum(abs(score) for _, score in self.before))
        improved_gap = any(change["gap_after"][1:] != change["gap_before"][1:] for change in best_changes)
        return dict(gain=max(0.0, gain / normalizer), fixed=fixed, improved=improved_gap or gain > EPSILON,
                    changes=best_changes)


def evaluate(pools, encounters, *, boss_next=False):
    """Uniform draw estimate. Missing encounters redistribute their scenario weight."""
    if not pools or not encounters:
        return {}
    counts = {kind: sum(e.kind == kind for e in encounters) for kind in WEIGHTS}
    next_boss = any(e.kind == "boss" for e in encounters) and boss_next
    raw_weights = [(float(e.kind == "boss") if next_boss else WEIGHTS[e.kind]) / counts[e.kind] for e in encounters]
    total = sum(raw_weights)
    active = [(e, w / total) for e, w in zip(encounters, raw_weights) if w]
    # Prioritize the next known boss, or a confirmed extreme if no boss is known.
    priority = next((e for kind in ("boss", "extreme") for e, _ in active if e.kind == kind), None)
    if priority is not None and priority.hard_row is None:
        priority = None
    values = {}
    for attr, units in pools.items():
        if not units:
            continue
        candidates = []
        for unit in units:
            trials = [(e, w, e.best(unit.name)) for e, w in active]
            candidates.append(dict(name=unit.name, unlisted=unit.unlisted,
                                   gain=sum(w * r["gain"] for _, w, r in trials),
                                   fixes=any(e is priority and r["fixed"] for e, _, r in trials),
                                   neutral=not any(r["improved"] for _, _, r in trials),
                                   trials=[dict(kind=e.kind, enemy=e.enemy, weight=w, **r)
                                           for e, w, r in trials if r["improved"]]))
        count = len(candidates)
        unlisted = sum(c["unlisted"] for c in candidates)
        values[attr] = dict(value=sum(c["gain"] for c in candidates) / count,
                            gap_probability=sum(c["fixes"] for c in candidates) / count,
                            neutral_probability=sum(c["neutral"] for c in candidates) / count,
                            priority=None if priority is None else dict(kind=priority.kind, enemy=priority.enemy,
                                                                       team=priority.rows[priority.hard_row].number),
                            left=count - unlisted, unlisted=unlisted, candidates=candidates)
    return values


def choose(attrs, values):
    if not values:
        return st.choose_mark(attrs)
    available = [i for i, attr in enumerate(attrs) if attr in values]
    if not available:
        return st.choose_mark(attrs)

    def rank(i):
        attr = attrs[i]
        value = values[attr]
        return (value["gap_probability"] if value["priority"] else 0,
                round(value["value"], 3), -value["neutral_probability"],
                value["value"], -st.MARK_ORDER.index(attr), -i)

    pick = max(available, key=rank)
    why = "按池内等概率估算：" + "；".join(
        f"{st.ATTR_CN_S[attrs[i]]} 平均提升 {v['value']:.1%}、补缺 {v['gap_probability']:.1%}、无提升 {v['neutral_probability']:.1%}"
        for i in available for v in [values[attrs[i]]]
    )
    return pick, why


def log_values(values):
    """Keep full candidate diagnostics in memory, with compact per-pool log previews."""
    out = {}
    for attr, value in values.items():
        candidates = value["candidates"]
        top = sorted((c for c in candidates if not c["neutral"]),
                     key=lambda c: (-c["gain"], c["name"]))[:3]
        preview = [dict(name=c["name"], gain=round(c["gain"], 5),
                        swaps=[dict(kind=r["kind"], enemy=r["enemy"],
                                    changes=[(m["team"], m["added"], m["removed"]) for m in r["changes"]])
                               for r in c["trials"]])
                   for c in top]
        # A fixer may free a character from a different row. Group by the
        # affected rows so the candidate name and rows are each logged once.
        fixes = {}
        for c in candidates:
            if c["fixes"]:
                priority = value["priority"]
                touched = tuple(sorted({m["team"] for r in c["trials"]
                                        if r["kind"] == priority["kind"] and r["enemy"] == priority["enemy"]
                                        for m in r["changes"]}))
                fixes.setdefault(touched, []).append(c["name"])
        out[attr] = {**{key: val for key, val in value.items() if key != "candidates"},
                     "top": preview, "fixes": [dict(rows=rows, names=names) for rows, names in fixes.items()]}
    return out
