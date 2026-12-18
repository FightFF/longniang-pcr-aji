"""Use verified MZQ results to compare a group of tag-selected lineups."""
from __future__ import annotations

from concurrent.futures import Future
from copy import deepcopy
from dataclasses import dataclass
from threading import RLock, Thread
import time

from . import mzq_service
from .mzq_inputs import MZQInputError, MZQInputs, player_observations_missing


# Matches the full trace used by the CN replays. Result 0/1/2 is win/loss/timeout.
TRACE_STATS = 383
BATTLE_FPS = 60
MAX_ALTERNATIVES = 3
NEAR_FRAMES = 2 * BATTLE_FPS
REPLAY_SEEDS = (19, 31, 43)


class Incomparable(RuntimeError):
    """The decision must keep its tag-selected lineup."""

    status = "incomparable"

    @property
    def diagnostics(self):
        return {"status": self.status, "error": str(self)}


class ReviewServiceError(Incomparable):
    status = "service_error"


class ReviewTimeout(ReviewServiceError):
    status = "timeout"


def _simulate_batch(simulate, requests):
    try:
        responses = simulate(requests)
    except (mzq_service.MzqTimeout, TimeoutError) as exc:
        raise ReviewTimeout(str(exc)) from exc
    except (mzq_service.MzqError, OSError) as exc:
        raise ReviewServiceError(str(exc)) from exc
    if not isinstance(responses, list) or len(responses) != len(requests):
        raise ReviewServiceError("MZQ 返回的候选数不符")
    return responses


@dataclass(frozen=True)
class Result:
    win: bool
    frames: int
    damage: dict[str, int] | None
    falls: tuple[tuple[str, float], ...] | None = None
    recoveries: tuple[tuple[str, float], ...] | None = None
    hit_players: tuple[str, ...] = ()
    enemy_remaining_hp: int | None = None
    total_damage: int | None = None

    @property
    def time(self) -> float:
        return self.frames / BATTLE_FPS


def _enemy_slots(request, response) -> set[int]:
    expected, enemies = request.get("GuildEnemyList"), response.get("EnemyList")
    if (not isinstance(expected, list) or not expected or not isinstance(enemies, list)
            or any(type(enemy) is not int or enemy <= 0 for enemy in expected)):
        raise Incomparable("MZQ 缺少可核对的敌阵槽位")
    effects = {(770999901, 299900)}
    difficulty = request.get("LabyrinthDifficulty")
    if type(difficulty) is int and 1 <= difficulty <= 5:
        # CN labyrinth_enemy_parameter rows 770900101 through 770900501.
        effects.add((770900001 + 100 * difficulty, 299800))
    slots, unit_ids = [], set()
    for enemy in enemies:
        enemy_id = enemy.get("enemyid") if isinstance(enemy, dict) else None
        unit_id = enemy.get("unitId") if isinstance(enemy, dict) else None
        if type(enemy_id) is not int or type(unit_id) is not int or enemy_id <= 0 or unit_id <= 0:
            raise Incomparable("MZQ 敌阵含无效的 enemyid 或 unitId")
        unit_ids.add(unit_id)
        if enemy_id not in expected and (enemy_id, unit_id) in effects:
            effects.remove((enemy_id, unit_id))
        else:
            slots.append(enemy_id)
    if slots != expected:
        raise Incomparable(f"MZQ 返回的敌阵槽位与请求不符（请求 {expected}，返回 {slots}）")
    return unit_ids


def _remaining_enemy_hp(expected, slots):
    if not isinstance(slots, list) or len(slots) != len(expected):
        return None
    remaining = 0
    for enemy, row in zip(expected, slots, strict=True):
        if (not isinstance(row, list) or len(row) != 4
                or any(type(value) is not int for value in row)):
            return None
        enemy_id, hp, maximum, dead = row
        if enemy_id != enemy or hp < 0 or maximum <= 0 or dead not in (0, 1):
            return None
        if not dead:
            remaining += hp
    return remaining


def _result(request, response, by_id) -> Result:
    if not isinstance(response, dict) or response.get("Success") is not True:
        raise Incomparable("MZQ 未完成模拟")
    code, frames = response.get("Result"), response.get("BattleFrames")
    if type(code) is not int or code not in (0, 1, 2) or type(frames) is not int or frames <= 0:
        raise Incomparable("MZQ 胜负或耗时不可比较")
    validation = response.get("Validation")
    if isinstance(validation, dict) and validation.get("Checked") is True and validation.get("Ok") is not True:
        raise Incomparable("MZQ 响应自检失败")
    settings = request.get("Settings") or {}
    seed = response.get("CurrentSeed")
    if settings.get("UseFixedRandomSeed") is True and (type(seed) is not int or seed != settings.get("RandomSeed")):
        raise Incomparable("MZQ 返回的种子与请求不符")

    requested = request.get("PlayerList")
    players = response.get("PlayerList")
    if not isinstance(requested, list) or not isinstance(players, list):
        raise Incomparable("MZQ 缺少候选队角色身份")
    requested_ids = [u.get("unitId") if isinstance(u, dict) else None for u in requested]
    returned_ids = [u.get("unitId") if isinstance(u, dict) else None for u in players]
    if (not all(type(uid) is int and uid > 0 for uid in (*requested_ids, *returned_ids))
            or sorted(by_id) != sorted(requested_ids) or sorted(requested_ids) != sorted(returned_ids)):
        raise Incomparable("MZQ 返回的角色与候选队不符")
    enemy_ids = _enemy_slots(request, response)
    remaining = _remaining_enemy_hp(request["GuildEnemyList"], response.get("RelayEnd"))
    evidence = dict(enemy_remaining_hp=remaining)
    stats = response.get("Stats")
    if stats is None:
        return Result(code == 0, frames, None, **evidence)
    if not isinstance(stats, dict):
        raise Incomparable("MZQ 统计格式错误")
    values = stats.get("PlayerDamageList")
    damage = None
    if isinstance(values, list) and len(values) == len(by_id) and all(type(v) is int and v >= 0 for v in values):
        damage = {by_id[uid]: value for uid, value in zip(returned_ids, values)}
    total_damage = stats.get("TotalDamage")
    if type(total_damage) is int and total_damage >= 0:
        evidence["total_damage"] = total_damage
    elif damage is not None:
        evidence["total_damage"] = sum(damage.values())
    hits = stats.get("HitTraceEvents")
    if hits is None or request.get("CalcStats") != TRACE_STATS:
        return Result(code == 0, frames, damage, **evidence)
    if not isinstance(hits, list):
        raise Incomparable("MZQ 伤害轨迹格式错误")

    # Hit events contain post-hit HP. They can show a fall or a later recovery,
    # but contain no completeness marker or final player state.
    transitions = []
    for hit in hits:
        if not isinstance(hit, dict):
            raise Incomparable("MZQ 伤害轨迹格式错误")
        target, frame, hp = hit.get("TargetUnitId"), hit.get("Frame"), hit.get("RemainingHp")
        if type(target) is not int or type(frame) is not int or type(hp) is not int or not 0 <= frame <= frames:
            raise Incomparable("MZQ 伤害轨迹缺少有效角色、时间或血量")
        if target in by_id and target not in enemy_ids:
            transitions.append((frame, target, hp))
    if not transitions:
        return Result(code == 0, frames, damage, **evidence)
    hit_players = tuple(sorted({by_id[target] for _, target, _ in transitions}))
    falls, recoveries, down = [], [], set()
    for frame, target, hp in sorted(transitions, key=lambda row: row[0]):
        event = by_id[target], frame / BATTLE_FPS
        if hp <= 0 and target not in down:
            falls.append(event)
            down.add(target)
        elif hp > 0 and target in down:
            recoveries.append(event)
            down.remove(target)
    return Result(code == 0, frames, damage, tuple(falls), tuple(recoveries), hit_players, **evidence)


def brief(result: Result) -> dict:
    return {"win": result.win, "sec": result.time, "deaths": None,
            "observed_falls": result.falls, "observed_recoveries": result.recoveries,
            "hit_players": result.hit_players, "enemy_remaining_hp": result.enemy_remaining_hp,
            "total_damage": result.total_damage}


def _falls_comparable(base: Result, candidate: Result) -> bool:
    return (base.falls is not None and candidate.falls is not None
            and len(candidate.hit_players) >= len(base.hit_players))


class Advisor:
    def __init__(self, inputs, *, portraits=None, account_growth=None):
        self.inputs = inputs
        self.portraits = portraits
        self.account_growth = account_growth
        self._player_cache = {}

    def knows(self, name: str | None) -> bool:
        return bool(name) and self.inputs.knows(name)

    def stage(self, enemy: str | None, area: int | None, *, levels=(), maximum_hp=None):
        return self.inputs.stage(enemy, area, levels=levels, maximum_hp=maximum_hp) if enemy else None

    def _prepare(self, teams, stage, mods, trace, *, diagnostics=None, allow_partial=False, use_observed_ex=False,
                 relay=False, require_observed=False, allow_pending_rf=False):
        teams = [list(names) for names in teams]
        mods = mods or {}
        requests = []
        identities = []
        player_sources = []
        context = None
        minimum = 1 if allow_partial else 5
        verified_rf = mzq_service.verified_relay_rf() if relay else mzq_service.verified_rf()
        try:
            for names in teams:
                if not minimum <= len(names) <= 5 or len(set(names)) != len(names) or not all(self.knows(name) for name in names):
                    raise Incomparable("候选队角色数量、版本或占用无法确认")
                by_uid = {self.inputs.unit_id(name): name for name in names}
                identities.append(by_uid)
                evidence = {} if diagnostics is not None or require_observed else None
                options = dict(portraits=self.portraits, account_growth=self.account_growth,
                               use_observed_ex=use_observed_ex, diagnostics=evidence, player_cache=self._player_cache)
                try:
                    request = self.inputs.build(names, stage, mods, verified_rf=verified_rf, **options)
                except MZQInputError as exc:
                    if not allow_pending_rf or exc.field != "players.rf_coverage":
                        raise
                    panels = self.inputs.player_panels(names, mods, self.portraits, {},
                                                       use_observed_ex=use_observed_ex, player_cache=self._player_cache)
                    attempted = mzq_service.attempted_rf(relay=relay)
                    pending = {rule for rule, *_ in self.inputs.rf_requirements(panels) if rule not in attempted}
                    request = self.inputs.build(names, stage, mods, verified_rf=verified_rf | pending, **options)
                conditions = {key: value for key, value in request.items() if key != "PlayerList"}
                if context is not None and conditions != context:
                    raise Incomparable("同组候选生成时对局条件发生变化")
                context = conditions
                players = request["PlayerList"]
                if require_observed:
                    missing = []
                    for player in players:
                        uid = player["unitId"]
                        fields = player_observations_missing(player, evidence["players"][uid])
                        if fields:
                            missing.append(f"{by_uid[uid]}({', '.join(fields)})")
                    if missing:
                        raise Incomparable("提案阵容缺少实扫练度：" + "、".join(missing))
                if use_observed_ex and any(p.get("exEquipSubs") for p in players):
                    players = mzq_service.client_players(players, self.inputs.cn["subs"], relay=relay)
                requests.append(dict(request, PlayerList=players, CalcStats=TRACE_STATS if trace else 1))
                if evidence is not None:
                    player_sources.append(evidence.get("players", {}))
        except (MZQInputError, mzq_service.MzqError) as exc:
            raise Incomparable(str(exc)) from exc
        if diagnostics is not None:
            diagnostics.update(requests=requests, player_sources=player_sources, replay_seeds=[])
        return requests, identities

    @staticmethod
    def _simulate(requests, identities):
        responses = _simulate_batch(mzq_service.simulate_many, requests)
        return [_result(request, response, by_id)
                for request, response, by_id in zip(requests, responses, identities)]

    def run_many(self, teams, stage, mods, *, trace=True) -> list[Result]:
        return self._simulate(*self._prepare(teams, stage, mods, trace))

    def prepare_review(self, teams, stage, mods, *, diagnostics=None, use_observed_ex=False, require_observed=False):
        """Capture at most two same-size teams for a single-seed background check."""
        teams = list(dict.fromkeys(tuple(sorted(team)) for team in teams))
        if not 1 <= len(teams) <= 2 or len({len(team) for team in teams}) != 1:
            raise Incomparable("后台复核需要一到两支等人数队伍")
        return self._prepare(teams, stage, mods, trace=False, diagnostics=diagnostics, allow_partial=True,
                             use_observed_ex=use_observed_ex or require_observed, require_observed=require_observed)

    def prepare_relay_review(self, plans, stage, mods, caps, *, require_observed=False, diagnostics=None):
        plans = list(dict.fromkeys(tuple(tuple(sorted(team)) for team in rows) for rows in plans))
        team_count = len(plans[0]) if plans else 0
        if (not 1 <= len(plans) <= 2 or team_count not in (2, 3)
                or any(len(rows) != team_count or any(len(team) != 5 for team in rows)
                       or len({name for team in rows for name in team}) != 5 * team_count for rows in plans)):
            raise Incomparable("接力复核需要一到两套队数相同且互不占用的两队或三队阵容")
        requests, ids = self._prepare([team for rows in plans for team in rows], stage, mods, trace=False,
                                      use_observed_ex=True, relay=True, require_observed=require_observed,
                                      diagnostics=diagnostics)
        return requests, ids, caps

    def probe_missing_rf(self, teams, stage, mods, *, relay):
        verified = mzq_service.verified_relay_rf() if relay else mzq_service.verified_rf()
        if not verified:
            return None
        checked = verified | mzq_service.attempted_rf(relay=relay)
        pairs = {}
        fallback = None
        variants, rules = (self.inputs.cn[key] for key in ("skills", "rf"))
        for team in dict.fromkeys(tuple(team) for team in teams):
            try:
                uids = [self.inputs.unit_id(name) for name in team]
                if not any((uid, skill, replacement) not in checked
                           for uid in uids for skill in variants.get(uid, {}).values()
                           for replacement, _, _ in rules.get(skill, ()) if replacement):
                    continue
                (request,), _ = self._prepare([team], stage, mods, trace=True, allow_partial=True,
                                              use_observed_ex=True, relay=relay, allow_pending_rf=True)
            except Incomparable as exc:
                if not isinstance(exc.__cause__, MZQInputError):
                    raise
                continue
            except MZQInputError:
                continue
            for player in request["PlayerList"]:
                pairs.update(self.inputs.rf_probe_pairs(player, checked))
            if pairs and fallback is None:
                fallback = request
        return mzq_service.probe_rf(pairs, relay=relay, fallback=fallback) if pairs else None

    def review_eligible(self, names, stage, mods, *, relay):
        eligible, blocked = set(), {}
        for name in names:
            try:
                self._prepare([[name]], stage, mods, trace=False, use_observed_ex=True, relay=relay,
                              allow_partial=True, allow_pending_rf=True)
            except Incomparable as exc:
                blocked[name] = str(exc)
            else:
                eligible.add(name)
        return eligible, blocked

    @staticmethod
    def _simulate_relay(requests, identities, caps, *, team_count=3):
        with mzq_service.relay_simulator() as simulate:
            return Advisor._run_relay(requests, identities, caps, simulate, team_count=team_count)

    @staticmethod
    def _run_relay(requests, identities, caps, simulate, *, team_count=3):
        if team_count not in (2, 3) or not requests or len(requests) % team_count or len(requests) != len(identities):
            raise Incomparable("MZQ 接力复核需要完整的候选阵容")
        paths = [[] for _ in range(len(requests) // team_count)]
        caps = [list(row) for row in caps]
        for i in range(team_count):
            active = [k for k, path in enumerate(paths) if not path or not path[-1]["win"]]
            if not active:
                break
            pending = {}
            for k in active:
                offset = team_count * k + i
                request = requests[offset]
                previous = paths[k][-1]["remaining"] if paths[k] else caps
                seed = request["Settings"]["RandomSeed"] + 73 * i
                payload = dict(request, Settings=dict(request["Settings"], RandomSeed=seed), CalcStats=0,
                               NeedOnceResult=False, LabyrinthRelayStartHp=previous)
                pending.setdefault((tuple(identities[offset]), tuple(map(tuple, previous))), (payload, identities[offset], []))[2].append(k)
            replies = _simulate_batch(simulate, [r for r, _, _ in pending.values()])
            for (request, ids, positions), reply in zip(pending.values(), replies, strict=True):
                result = _result(request, reply, ids)
                start, end = reply.get("RelayStart"), reply.get("RelayEnd")
                if not isinstance(start, list) or not isinstance(end, list):
                    missing = "、".join(key for key in ("RelayStart", "RelayEnd")
                                       if not isinstance(reply.get(key), list))
                    raise Incomparable(f"第 {i + 1} 队缺少 {missing}，无法继承敌方血量。"
                                       f"请核对接力版 MZQ：{mzq_service.relay_status()['exe']}")
                if (any(not isinstance(row, list) or len(row) != 4 for row in (*start, *end))
                        or [[e, hp] for e, hp, _, _ in start] != request["LabyrinthRelayStartHp"]
                        or [[e, cap] for e, _, cap, _ in start] != caps
                        or [[e, cap] for e, _, cap, _ in end] != caps
                        or any(type(hp) is not int or not 0 <= hp <= cap or (not old[1] and hp)
                               for old, (_, hp, cap, _) in zip(start, end, strict=True))):
                    raise Incomparable("MZQ 接力槽位、入场剩余血量或死亡状态不符")
                sample = dict(win=result.win, sec=result.time, remaining=[[e, hp] for e, hp, _, _ in end])
                if not result.win and not any(hp for _, hp in sample["remaining"]):
                    raise Incomparable("接力未通关却未返回任何敌方剩余血量")
                for k in positions:
                    paths[k].append(sample)
        return [dict(win=path[-1]["win"], sec=sum(row["sec"] for row in path), rows=path) for path in paths]

    def compare(self, teams, stage, mods, *, diagnostics=None):
        """Compare tag-eligible lineups; the first is the tag-selected lineup."""
        try:
            comparison = self._compare(teams, stage, mods, diagnostics=diagnostics)
        except Incomparable as exc:
            # An empty dict tells callers there is no prepared request to log.
            if diagnostics:
                diagnostics["status"] = exc.status
            raise
        if diagnostics is not None:
            diagnostics["status"] = "all_failed" if comparison[1] == "no_win" else "ok"
        return comparison

    def _compare(self, teams, stage, mods, *, diagnostics):
        requests, identities = self._prepare(teams, stage, mods, trace=True, diagnostics=diagnostics)
        settings = (requests[0].get("Settings") or {}) if requests else {}
        if settings.get("UseFixedRandomSeed") is not True or type(settings.get("RandomSeed")) is not int:
            raise Incomparable("MZQ 编队比较缺少可核对的共同种子")
        results = self._simulate(requests, identities)
        winners = [i for i, result in enumerate(results) if result.win]
        if len(winners) <= 1:
            return (winners[0], "only_win", results, {}) if winners else (0, "no_win", results, {})

        reference = winners[0]
        base = results[reference]
        contenders = [i for i in winners[1:] if base.falls is None or results[i].falls is None
                      or len(results[i].falls) <= len(base.falls)]
        if not contenders:
            return reference, "observed_extra_fall", results, {}
        ordered = sorted([reference, *contenders], key=lambda i: results[i].frames)
        fastest, second = ordered[:2]
        lead = results[second].frames - results[fastest].frames
        if lead > NEAR_FRAMES:
            if fastest == reference:
                return reference, "tag_fastest_win", results, {}
            candidate = results[fastest]
            if _falls_comparable(base, candidate) and not (base.falls or candidate.falls):
                return fastest, "clear_speed_gain", results, {}

        seeds = [seed for seed in REPLAY_SEEDS if seed != settings["RandomSeed"]][:2]
        replay_requests = [
            {**request, "Settings": {**request["Settings"], "RandomSeed": seed}}
            for seed in seeds for request in requests
        ]
        if diagnostics is not None:
            diagnostics["replay_seeds"] = seeds
        rerun = self._simulate(replay_requests, identities * len(seeds))
        replays = {seed: rerun[i:i + len(results)] for seed, i in zip(seeds, range(0, len(rerun), len(results)))}
        rounds = [results, *replays.values()]
        stable = [i for i in winners if all(row[i].win for row in replays.values())]
        if not stable:
            return 0, "replay_kept_tags", results, replays
        reference = stable[0]
        base = results[reference]
        faster = [
            i for i in stable[1:] if results[i].frames < base.frames
            and (base.falls is None or results[i].falls is None or len(results[i].falls) <= len(base.falls))
            and all(
                _falls_comparable(row[reference], row[i])
                and len(row[i].falls) <= len(row[reference].falls) and row[i].frames < row[reference].frames
                for row in replays.values())
        ]
        if not faster:
            reason = "replay_stable_win" if reference else "replay_kept_tags"
            return reference, reason, results, replays
        chosen = min(faster, key=lambda i: (sum(row[i].frames for row in rounds), i))
        return chosen, "replay_speed_gain", results, replays

    def predict_shares(self, names, stage, mods):
        result, = self.run_many([names], stage, mods, trace=False)
        total = sum((result.damage or {}).values())
        return {name: damage / total for name, damage in result.damage.items()} if total else {}


class ReviewQueue:
    """One independent MZQ check per run at a time. The owner polls completed evidence."""

    def __init__(self, *, timeout=60):
        self._pending = None
        self._lock = RLock()
        self._running = False
        self._timeout = timeout

    def submit(self, state_id, prepared, *, relay=False):
        return self.submit_job(state_id, prepared, relay=relay) is not None

    def submit_job(self, state_id, prepared, *, relay=False, team_count=3):
        with self._lock:
            self._expire()
            if self._pending is not None and self._pending[1].diagnostics["status"] != "timeout":
                return None
            inputs = deepcopy(prepared)
            future = ReviewJob(self._wait_expired)
            self._pending = state_id, future, time.monotonic() + self._timeout, inputs, relay, team_count
            if not self._running:
                self._running = True
                Thread(target=self._verify, daemon=True, name="mzq-review").start()
            return future

    def _expire(self):
        if self._pending is not None:
            _, future, deadline, *_ = self._pending
            if time.monotonic() >= deadline:
                self._wait_expired(future)

    def _wait_expired(self, future):
        with self._lock:
            if not future.done():
                future.fail(ReviewTimeout("等待 MZQ 裁决超时"))

    def _verify(self):
        while True:
            with self._lock:
                self._expire()
                if self._pending is None or self._pending[1].done():
                    self._running = False
                    return
                _, future, _, inputs, relay, team_count = self._pending
            error = None
            try:
                result = (Advisor._simulate_relay(*inputs, team_count=team_count) if relay
                          else Advisor._simulate(*inputs))
                won = any(row["win"] if relay else row.win for row in result)
            except Exception as exc:
                error = exc
            with self._lock:
                self._expire()
                if future.done():
                    continue
                if error is not None:
                    future.fail(error)
                else:
                    future.diagnostics["status"] = "ok" if won else "all_failed"
                    future.set_result(result)

    def poll(self):
        with self._lock:
            self._expire()
            if self._pending is None or not self._pending[1].done():
                return None
            state_id, future, *_ = self._pending
            self._pending = None
        if error := future.exception():
            return state_id, (), str(error)
        return state_id, tuple(future.result()), None


class ReviewJob(Future):
    """The legacy outcomes or exception, with a classified verdict in diagnostics."""

    def __init__(self, on_timeout):
        super().__init__()
        self._on_timeout = on_timeout
        self.diagnostics = {"status": "pending"}
        self.set_running_or_notify_cancel()

    def result(self, timeout=None):
        try:
            return super().result(timeout)
        except TimeoutError:
            self._on_timeout(self)
            raise

    def fail(self, error):
        details = error.diagnostics if isinstance(error, Incomparable) else dict(status="service_error", error=str(error))
        self.diagnostics.update(details)
        self.set_exception(error)


def load(data_dir, *, portraits=None, account_growth=None, prewarm=True) -> Advisor | None:
    try:
        inputs = MZQInputs.load(data_dir)
    except (OSError, ValueError, KeyError):
        return None
    if prewarm:
        mzq_service.prewarm()
    return Advisor(inputs, portraits=portraits, account_growth=account_growth)
