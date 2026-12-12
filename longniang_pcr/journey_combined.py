"""Client boundary for the frozen difficulty-five L1/L2 selector."""

from collections import Counter
from concurrent.futures import CancelledError, Future, ThreadPoolExecutor
from copy import deepcopy
from dataclasses import dataclass
from functools import cached_property
import hashlib
from importlib import import_module
from importlib.util import module_from_spec
import json
from math import comb
from pathlib import Path
import sys
from threading import Event, Lock
from time import monotonic
from zipfile import Path as ArchivePath, ZipFile
from zipimport import zipimporter

import numpy as np

from . import alpha_combat, journey_mark
from .advisor import ReviewQueue
from .mzq_inputs import MZQInputError, _read, player_observations_missing
from .paths import PROJECT_ROOT


MODEL_PATH = PROJECT_ROOT / "data" / "learned" / "journey-independent.zip"
PACKAGE = "dragon_pcr_journey_independent_v53"
RELEASE_SHA256 = "217c381cd440b95a78c0c55c31fb2c161869363d998dd1f7b01a1a6d284deb2c"
_IMPORT_LOCK = Lock()
GROWTH_FIELDS = ("TalentSkillLevels", "TalentSkillNodeLevels", "MasterSkillNodeLevels",
                 "LabyrinthEnhancedNodeIds", "RoleMastery")
KINDS = {"normal": "road", "extreme": "hard", "boss": "boss"}
# Area 4 can draw the higher-level variants of the same extreme formations.
SHARED_HARD_WAVES = frozenset(range(770520101, 770521402, 100))


def fingerprint(value):
    normalized = json.loads(json.dumps(value, ensure_ascii=False))
    canonical = json.dumps(normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


def _sample_tasks(state):
    quests = state.get("road_quests") or (state["quest_id"],)
    return tuple(dict.fromkeys((quests[len(quests) // 2], quests[0], quests[-1])))


def _pooled_forecast(scores, quests, teams):
    rows = scores.reshape(len(quests), len(teams), 2)
    return np.column_stack((rows[:, :, 0].min(axis=0), rows[:, :, 1].mean(axis=0)))


def _protected_teams(battle, prior):
    """Build bounded, tank-led cores from L1 panels and official roles."""
    index = import_module(type(battle).__module__).INDEX
    units = battle.units
    rows = np.nan_to_num(battle.matrix[:-1])
    role = rows[:, index["role"]]
    position = {battle.index[uid]: i for i, uid in enumerate(battle.order)}
    tanks = sorted(np.flatnonzero(role == 7), key=lambda i: -prior.guard[i])[:3]
    support = np.column_stack([np.maximum(0, rows[:, index[key]]) for key in
                               ("heal", "heal_percent", "shield", "charge")])
    support = (support / np.maximum(1, support.max(axis=0))).max(axis=1)
    support += 0.25 * np.isin(role, (3, 4, 5, 6, 8))
    formed = set()
    for tank in tanks:
        behind = [i for i in range(len(units)) if position[i] > position[tank]]
        for lane, prefix in enumerate(("p", "m")):
            damage = prior.damage[:, lane]
            hits = [i for i in behind if rows[i, index["magic"]] == lane and damage[i] > 0]
            breaking = rows[:, index[f"{prefix}_break_fixed"]] + 10 * rows[:, index[f"{prefix}_break_percent"]]
            for element in sorted({prior.elements[i] for i in hits} - {0}):
                core = [i for i in hits if prior.elements[i] == element]
                breakers = sorted((i for i in behind if prior.elements[i] == element and breaking[i] > 0),
                                  key=lambda i: (breaking[i], role[i] == 2), reverse=True)[:2]
                for breaker in breakers:
                    same_element = [i for i in core if i != breaker]
                    if not same_element:
                        continue
                    attackers = sorted((i for i in hits if i != breaker),
                                       key=lambda i: (prior.elements[i] != element, -damage[i]))[:2]
                    if len(attackers) != 2:
                        continue
                    group = {tank, breaker, *attackers}
                    helpers = [i for i in behind if i not in group and support[i] > 0]
                    if helpers:
                        helper = max(helpers, key=lambda i: (support[i], prior.elements[i] == element, damage[i]))
                        formed.add(battle.team(units[i] for i in group | {helper}))
    return formed


class Unavailable(ValueError):
    pass


class RewardTimeout(TimeoutError):
    def __init__(self):
        super().__init__("L1/L2 奖励估值超时")


class RewardNominations(Future):
    """Enforce the walk deadline and stop between inference checkpoints."""

    def __init__(self, job, stopped):
        super().__init__()
        self._job = job
        self._stopped = stopped
        self._finished_at = float("inf")
        job.add_done_callback(self._finish)

    def _finish(self, job):
        self._finished_at = monotonic()
        if self.set_running_or_notify_cancel():
            try:
                self.set_result(job.result())
            except Exception as exc:
                self.set_exception(exc)

    def result_by(self, deadline):
        if self._finished_at > deadline:
            self.cancel()
            raise RewardTimeout()
        return self.result()

    def cancel(self):
        if not super().cancel():
            return False
        self._stopped.set()
        self._job.cancel()
        return True


@dataclass(frozen=True)
class Opening:
    state: dict
    names: dict
    mods: dict
    stage: str | int | None


class CombinedPolicy:
    def __init__(self, path):
        self.path = path
        with path.open("rb") as source:
            digest = hashlib.file_digest(source, "sha256").hexdigest()
        if digest != RELEASE_SHA256:
            raise Unavailable("L1/L2 决策版本与冻结包不符")
        self.package = PACKAGE
        with ZipFile(path) as archive:
            self.reference = json.loads(archive.read("client-reference.json"))
        self.review = ReviewQueue()
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="journey-l1l2")
        self._worker.submit(lambda: self._l1)

    def _module(self):
        package = self.package
        with _IMPORT_LOCK:
            module = sys.modules.get(package)
            if module is None:
                loader = zipimporter(str(self.path))
                spec = loader.find_spec(package)
                if spec is None:
                    raise Unavailable("离线决策缺少推断模块")
                module = module_from_spec(spec)
                sys.modules[package] = module
                try:
                    loader.exec_module(module)
                except BaseException:
                    sys.modules.pop(package, None)
                    raise
            return module

    @cached_property
    def _l1(self):
        module = self._module()
        with ZipFile(self.path) as archive:
            return module.L1L2Policy(ArchivePath(archive))

    def _inputs(self, state):
        if reason := state.get("l1_unavailable"):
            raise Unavailable(reason)
        result = dict(state, **state.get("l1_state", {}))
        # 未扫描其他成长字段时，只覆盖参考账号中的阿尔法，不能把整份练度当作实测。
        if "reference_alpha_ids" in result:
            reference = json.loads(self._l1.growth.anchors["account"])
            reference["LabyrinthEnhancedNodeIds"] = result.pop("reference_alpha_ids")
            result.update(growth="account", account_growth=reference)
        return result

    def _nominate_pair(self, inputs):
        """在同一个完整开战快照上比较互斥的两队，余血由 MZQ 复核。"""
        model = self._l1
        roster = {str(uid) for uid, _ in inputs["roster"]}
        if len(roster) < 10:
            raise Unavailable("无法从名单排出两支五人队")
        pool = model.pool(inputs)
        teams = {}

        def add(team):
            key = frozenset(str(uid) for uid, _ in team)
            if len(team) == len(key) == 5 and key <= roster:
                teams.setdefault(key, team)

        for team in pool["teams"]:
            add(team)
        # 单队高分候选常共用核心角色。为不同首队补充互斥候选，再放回全池统一打分。
        order = sorted(range(len(pool["teams"])), key=lambda i: -pool["score"][i])
        for i in list(dict.fromkeys([*pool["picks"], *order]))[:3]:
            remaining = roster.difference(str(uid) for uid, _ in pool["teams"][i])
            if len(remaining) == 5:
                add([row for row in inputs["roster"] if str(row[0]) in remaining])
            else:
                for proposal in model.propose(inputs, eligible=remaining)[:3]:
                    add(proposal["team"])
        if len(teams) < 2:
            raise Unavailable("缺少合法双队候选")
        slate = list(teams.values())
        scores = model.pool(inputs, teams=slate)["score"]
        members = list(teams)
        order = sorted(range(len(slate)), key=lambda i: -scores[i])
        pairs = [(float(scores[i]) + float(scores[j]), i, j)
                 for pos, i in enumerate(order) for j in order[pos + 1:]
                 if members[i].isdisjoint(members[j])]
        if not pairs:
            raise Unavailable("L1/L2 未找到互不重复的两队")
        pairs.sort(key=lambda row: -row[0])
        ranked = [[slate[i], slate[j]] for _, i, j in pairs[:3]]
        return dict(teams=ranked[0], relay_reserves=ranked[1:], candidates=len(pairs))

    def _nominate(self, state, *, relay_count=0):
        inputs = self._inputs(state)
        model = self._l1
        if relay_count == 2:
            answer = self._nominate_pair(inputs)
        elif relay_count == 3 and "road_quests" not in inputs:
            answer = model.relay(inputs)
        elif relay_count:
            teams = []
            roster = inputs["roster"]
            for _ in range(relay_count):
                team = model.pick(dict(inputs, roster=roster))["team"]
                used = {uid for uid, _ in team}
                if len(team) != 5 or len(used) != 5:
                    raise Unavailable("无法从剩余名单排出五人接力队")
                teams.append(team)
                roster = [row for row in roster if row[0] not in used]
            answer = dict(teams=teams)
        else:
            answer = model.pick(inputs)
        return dict(answer, source="l1l2", simulations=0)

    def _relay_retry(self, state, count, tried):
        """重打只用模型评分。原候选用尽时，比较跨队换人和替补换人。"""
        answer = self._nominate(state, relay_count=count)

        def signature(rows):
            return tuple(frozenset(str(uid) for uid, _ in row) for row in rows)

        candidates = [answer["teams"], *answer.get("relay_reserves", ())]
        fresh = [teams for teams in candidates if signature(teams) not in tried]
        if fresh:
            return dict(answer, teams=fresh[0], relay_reserves=fresh[1:])

        inputs = self._inputs(state)
        base = answer["teams"]
        active = [actor for row in base for actor in row]
        used = {str(uid) for uid, _ in active}
        bench = [row for row in inputs["roster"] if str(row[0]) not in used]
        units = active + bench
        teams, plans = {}, {}
        for i in range(len(active)):
            for j in range((i // 5 + 1) * 5, len(units)):
                swapped = units.copy()
                swapped[i], swapped[j] = swapped[j], swapped[i]
                rows = [swapped[k:k + 5] for k in range(0, len(active), 5)]
                key = signature(rows)
                if key in tried:
                    continue
                plans[key] = rows
                teams.update(zip(key, rows))
        if not plans:
            raise Unavailable("L1/L2 接力重打没有未试方案")
        scores = self._l1.pool(inputs, teams=list(teams.values()))["score"]
        values = dict(zip(teams, scores, strict=True))
        best = sorted(plans, key=lambda key: -sum(float(values[row]) for row in key))[:3]
        return dict(teams=plans[best[0]], relay_reserves=[plans[k] for k in best[1:]],
                    candidates=len(plans), source="l1l2", simulations=0)

    def _reward(self, state, stopped):
        started = monotonic()

        def check():
            if stopped.is_set():
                raise CancelledError()

        def value(inputs):
            check()
            if inputs["decision"] in ("mark", "role_mark") and not getattr(self, "_mark_ready", False):
                journey_mark.enable_reuse(self._l1, self.path)
                self._mark_ready = True
            return journey_mark.reward(self._l1, inputs, check)

        inputs = self._inputs(state)
        if inputs["decision"] == "relic":
            pick, evidence = self._relic_choice(value, inputs,
                                               compare_baseline=inputs.get("compare_relic_baseline", False))
        else:
            pick, evidence = value(inputs)
        if inputs["decision"] in ("mark", "role_mark"):
            evidence = dict(evidence, mark_inference_ms=round((monotonic() - started) * 1000),
                            mark_encounters=len(inputs.get("encounters", ())))
        if "alpha_snapshot_id" in inputs:
            evidence = dict(evidence, alpha_snapshot_id=inputs["alpha_snapshot_id"],
                            partial_inputs=bool(inputs.get("partial_inputs")))
        if inputs.get("excluded_characters") or inputs.get("excluded_options"):
            evidence = dict(evidence, excluded_characters=inputs["excluded_characters"],
                            excluded_options=inputs["excluded_options"])
        return pick, dict(evidence, source="l1l2", l1l2=pick, panels="account-reference-and-npc")

    @staticmethod
    def _relic_choice(value, state, *, compare_baseline=False):
        offers = []
        for index, variants in state["options"]:
            relics = [*state["relics"], state["relic_items"][index]]
            _, evidence = value(dict(state, options=[(index, variants)], relics=relics))
            offers.extend(evidence["decisions"])
        best = max(offers, key=lambda row: (row["points"], row["option"] == state["fallback"]))
        details = dict(decisions=offers, simulations=0)
        if compare_baseline:
            _, baseline = value(dict(state, options=state["options"][:1]))
            before, = baseline["decisions"]
            details["relic_baseline_points"] = before["points"]
            details["relic_baseline_battles"] = before.get("battles", ())
        return best["option"], details

    def evidence_key(self, advisor, names):
        portraits = advisor.portraits
        rows = portraits.get("sightings", ()) if isinstance(portraits, dict) else getattr(portraits, "sightings", ())
        resolved = set(names)
        panels = [{k: row[k] for k in ("name", "training", "ex_slots") if k in row}
                  for row in rows if row.get("name") in resolved]
        growth = advisor.account_growth
        if isinstance(growth, (str, Path)):
            path = Path(growth)
            try:
                stat = path.stat()
                growth = (str(path), stat.st_mtime_ns, stat.st_size)
            except OSError:
                growth = None
        return fingerprint((panels, growth))

    def road_tasks(self, area, count, levels):
        observed = Counter(levels)
        groups = self.reference["road"]
        counts = (count,) if count is not None and count >= len(levels) else (3, 4, 5)
        return tuple(quest for size in counts for quest, expected in groups.get(f"{area}/{size}", ())
                     if observed <= Counter(expected))

    @cached_property
    def _hard_and_boss_tasks(self):
        with ZipFile(self.path) as archive:
            data = json.loads(archive.read("forecast/encounters.json"))
        result = []
        for task in data["tasks"]:
            if task["kind"] not in ("hard", "boss"):
                continue
            panels = [data["enemy_rows"][str(slot["enemy_id"])]["panel"] for slot in task["slots"]]
            row = [task["wave"], task["kind"], task["area"]]
            if self.reference["quests"].get(str(task["quest"])) == row:
                result.append((task["quest"], row, Counter(p["level"] for p in panels),
                               len(panels), panels[0]["hp"] if len(panels) == 1 else None))
        return result

    @staticmethod
    def _task_in_area(row, kind, area):
        wave, tier, indexed_area = row
        return tier == KINDS[kind] and (indexed_area == area or
            kind == "extreme" and area == 4 and indexed_area == 5 and wave in SHARED_HARD_WAVES)

    def battle_tasks(self, inputs, kind, area, count, levels, enemy, maximum_hp):
        """Find supported tasks using only the observations present on the ready screen."""
        keys = inputs.enemy_stages.get(enemy, ())
        waves = {inputs.stages[key]["wave"] for key in keys}
        observed = Counter(levels)
        if count is not None and count < len(levels):
            count = None
        return tuple(quest for quest, row, expected, size, hp in self._hard_and_boss_tasks
                     if self._task_in_area(row, kind, area) and (count is None or size == count)
                     and observed <= expected and (not waves or row[0] in waves)
                     and (maximum_hp is None or maximum_hp == hp))

    def exact_task(self, inputs, stage, kind, area, mods=None):
        try:
            encounter = inputs._encounter(stage, mods or {})
        except MZQInputError:
            return None
        quest, wave = encounter["LabyrinthQuestId"], encounter["WaveGroupId"]
        row = self.reference["quests"].get(str(quest))
        if encounter["LabyrinthDifficulty"] == 5 and row and row[0] == wave and self._task_in_area(row, kind, area):
            return dict(wave=wave, quest_id=quest)
        return None

    def capture(self, advisor, names, borrowed, stage, kind, area, mods):
        """Capture a legal roster and the L1 panels available for offline scoring."""
        inputs = advisor.inputs
        try:
            if isinstance(stage, tuple):
                if (mods.get("labyrinth_difficulty", 5) != 5 or not stage
                        or any(not self._task_in_area(self.reference["quests"].get(str(q), (None, None, None)),
                                                      kind, area) for q in stage)):
                    raise Unavailable("候选任务不符合当前战斗和区域")
                if len(stage) == 1:
                    quest, = stage
                    wave, _, _ = self.reference["quests"][str(quest)]
                    encounter_state = dict(wave=wave, quest_id=quest)
                    stage = wave
                    mods = dict(mods, labyrinth_quest_id=quest)
                else:
                    encounter_state = dict(road_quests=stage)
                    stage = None
            else:
                encounter_state = self.exact_task(inputs, stage, kind, area, mods)
                if encounter_state is None:
                    raise Unavailable("任务与难度 5 的战场索引不符")
            bag = inputs._relics(mods.get("offline_relics", mods.get("verified_relics")))
            ids, ambiguous = {}, set()
            for name in names:
                try:
                    uid = inputs.unit_id(name)
                except MZQInputError:
                    continue
                if uid in ids:
                    ambiguous.add(uid)
                ids[uid] = name
            for uid in ambiguous:
                del ids[uid]
        except (MZQInputError, KeyError) as exc:
            raise Unavailable(str(exc)) from exc
        owned_count = bag["LabyrinthOwnedUnitsCount"]
        roster_partial = mods.get("offline_partial_roster", False) or len(ids) != len(names) or len(ids) != owned_count
        owned_count = max(owned_count, len(ids))
        required = min(5, owned_count) if kind == "normal" else 5
        if not ids or len(ids) < required:
            raise Unavailable(f"当前可确认角色不足 {required} 人")
        roster = [(str(uid), "npc" if name in borrowed else "account") for uid, name in sorted(ids.items())]
        state = dict(difficulty=5, growth="account", roster=roster, owned_count=owned_count,
                     relics=bag["LabyrinthRelicIds"], gold=bag["LabyrinthAlphaRupee"]) | encounter_state
        if snap := mods.get("alpha_snapshot"):
            state["alpha_snapshot_id"] = snap["snapshot_id"]
            state["alpha_combat"] = alpha_combat.encode(snap)
            if snap["status"] != "complete":
                state["partial_inputs"] = True
        if roster_partial or "offline_relics" in mods:
            state["partial_inputs"] = True
        try:
            state["l1_state"] = self._l1_opening(advisor, list(ids.values()), borrowed, mods, ids)
            if state["l1_state"].get("panel_sources", {}).get("growth") == "reference":
                state["partial_inputs"] = True
        except (MZQInputError, Unavailable, KeyError) as exc:
            state["l1_unavailable"] = str(exc)
        return Opening(state, {str(uid): name for uid, name in ids.items()}, mods, stage)

    def _l1_opening(self, advisor, names, borrowed, mods, ids):
        inputs = advisor.inputs
        try:
            growth = _read(advisor.account_growth, "account_growth") if advisor.account_growth is not None else {}
            growth = inputs._account(growth, mods)
        except MZQInputError:
            growth = None
        sources = {}

        def panels(team):
            return inputs.player_panels(team, mods, advisor.portraits, sources, player_cache=advisor._player_cache)

        try:
            rows = {player["unitId"]: player for player in panels(names)}
        except MZQInputError:
            # One invalid scan should not erase the other characters' observed builds.
            rows = {}
            for uid, name in ids.items():
                try:
                    rows[uid], = panels((name,))
                except MZQInputError:
                    continue
        estimated, unmatched, roster = [], [], []
        for uid in dict.fromkeys((*rows, *ids)):
            name, player = ids[uid], rows.get(uid)
            loan = name in borrowed
            expected = "npc" if loan else "owned"
            labels = self.reference["players"].get(str(uid), {})
            label = labels.get(fingerprint(player)) if player is not None else None
            if (label is not None and sources[uid]["ownership"] == expected and loan == (label == "npc")
                    and not player_observations_missing(player, sources[uid])):
                roster.append((str(uid), label))
                continue
            fallback = "npc" if loan else "account"
            if fallback in labels.values():
                roster.append((str(uid), fallback))
                estimated.append(name)
            else:
                unmatched.append(name)
        if unmatched and len(roster) < min(5, len(names)):
            raise Unavailable(f"{len(unmatched)} 个角色面板无法确认或与模型档不符")
        state = dict(roster=roster, growth="account")
        if growth is not None:
            growth_id = fingerprint({name: growth[name] for name in GROWTH_FIELDS})
            anchor = self.reference["growth"].get(growth_id)
            if anchor is None:
                state["account_growth"] = growth
            else:
                state["growth"] = anchor
        snap = mods.get("alpha_snapshot", {})
        if growth is None and snap.get("status") == "complete":
            state["reference_alpha_ids"] = snap["active_ids"]
        state["panel_sources"] = dict(reference=estimated, unavailable=unmatched,
                                      growth="reference" if growth is None else "observed")
        return state

    def nominate(self, opening, *, eligible=None):
        state = opening.state
        if eligible is not None:
            allowed = {uid for uid, name in opening.names.items() if name in eligible}
            state = dict(state, roster=[row for row in state["roster"] if str(row[0]) in allowed])
            if l1 := state.get("l1_state"):
                state["l1_state"] = dict(l1, roster=[row for row in l1["roster"] if str(row[0]) in allowed])
        return self._worker.submit(self._nominate, state)

    def nominate_single_reserves(self, opening, eligible, tried):
        return {"l1l2": self._worker.submit(self._l1_single_reserves, opening.state, set(eligible), frozenset(tried))}

    def _l1_single_reserves(self, state, eligible, tried):
        inputs = self._inputs(state)
        inputs["roster"] = [row for row in inputs["roster"] if str(row[0]) in eligible]
        if len(inputs["roster"]) < 5:
            return []
        policy = self._l1
        excluded = set(tried)
        reserves = []
        for proposal in policy.propose(inputs):
            team = proposal["team"]
            members = frozenset(uid for uid, _ in team)
            if len(members) == 5 and members not in excluded:
                reserves.append(team)
                excluded.add(members)
                if len(reserves) == 2:
                    return reserves

        runtime = import_module(type(policy).__module__)
        select_calibrated = (getattr(runtime, "select_calibrated", None)
                             or import_module(f"{self.package}.l2_journey_independent").select_calibrated)
        quests = _sample_tasks(state)
        openings = [policy.opening(inputs, quest) for quest in quests]
        battle = openings[0][1]
        count = comb(len(battle.pool), 5)
        if not count:
            return reserves
        prior = runtime.LineupPrior(battle, policy.forecast.cards, 5)
        teams = policy.candidates(battle, count if count <= 126 else 64, lineup=prior)
        scores = _pooled_forecast(policy.forecast.scores_many(openings, teams), quests, teams)
        high_pressure = battle.kind in ("hard", "boss")
        if high_pressure and len(teams) < count:
            extra = runtime.expand(battle, teams, scores[:, 0])
            if extra:
                added = _pooled_forecast(policy.forecast.scores_many(openings, extra), quests, extra)
                scores = np.concatenate((scores, added))
                teams.extend(extra)
        standard_count = len(teams)
        protected = _protected_teams(battle, prior) if high_pressure else set()
        if extra := sorted(protected.difference(teams)):
            added = _pooled_forecast(policy.forecast.scores_many(openings, extra), quests, extra)
            scores = np.concatenate((scores, added))
            teams.extend(extra)
        scores[:, 1] = runtime.formation_pace(scores[:, 1], prior.formation(teams))
        window = policy.forecast.v5.windows["hard_boss" if high_pressure else "road"]
        available = [i for i, team in enumerate(teams) if frozenset(uid for uid, _ in team) not in excluded]
        for _ in range(min(2 - len(reserves), len(available))):
            if not reserves:
                preferred = [i for i in available if i < standard_count]
            elif reserves[0] not in protected:
                preferred = [i for i in available if teams[i] in protected]
            else:
                preferred = []
            shortlist = preferred or available
            best = shortlist[select_calibrated(scores[shortlist], window)]
            reserves.append(teams[best])
            available.remove(best)
        return reserves

    def capture_relay(self, advisor, names, borrowed, stage, mods, *, area=5, team_count=3):
        opening = self.capture(advisor, names, borrowed, stage, "boss", area, mods)
        if len(opening.names) < 5 * team_count:
            raise Unavailable("首领缺少足够的接力角色")
        return opening

    def nominate_relay(self, opening, *, team_count=3, failed=()):
        if failed:
            ids = {name: str(uid) for uid, name in opening.names.items()}
            tried = {tuple(frozenset(ids[name] for name in row) for row in rows) for rows in failed
                     if all(name in ids for row in rows for name in row)}
            if tried:
                return self._worker.submit(self._relay_retry, opening.state, team_count, tried)
        return self._worker.submit(self._nominate, opening.state, relay_count=team_count)

    def reward_labels(self, advisor, owns, names):
        if advisor is None:
            raise Unavailable("账号成长资料尚未载入")
        inputs = advisor.inputs
        labels, excluded = {}, {}
        for name in sorted(names):
            try:
                uid = str(inputs.unit_id(name))
            except MZQInputError:
                excluded[name] = "角色版本无法唯一映射"
                continue
            owned = owns(name)
            label = "account" if owned else "npc"
            if owned is None:
                excluded[name] = "持有状态未确认"
            elif label not in self.reference["players"].get(uid, {}).values():
                excluded[name] = "缺少 L1 参考面板"
            else:
                labels[name] = (uid, label)
        if len({u for u, _ in labels.values()}) != len(labels):
            raise Unavailable("奖励候选包含同一角色的重复名称")
        return labels, excluded

    def capture_reward(self, advisor, owns, mods, decision, options, baseline, base, preferred, bag, encounters):
        names = set(base) | {name for _, variants in options for roster in variants for name in roster}
        labels, excluded = self.reward_labels(advisor, owns, names)
        inputs = advisor.inputs
        base_ids = [labels[name][0] for name in base if name in labels]
        # A missing bench member can be omitted from every option consistently.
        # A missing recruit or draft member invalidates that particular variant.
        missing_additions = excluded.keys() - set(base)
        choices, excluded_options = [], []
        for index, variants in options:
            kept = [tuple(sorted(labels[name] for name in roster if name in labels))
                    for roster in variants if missing_additions.isdisjoint(roster)]
            kept = list(dict.fromkeys(roster for roster in kept if roster))
            if kept:
                choices.append((index, kept))
            else:
                excluded_options.append(index)
        if decision == "opening" and baseline is not None and excluded_options and choices:
            baseline = next((i for i, (index, _) in enumerate(choices) if index == options[baseline][0]), 0)
        try:
            if decision == "opening":
                ledger = dict(items=dict(bag.items), members=0, coins=bag.gold)
            else:
                ledger = mods["verified_relics"]
            relics = inputs._relics(ledger)
        except (MZQInputError, KeyError) as exc:
            raise Unavailable(str(exc)) from exc
        state = dict(decision=decision, baseline=baseline, growth="account",
                     gold=relics["LabyrinthAlphaRupee"], relics=relics["LabyrinthRelicIds"],
                     preferred=[labels[name][0] for name in preferred if name in labels],
                     base_ids=base_ids, encounters=encounters, options=choices,
                     excluded_characters=excluded, excluded_options=excluded_options)
        if ((base and not base_ids) or not choices
                or (decision in ("mark", "role_mark") and excluded_options)):
            return dict(state, l1_unavailable="局部排除后没有足够的已核对名单或奖励变体")
        if snap := mods.get("alpha_snapshot"):
            state["alpha_snapshot_id"] = snap["snapshot_id"]
            state["alpha_combat"] = alpha_combat.encode(snap)
            if snap["status"] != "complete":
                state.update(partial_inputs=True, l1_state=dict(growth="account"))
                return state
        try:
            source = _read(advisor.account_growth, "account_growth") if advisor.account_growth is not None else {}
            growth = inputs._account(source, mods)
            anchor = self.reference["growth"].get(fingerprint({k: growth[k] for k in GROWTH_FIELDS}))
        except (MZQInputError, KeyError) as exc:
            if snap and snap["status"] == "complete":
                return dict(state, partial_inputs=True, reference_alpha_ids=snap["active_ids"],
                            growth_fallback=str(exc))
            return dict(state, l1_unavailable=str(exc))
        state["l1_state"] = dict(account_growth=growth) if anchor is None else dict(growth=anchor)
        return state

    def nominate_reward(self, state):
        stopped = Event()
        job = self._worker.submit(self._reward, deepcopy(state), stopped)
        return RewardNominations(job, stopped)

    def close(self):
        self._worker.shutdown(wait=False, cancel_futures=True)
