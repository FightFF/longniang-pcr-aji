"""战斗估算：按公主连结的战斗公式和主数据库里的技能动作，推演一队人打一关会怎样——谁在第几秒倒、多久打完。

使用国服技能循环和资源里的动画、生效时间，缺失的动画仍用估计值。
暴击按期望值算，未实现的技能动作记在 skipped。结果需拿真机记录对照。

公式（社区公开的）：
  技能基础伤害 = v1 + v2×技能等级 + (v3 + v4×技能等级)×攻击力，普攻基础伤害 = 攻击力；
  防御倍率 = (100 + min(贯通, 防御)) ÷ (100 + 防御)，基础暴击 ×2，暴击率 = 暴击值 × 0.05% × 攻方等级 ÷ 守方等级；
  TP：每次行动 +90 ×(1 + TP上升%)；挨打 + 500 × 伤害 ÷ 最大生命 ×(1 + TP上升%)；满 1000 放 UB，放完剩 1000 × TP消耗减轻%；
  回复 = (v2 + v3×等级 + (v4 + v5×等级)×攻击力) × (1 + 回复量上升%)；吸血 = 伤害 × 吸血值 ÷ (吸血值 + 守方等级 + 100)。
和现成的开源模拟器 PCRCalculator（GitHub acygen/PCRCalculator，公开的是 2020 年 8 月的脚本）对过：防御、暴击率、每次行动 +90、
挨打 500 × 伤害 ÷ 最大生命、行动的节奏（等前摇 → 出手 → 再等下一个动作的前摇，加速时前摇除以倍率）都一样；开场固定等 2.5 秒是照它改的。

这里的“秒”是游戏里的秒（战斗画面右上角计时器走的秒），一场最多 90 秒。
真机是 4 倍速，而且放 UB 动画时计时器是停的，所以现实时间和它对不上：一场 90 秒的战斗现实里可以是 25 秒，也可以是 90 多秒（全看放了多少次 UB）。
"""
from __future__ import annotations

import json
import random
from heapq import heappop, heappush
from dataclasses import dataclass, field
from itertools import count
from math import floor, isfinite, sqrt
from pathlib import Path
from typing import Any

from . import alpha_combat, knight, labyrinth_env, mastery, relic_combat
from .abilities import formation_damage
from .battle_clock import TP_CAP, grant_action_tp, next_actor_action, run_cut_in, spend_ub_tp
from .battle_damage import defense_multiplier, log_barrier_hit
from .battle_panels import apply_growth, prepare_player_base, prepare_summon_base
from .battle_projectiles import normal_impact_frames
from .battle_skill_actions import hp_branch_children, plan_skill_actions

ANIM_ATTACK = 0.6          # 普通攻击出手以后到下一个动作开始前摇之间占的时间（估的）
ANIM_SKILL = 1.0           # 技能的
ANIM_UB = 0.3              # UB 的（跳过动画时很短）
ANIM_ENEMY = 1.0           # 敌人的：两次出手之间除了前摇还隔多久（估的；拿真机 31 场的胜负对过，见 advisor.py 开头）
FIRST_WAIT = 2.5           # 开场入场基础等待（采用 PCRCalculator 的 2.5 秒）
ALLY_OPENING_PAUSE = 2.75  # 黎明界实机计时：入场后还有一段等待，首轮普通行动约在第 6 秒结算
FIRST_PLUS_CAST = True     # 第一个动作是不是还要再等它自己的前摇（和真机对下来，算上更接近）
ALLY_MOVE_SPEED = 450.0   # 国服角色 move_speed，入场和回位按匀速近似
KNOCK_RECOVERY = 0.6     # 击飞或击退的动作停顿，暂用估值
TP_HIT = 500.0
MOB_TP_RATE = 0.2          # 小怪普攻的估计值，技能使用动作数据中的受击 TP 系数
ALL_RANGE = 2160
ELEMENT_TARGETS = dict(enumerate(knight.ELEMENTS, 14001))
MARK_TARGETS = {13195: 195, 13196: 196}
ATTACK_TYPE_TARGETS = {20: "phys", 21: "magic"}
DOT_CONDITIONS = {500: (2,), 501: (3,), 502: (1,), 503: (4,), 504: (5,), 511: (3, 5), 512: (1, 4)}
AURA = {1: "atk", 2: "pdef", 3: "matk", 4: "mdef", 5: "dodge", 6: "crit", 7: "mcrit", 8: "tpup", 9: "ls", 11: "cdmg", 12: "mcdmg", 13: "acc",
        14: "taken_crit", 15: "taken", 16: "taken_p", 17: "taken_m", 18: "dealt_p", 19: "dealt_m"}
INCOMING_DAMAGE_STATS = {"taken", "taken_p", "taken_m", "taken_crit"}
BARRIER_KIND = {1: "phys", 2: "magic", 3: "phys", 4: "magic", 5: "both", 6: "both"}
ABSORB_BARRIER = {3, 4, 6}
CC_IMMUNE_BOSS = True
ENEMY_REACH = 50.0         # 敌人打“某个人和她周围”的技能：范围外再多够得到这么远（真机上 335 打得到、362 打不到，见 _targets）


def _is_debuff(stat: str, value: float) -> bool:
    return value > 0 if stat in INCOMING_DAMAGE_STATS else value < 0


def _proportional_damage(target: Actor, basis: int, values: list[float], level: int) -> float:
    hp = {1: target.max_hp, 3: target.base_max}.get(basis, target.hp)
    rate, per_level, cap = values[:3]
    damage = hp * (rate + per_level * level) / 100.0
    return min(cap, damage) if cap > 0 else damage


@dataclass
class StatusDamage:
    amount: float
    until: float
    source: Actor
    growth: float = 0.0


@dataclass
class Actor:
    side: int
    name: str
    lv: int
    st: dict[str, float]
    atk_type: str
    range: float
    cast: float
    pats: list[dict[str, Any]]
    sk: dict[str, Any]
    slv: dict[str, int] | None = None                 # 敌人：每个技能的等级；我方 None = 都等于自己的等级
    boss: bool = False
    x: float = 0.0
    hp: float = 0.0
    max_hp: float = 0.0
    tp: float = 0.0
    idx: int = 0
    next_time: float = 0.0
    next_code: Any = None
    dead_at: float | None = None
    stun_until: float = 0.0
    entry_ready: float = FIRST_WAIT
    normal_ready: float = 0.0  # 入场后首个普通行动可以开始的时刻
    standby_at: float | None = None
    motion_return: tuple[float, float] | None = None
    invuln_until: float = 0.0
    taunt_until: float = 0.0
    buffs: list[list[Any]] = field(default_factory=list)      # [属性, 数值, 是不是百分比, 到期时间]
    barriers: list[list[Any]] = field(default_factory=list)   # [抵御的伤害类型, 剩余量, 到期时间, 屏障种类]
    dots: list[list[Any]] = field(default_factory=list)       # [每跳数值, 到期时间, 回复或领域类型, 来源]
    status_dots: dict[int, StatusDamage] = field(default_factory=dict)
    dot_vulnerability: tuple[float, float, float] = (0.0, 0.0, 0.0)  # 增伤百分比、到期时间、单跳上限
    heal_inhibits: dict[int, tuple[float, float]] = field(default_factory=dict)
    adaptive_fields: list[tuple[float, float, Actor]] = field(default_factory=list)
    speeds: list[list[float]] = field(default_factory=list)   # [倍率, 到期时间]
    speed_fields: list[tuple[float, float, float, float]] = field(default_factory=list)  # 中心、半径、倍率、到期时间
    cuts: dict[tuple[int, int], tuple[str, float, float]] = field(default_factory=dict)
    front_guard_until: float = 0.0
    front_guard_pct: float = 0.0
    dealt: float = 0.0
    taken: float = 0.0
    healed: float = 0.0
    ub_count: int = 0
    ub_tp_refunds: dict[int, float] = field(default_factory=dict)
    ub_ready_after: float = 0.0
    action_id: int = 0
    relic_tp_charges: int = 0
    relic_tp_hits: set[tuple[int, int, int]] = field(default_factory=set)
    haste: float = 0.0                                # 可以叠加的加速（遗物给的），直接加在倍率上
    hastes: list[list[float]] = field(default_factory=list)   # 技能给的“额外”加速（动作 83）：[加多少, 到期时间, 是哪个动作给的]
    counters: dict[int, int] = field(default_factory=dict)    # 技能计数（动作 45 加一；“第一次放才有的效果”靠它判断）
    marks: dict[int, list[float]] = field(default_factory=dict)   # 特殊标记（动作 35）：标记编号 → [层数, 到期时间]
    untargetable_mark: int = 0
    base_max: float = 0.0                             # 原本的最大生命（没被降的时候）
    hp_downs: list[list[float]] = field(default_factory=list)  # 被降了多少最大生命：[降多少, 到期时间]
    mastery: dict = field(default_factory=dict)
    first_action_tp: float = 0.0
    death_ward: tuple[float, float, Actor] | None = None  # expiry, recovery base at grant, caster
    lethal_skill_used: bool = False
    harmonized_until: float = 0.0
    hit_mark: tuple[int, int, float, float] | None = None  # id, max stacks, mark duration, trigger expiry
    pattern_index: int = 0
    hp_phase: tuple[float, str] | None = None
    countering: bool = False
    uid: int = 0                                      # 角色编号（“队里有某某时”这种条件要用）

    summoner: Actor | None = None
    summon_id: int = 0
    summon_action_id: int = 0

    @property
    def alive(self) -> bool:
        return self.dead_at is None and (self.summoner is None or self.summoner.alive)

    @property
    def formation_owner(self) -> Actor:
        actor = self
        while actor.summoner is not None and actor.summoner.side == actor.side:
            actor = actor.summoner
        return actor

    def stat(self, key: str, t: float) -> float:
        base = float(self.st.get(key, 0.0))
        add = pct = 0.0
        for k, v, is_pct, until in self.buffs:
            if k == key and until > t:
                if is_pct:
                    pct += v
                else:
                    add += v
        val = base * (1 + pct / 100.0) + add
        # 攻击力被降到 0 以下按 0 算（游戏里不会是负的）。以前没有这一条：带降魔攻的角色打幽灵领主时，推演里它的魔攻成了 -23080，
        # “按魔攻加成的比例伤害”跟着变成负数，等于它的 UB 完全不疼
        # TP上升量可以被清零；此时仍回复基础TP，回TP不会变成扣TP。
        return max(0.0, val) if key in ("atk", "matk", "tpup") else val

    def mod(self, key: str, t: float) -> float:
        """taken / dealt 这类“百分比修正”的合计（%）。"""
        return sum(v for k, v, _p, until in self.buffs if k == key and until > t)

    def speed(self, t: float) -> float:
        up, down = 1.0, 1.0                              # 同类的加速 / 减速不叠加：取最大的加速、最狠的减速
        for m, until in self.speeds:
            if until > t:
                if m >= 1:
                    up = max(up, m)
                else:
                    down = min(down, m)
        for center, radius, multiplier, until in self.speed_fields:
            if until > t and abs(self.x - center) <= radius:
                up = max(up, multiplier)
        raw = up * down + self.haste + sum(h[0] for h in self.hastes if h[1] > t)
        # The acceleration above +100% is compressed in percentage points.
        return 2 + sqrt((raw - 2) * 100) / 100 if raw > 2 else max(0.1, raw)

    def apply_speed(self, rate: float, until: float, now: float) -> None:
        # Different strengths retain separate durations; the opposite sign is cleared.
        active = [s for s in self.speeds if s[1] > now and (s[0] >= 1) == (rate >= 1)]
        until = max([until] + [s[1] for s in active if s[0] == rate])
        self.speeds = [s for s in active if s[0] != rate]
        self.speeds.append([rate, until])

    def level_of(self, code: str) -> int:
        if self.slv is None:
            return self.lv
        return int(self.slv.get(code) or self.slv.get("ub") or self.lv)


@dataclass
class Result:
    win: bool
    time: float                       # 打完用的秒数（没打完 = 时限）
    deaths: list[tuple[str, float]]   # 我方谁在第几秒倒下
    left: float                       # 敌人还剩多少血（占总血量的比例）
    alive: int                        # 我方最后还站着几个
    dealt: dict[str, float]           # 我方伤害报告口径，包含最后一击的溢出
    taken: dict[str, float]           # 我方每个人挨的伤害（扣完防御）
    enemy_ub: list[float]             # 敌人每次放 UB 的时间
    skipped: dict[int, int]           # 没推演的动作类型 → 次数
    note: str = ""
    enemy_hp: tuple[float, ...] = ()   # 关卡原始槽位的实际剩余 HP，包括已退场敌人

    @property
    def lost(self) -> bool:
        return not self.win


@dataclass
class UnionBurstDamage:
    caster: Actor
    total: dict[int, tuple[float, float]] = field(default_factory=dict)
    before_action: dict[int, tuple[float, float]] = field(default_factory=dict)


class Data:
    def __init__(self, src: Path | str | dict[str, Any]):
        d = src if isinstance(src, dict) else json.loads(Path(src).read_text(encoding="utf-8"))
        self.units: dict[str, Any] = d["units"]
        self.attrs = d.get("attrs", {})
        if not isinstance(src, dict):
            catalog = Path(src).with_name("characters.json")
            if catalog.is_file():
                self.attrs = json.loads(catalog.read_text(encoding="utf-8")).get("attrs", {})
        self.eunits: dict[str, Any] = d["eunits"]
        self.stages: dict[str, Any] = d["stages"]
        self.summons = d.get("summons", {})
        self.timing = d.get("action_timing", {})
        self.enemy_timing = d.get("enemy_action_timing", {})
        self.summon_timing = d.get("summon_action_timing", {})
        self.normal_projectile_trial = {}
        self.spine_geometry_trial = {}
        self.ex_passives = {}
        self.training = {}
        if not isinstance(src, dict):
            summon_file = Path(src).with_name("battle_summons.json")
            if summon_file.is_file():
                self.summons = json.loads(summon_file.read_text(encoding="utf-8"))
            passives = Path(src).with_name("ex_test_passives.json")
            if passives.is_file():
                self.ex_passives = json.loads(passives.read_text(encoding="utf-8"))
            timing_file = Path(src).with_name("battle_timing.json")
            if timing_file.is_file():
                timing = json.loads(timing_file.read_text(encoding="utf-8"))
                if timing["cn_master_sha256"] == d.get("player_database_sha256"):
                    self.timing = timing["units"]
                    self.enemy_timing = timing.get("enemies", {})
                    self.summon_timing = timing.get("summons", {})
            training_file = Path(src).with_name("battle_training.json")
            if training_file.is_file():
                training = json.loads(training_file.read_text(encoding="utf-8"))
                if training.get("cn_master_sha256") == d.get("player_database_sha256"):
                    self.training = training.get("units", {})
        self.level: int = d.get("level", 0)

    def stage_key(self, enemy: str, area: int | None = None, *,
                  levels: tuple[int, ...] = (), maximum_hp: int | None = None) -> str | None:
        """Prefer the observed ready-screen panel, falling back to the map area."""
        preferred = (f"{enemy}|a{area}", f"{enemy}|d5", f"{enemy}|a3", f"{enemy}|a1", f"{enemy}|hard")
        fallback = next((key for key in preferred if key in self.stages), None)
        if not levels and maximum_hp is None:
            return fallback
        matches = []
        candidates = dict.fromkeys((*preferred, *(f"{enemy}|a{i}" for i in range(1, 6))))
        for key in candidates:
            foes = self.stages.get(key, {}).get("enemies", ())
            if not foes or (levels and tuple(sorted(unit["lv"] for unit in foes)) != levels):
                continue
            if maximum_hp is not None and (len(foes) != 1 or foes[0]["hp"] != maximum_hp):
                continue
            matches.append(key)
        return matches[0] if len(matches) == 1 else fallback


def _code_kind(code: Any) -> str:
    return "ub" if code in ("ub", "sp_ub") else "attack" if code == 1 else "skill"


STRESS_SCENARIO = object()  # Only an in-process caller can enable diagnostics.
STRESS_DAMAGE = {"enemy_out": 1.4, "out": 0.75}


class Battle:
    include_account_mastery = True

    def __init__(self, data: Data, team: list[str], stage: str, mods: dict[str, Any] | None = None,
                 limit: float = 90.0, seed: int = 7, *, enemy_start_hp: tuple[float | None, ...] | None = None):
        self.data, self.limit = data, limit
        self.mods = dict(mods or {})
        self.recruit_trace = self.mods.pop("recruit_trace", None)
        self.labyrinth = labyrinth_env.for_stage(stage)
        self.stress_damage = STRESS_DAMAGE if self.mods.pop(STRESS_SCENARIO, False) else {}
        elements = [data.attrs.get(name) for name in team]
        factors = formation_damage(elements)
        account = {}
        alpha_ids = None
        if self.include_account_mastery:
            profile = self.mods["knight"] if "knight" in self.mods else knight.settings()
            account = knight.bonuses(profile)
            if self.labyrinth:
                alpha_ids = alpha_combat.resolve_ids(self.mods, profile or {})
        self.account_growth = account
        self.alpha_known = alpha_ids is not None
        self.alpha_stats, alpha_mastery = alpha_combat.modifiers(alpha_ids) if self.alpha_known else ({}, {})
        element_multiplier = 1 + self.mods.get("element_pct", 0) / 100
        self.formation = {}
        for name, attr in zip(team, elements):
            bonus = factors.get(attr, 1.0) - 1
            formation_bonus = account.get(attr, {}).get("formation", 0) + self.alpha_stats.get("formation", 0)
            mastery_bonus = 1 + formation_bonus / 10000
            self.formation[name] = 1 + bonus * mastery_bonus * element_multiplier
        self.relic_crits = 0.0
        self.ub_damage: UnionBurstDamage | None = None
        self.rng = random.Random(seed)
        self.env: dict[int, float] = {}               # 环境效果（动作 105）：编号 → 到期时间
        self.fields: dict[tuple[int, int], float] = {}  # 施放者、领域动作编号 → 到期时间
        self.speed_fields: tuple[list, list] = ([], [])
        self.iron_guards = {}
        self.t = 0.0
        self.effects = []
        self.effect_order = count()
        self.skipped: dict[int, int] = {}
        self.enemy_ub: list[float] = []
        self.ours: list[Actor] = []
        self.ex_triggers = []
        self.foes: list[Actor] = []
        hp_pct, atk_pct, def_pct = self.mods.get("hp_pct", 0.0), self.mods.get("atk_pct", 0.0), self.mods.get("def_pct", 0.0)
        for n in team:
            u = data.units[n]
            unlisted = n in self.mods.get("unlisted", ())
            training_profile = data.training.get(str(u.get("id"))) if self.include_account_mastery else None
            observed_training = self.mods.get("observed_training", {}).get(n) if training_profile else None
            st, skills, equipment, observed = prepare_player_base(
                u, loan_name=n if unlisted else None, training_profile=training_profile,
                observed_training=observed_training, observed_ex=self.mods.get("observed_ex", {}).get(n, ()),
            )
            growth = {}
            if not unlisted:
                growth = mastery.battle_growth(n, self.mods.get("mastery_slots")) if self.include_account_mastery else {}
            if alpha_mastery:
                growth = dict(growth)
                for stat, value in alpha_mastery.items():
                    growth[stat] = growth.get(stat, 0) + value
            self._apply_growth(st, u["atk"], data.attrs.get(n), growth)
            st["hp"] = st.get("hp", 1) * (1 + hp_pct / 100.0)
            for stat in ("tpup", "tpred", "ls"):
                st[stat] = st.get(stat, 0) + self.mods.get(stat, 0)
            for stat in ("crit", "mcrit"):
                st[stat] = st.get(stat, 0)*(1+self.mods.get("crit_pct",0)/100)+self.mods.get("crit_flat",0)
            for k in ("atk", "matk"):
                st[k] = st.get(k, 0) * (1 + atk_pct / 100.0)
            for k in ("pdef", "mdef"):
                st[k] = st.get(k, 0) * (1 + def_pct / 100.0)
            a = Actor(0, n, int(st.get("lv", data.level)), st, u["atk"], float(u["range"]), float(u["cast"]), u["pat"], skills, uid=int(u.get("id") or 0))
            a.mastery = growth
            for idx,item in enumerate(equipment):
                if item is None:
                    continue
                rules = data.ex_passives.get(str(item.get("id"))) if len(observed) == 3 and item is observed[idx] else None
                if rules is not None:
                    for rule in rules:
                        if rule.get("element") and rule["element"] != data.attrs.get(n):
                            continue
                        # A short simulation horizon still starts at 1:30 on the battle clock.
                        start = 90 - rule["remaining"] if "remaining" in rule else 0
                        self.ex_triggers.append((start,a,rule))
                    continue
                buffs = [item["buff"]] if "buff" in item else item.get("buffs", ())
                a.buffs.extend(list(buff) for buff in buffs)
            a.relic_tp_charges = min(relic_combat.HIT_TP_CAPACITY, self.mods.get("hit_tp_charges", 0))
            a.relic_cc_guard = self.mods.get("cc_guard",0)
            if self.labyrinth:
                self._apply_player_difficulty(a)
            a.first_action_tp = growth.get("first_action_tp", 0)
            a.x = -a.range
            a.haste = self.mods.get("haste", 0.0)
            self.ours.append(a)
        front = min(self.ours, key=lambda a:a.range, default=None)
        flat = sum(front.st.get(k,0)*self.mods.get("front_"+k+"_atk",0) for k in ("pdef","mdef")) if front else 0
        for ally in self.ours:
            for stat in ("atk","matk"):
                ally.st[stat] = (ally.st[stat]+flat)*(1+self.mods.get("opening_field_pct",0)/100)
        sg = data.stages[stage]
        e_atk, e_def = self.mods.get("enemy_atk_pct", 0.0), self.mods.get("enemy_def_pct", 0.0)
        rmin = None
        for e in sg["enemies"]:
            eu = data.eunits[str(e["unit"])]
            st = {"hp": e["hp"], "atk": e["atk"] * (1 + e_atk / 100.0), "matk": e["matk"] * (1 + e_atk / 100.0), "pdef": max(0.0, e["pdef"] * (1 + e_def / 100.0)),
                  "mdef": max(0.0, e["mdef"] * (1 + e_def / 100.0)), "dodge": e.get("dodge", 0), "acc": e.get("acc", 0), "tpup": e.get("tpup", 0)}
            st.update({key: e[key] for key in ("crit", "mcrit", "tpred", "ls", "p_pen", "m_pen", "hprec") if key in e})
            if "slow_resist" in e:
                st["slow_resist"] = e["slow_resist"]
            uid = str(e["unit"])
            a = Actor(1, e["jp"], int(e["lv"]), st, eu["atk"], float(eu["range"] or 0), float(eu["cast"] or 2.0),
                      eu["pat"], eu["sk"], slv=e["slv"], boss=bool(e.get("boss")),
                      uid=int(uid) if uid.isdecimal() else 0)
            if self.labyrinth and self.labyrinth.def_pct:
                a.buffs.extend([[stat, self.labyrinth.def_pct, True, 120.0] for stat in ("pdef", "mdef")])
            if self.labyrinth:
                a.marks[labyrinth_env.ENEMY_OPENING_MARK] = [1.0, labyrinth_env.ENEMY_OPENING_MARK_DURATION]
            st["tpup"] += self.mods.get("enemy_tpup",0)
            if not a.boss:
                rmin = a.range if rmin is None else min(rmin, a.range)
            self.foes.append(a)
        self.stage_enemies = tuple(self.foes)
        for a in self.foes:
            a.x = max(0.0, a.range - rmin) if rmin is not None else 0.0
        # Boss search ranges can reach 3000. Use them for ordering, not as a
        # measured distance across the arena. Place a rear boss behind its escort.
        escort = sorted(u.x for u in self.foes if not u.boss)
        if escort:
            for u in self.foes:
                if u.boss and u.x > escort[-1]:
                    spacing = (escort[-1] - escort[0]) / max(1, len(escort) - 1)
                    u.x = escort[-1] + max(1.0, spacing)
        for a in self.ours + self.foes:
            a.speed_fields = self.speed_fields[a.side]
            a.max_hp = a.hp = a.base_max = float(a.st["hp"])
        if enemy_start_hp is not None:
            if len(enemy_start_hp) != len(self.stage_enemies):
                raise ValueError("starting enemy HP must follow the stage slots")
            for enemy, hp in zip(self.stage_enemies, enemy_start_hp):
                if hp is None:
                    continue
                if not isfinite(hp) or not 0 <= hp <= enemy.max_hp:
                    raise ValueError("starting enemy HP is outside the enemy's health range")
                enemy.hp = hp
                if hp == 0:
                    enemy.dead_at = 0.0
        if self.labyrinth:
            for enemy in self.stage_enemies:
                if enemy.alive:
                    self._prepare_enemy_effects(enemy)
                    self._check_enemy_hp_phase(enemy)
        for a in self.ours + self.foes:
            a.next_code = self._peek(a)
            if a.side == 0 and front is not None:
                a.entry_ready += (a.range - front.range) / ALLY_MOVE_SPEED
                a.normal_ready = a.entry_ready + ALLY_OPENING_PAUSE
            a.next_time = max(a.entry_ready, a.normal_ready) + (self._cast(a, a.next_code) if FIRST_PLUS_CAST else 0.0)
        start_tp = self.mods.get("start_tp", 0.0)
        for a in self.ours:
            a.tp = min(1000.0, start_tp * (1 + a.stat("tpup", 0) / 100.0))
        if self.ours and self.mods.get("taunt_highest_hp"):
            max(self.ours,key=lambda u:u.max_hp).taunt_until = self.mods["taunt_highest_hp"]
        self.total_foe_hp = sum(a.max_hp for a in self.foes)
        self.deaths: list[tuple[str, float]] = []
        self.next_tick = 1.0
        self.trace: list[tuple[float, str, str, float]] | None = None      # 调试用：打开以后记每一下伤害（时间、谁、打谁、多少）
        self._trigger_ex()

    def _prepare_enemy_effects(self, enemy: Actor) -> None:
        rotation = {str(code) for pattern in enemy.pats for code in pattern["seq"]}
        for slot, skill in enemy.sk.items():
            if not skill or slot in rotation or slot == "ub":
                continue
            actions = skill["acts"]
            if skill["id"] in labyrinth_env.HP_PHASE_SKILLS:
                trigger = next((a for a in actions if a["t"] == 17 and a["d"][0] == 3), None)
                if trigger is not None:
                    enemy.hp_phase = (trigger["v"][2] / 100, slot)
            # CN type 17 / 7 marks an opening trigger. Only the documented
            # permanent status skills belong here, not every off-rotation skill.
            if (any(a["t"] == 17 and a["d"][0] == 7 and a["v"][0] == 100 for a in actions)
                    and any(a["t"] == 110 for a in actions)
                    and all(a["t"] in (8, 17, 110) for a in actions)):
                self._apply(enemy, skill, slot)

    def _check_enemy_hp_phase(self, enemy: Actor) -> None:
        if enemy.hp_phase is not None and enemy.alive:
            threshold, slot = enemy.hp_phase
            if enemy.hp < enemy.max_hp * threshold:
                enemy.hp_phase = None
                self._apply(enemy, enemy.sk[slot], slot)

    def _apply_growth(self, stats, attack_type, element, mastery_stats) -> None:
        apply_growth(stats, attack_type, self.account_growth.get(element, {}), self.alpha_stats, mastery_stats)

    def _apply_player_difficulty(self, actor: Actor) -> None:
        if self.labyrinth.crit_down:
            for stat in ("crit", "mcrit"):
                actor.buffs.append([stat, -self.labyrinth.crit_down, False, 120.0])
        if self.labyrinth.life_steal_down:
            actor.buffs.append(["ls", -self.labyrinth.life_steal_down, True, 120.0])

    def _trigger_ex(self) -> None:
        pending = []
        for start,owner,rule in self.ex_triggers:
            if start > self.t:
                pending.append((start,owner,rule))
                continue
            if not owner.alive:
                continue
            for target,key,value,percent,duration in rule["effects"]:
                targets = self.foes if target == "enemies" else self.ours if target == "party" else (owner,)
                for actor in targets:
                    if actor.alive:
                        if key == "heal_tick":
                            actor.dots.append([actor.hp*value,start+duration,True,owner])
                        else:
                            actor.buffs.append([key,value,percent,start+duration])
        self.ex_triggers = pending

    # ---------- 出手顺序 ----------
    def _peek(self, a: Actor) -> Any:
        if a.tp >= 1000.0 and "ub" in a.sk:
            return "ub"
        if not a.pats:
            return 1
        p = a.pats[a.pattern_index]
        seq = p["seq"]
        if not seq:
            return 1
        i = a.idx
        if i >= len(seq) or i >= p["end"]:
            start = max(1, int(p["start"])) - 1
            span = max(1, min(len(seq), int(p["end"])) - start)
            i = start + (a.idx - start) % span
        code = seq[i]
        return code if code == 1 or str(code) in a.sk else 1

    def _cast(self, a: Actor, code: Any) -> float:
        base = a.cast if code == 1 else float(a.sk[str(code)].get("cast") or 0.0)
        return base / a.speed(self.t)

    def _others(self, a: Actor) -> list[Actor]:
        return [x for x in (self.foes if a.side == 0 else self.ours) if x.alive]

    def _mates(self, a: Actor) -> list[Actor]:
        return [x for x in (self.ours if a.side == 0 else self.foes) if x.alive]

    def _summon(self, owner: Actor, anchor: Actor, summon_id: int, side: int, offset: float, *,
                action_id: int = 0, skill_level: int | None = None) -> bool:
        unit = self.data.summons.get(str(summon_id))
        if unit is None or side not in (1, 2):
            return False
        side = owner.side if side == 1 else 1 - owner.side
        party = self.ours if side == 0 else self.foes
        for previous in party:
            if not previous.alive or previous.summoner is not owner:
                continue
            if previous.summon_action_id == action_id and (action_id or previous.summon_id == summon_id):
                previous.dead_at = self.t
        level = owner.lv if skill_level is None else skill_level
        st, level = prepare_summon_base(unit, level, owner.st.get("rank", 0), owner.st.get("star", 5))
        if side == owner.side == 0 and (self.account_growth or self.alpha_stats):
            # Tokens share the summoner's element but use their own base panel.
            self._apply_growth(st, unit["atk"], self.data.attrs.get(owner.formation_owner.name), {})
        member = Actor(side, unit["name"], level, st, unit["atk"], unit["range"], unit["cast"],
                       unit["pat"], unit["sk"], slv=unit.get("slv"), uid=unit["uid"],
                       summoner=owner, summon_id=summon_id, summon_action_id=action_id, speed_fields=self.speed_fields[side])
        member.x = anchor.x + (offset if side == 0 else -offset)
        member.hp = member.max_hp = member.base_max = max(1, st.get("hp", 1))
        member.entry_ready = self.t
        member.next_code = self._peek(member)
        member.next_time = self.t + max(0.05, self._cast(member, member.next_code))
        if side == 1 and self.labyrinth and self.labyrinth.def_pct:
            member.buffs.extend([[stat, self.labyrinth.def_pct, True, 120.0] for stat in ("pdef", "mdef")])
        party.append(member)
        return True

    # ---------- 选目标 ----------
    def _targets(self, a: Actor, act: dict[str, Any], done: dict[int, list[Actor]]) -> list[Actor]:
        tt, ta = act.get("tt", 3), act.get("ta", 1)
        if tt == 7:
            return [a]
        pool = self._mates(a) if ta == 2 else self._others(a)
        element = "dark" if tt == 15005 else ELEMENT_TARGETS.get(tt)
        mark = MARK_TARGETS.get(tt)
        attack_type = ATTACK_TYPE_TARGETS.get(tt)

        def accepts(unit):
            if attack_type is not None and unit.atk_type != attack_type:
                return False
            if tt == 23 and unit.summoner is not a:
                return False
            if tt in (41, 51) and unit is a:
                return False
            if tt == 51 and unit.atk_type != "phys":
                return False
            if element is not None and self.data.attrs.get(unit.name) != element:
                return False
            if tt == 15005 and unit.summon_id == 433801:  # 似似花（阿尔法）的格雷戈尔
                return False
            return mark is None or self._mark(unit, mark) > 0

        if element is not None or mark is not None or attack_type is not None or tt in (23, 41, 51):
            pool = [unit for unit in pool if accepts(unit)]
        targeted = ta != 2 and act.get("t") not in (36, 37, 38, 39, 99)
        if targeted:
            pool = [x for x in pool if not (x.untargetable_mark and self._mark(x, x.untargetable_mark))]
        if not pool:
            return []
        dep = done.get(act.get("dep") or -1)
        origin = a
        tc, tn, rg = int(act.get("tc") or 1), int(act.get("tn") or 0), float(act.get("rg") or -1)
        if dep:
            dep = [x for x in dep if x.alive and accepts(x)]
            if targeted:
                dep = [x for x in dep if not (x.untargetable_mark and self._mark(x, x.untargetable_mark))]
            if dep and dep[0].side == pool[0].side:
                if tc <= 1:
                    return dep[:1]
                origin = dep[0]
        if 0 < rg < ALL_RANGE:
            if a.side == 0 and ta != 2:
                if origin is a:                            # 从自己往前够得到多远：最前面的敌人总是够得到的
                    # Measure reach relative to the current enemy front as the line advances.
                    front_x = min(x.x for x in pool)
                    inside = [x for x in pool if x.x - front_x - a.x <= max(rg, a.range) + 50]
                else:                                      # 以某个目标为中心的一片
                    inside = [x for x in pool if abs(x.x - origin.x) <= rg + 50]
            elif a.side == 1 and ta != 2:
                front = min(pool, key=lambda z: -z.x) if origin is a else origin
                # 2026-11-27 拿真机记录核的（幽灵领主的 UB，范围 300）：离最前面的人 335 的被打到了，362、380 的没有——和我方一样按“范围 + 50”算
                inside = [x for x in pool if abs(x.x - front.x) <= rg + ENEMY_REACH]
            elif origin is not a and act.get("ar") == 1:
                inside = [x for x in pool if 0 <= (x.x - origin.x) * (1 if a.side == 0 else -1) <= rg + 50]
            else:
                inside = [x for x in pool if abs(x.x - origin.x) <= rg + 50]
            pool = inside or ([min(pool, key=lambda z: abs(z.x - origin.x))] if ta != 2 else [])
        key = lambda z: abs(z.x - a.x)                                 # noqa: E731
        taunters = [x for x in pool if x.taunt_until > self.t]
        if tt in (5, 25, 36):
            pool = sorted(pool, key=lambda z: z.hp / z.max_hp)
        elif tt in (6, 26, 35):
            pool = sorted(pool, key=lambda z: -z.hp / z.max_hp)
        elif tt == 4:
            pool = sorted(pool, key=key, reverse=True)
        elif tt in (9, 10):
            pool = sorted(pool, key=lambda x: x.x if x.side == 0 else -x.x)
        elif tt in (2, 8):
            pool = sorted(pool, key=key)
            self.rng.shuffle(pool)
        elif tt in (12, 27, 37):
            pool = sorted(pool, key=lambda z: -z.tp)
        elif tt in (13, 28, 41):
            pool = sorted(pool, key=lambda z: z.tp)
        elif tt in (14, 29, 38):
            pool = sorted(pool, key=lambda z: -max(z.st.get("atk", 0), z.st.get("matk", 0)) if tt == 38 else -z.st.get("atk", 0))
        elif tt in (43, 51):
            pool = sorted((x for x in pool if x is not a), key=lambda x: -x.stat("atk", self.t))
        elif tt == 50:
            pool = sorted((x for x in pool if x is not a), key=lambda x: -x.stat("matk", self.t))
        elif tt in (16, 31):
            pool = sorted(pool, key=lambda z: -z.st.get("matk", 0))
        elif attack_type is not None:
            pool = sorted(pool, key=key)
        elif tt == 34:
            pool = sorted([x for x in pool if x is not a], key=key)
        elif tt in (45, 46):
            kind = "phys" if tt == 45 else "magic"
            pool = sorted(pool, key=lambda x: (self._defense(x, kind), key(x)))
        else:
            pool = sorted(pool, key=key)
            if taunters and ta != 2:
                pool = taunters + [x for x in pool if x not in taunters]
        return pool[tn:tn + max(1, tc)]

    # ---------- 伤害 / 回复 ----------
    def _barrier(self, actor: Actor, code: int, amount: float, until: float) -> None:
        kind = BARRIER_KIND[code]
        active = [b for b in actor.barriers if b[1] > 0 and b[2] > self.t]
        same = next((b for b in active if b[0] == kind), None)
        if same and same[3] in ABSORB_BARRIER and code not in ABSORB_BARRIER:
            return
        actor.barriers = [b for b in active if b[0] != kind]
        actor.barriers.append([kind, amount, until, code])
        actor.barriers.sort(key=lambda b: b[0] == "both")

    def _hurt(self, src: Actor | None, tgt: Actor, amount: float, kind: str, tp_rate: float = 1.0,
              pierce: bool = False, *, damage_action: int | None = None) -> float:
        """amount = 已经除过防御的伤害。屏障、减伤、无敌在这里结算。返回实际掉的血。"""
        if not tgt.alive or amount <= 0:
            return 0.0
        t = self.t
        if tgt.invuln_until > t:
            return 0.0
        guard = self.iron_guards.get(tgt.side)
        if (not pierce and guard and src is not None and src.side != tgt.side
                and guard[0].alive and self._mark(guard[0], guard[1]) > 0):
            owner, mark, reduction, counter, boost, level = guard
            owner.marks[mark][0] -= 1
            amount *= 1 - reduction / 100
        else:
            guard = None
        hit_amount = amount
        if not pierce:
            cut = sum(v for k, v, until in tgt.cuts.values() if until > t and k in (kind, "all"))
            if tgt.front_guard_until > t:
                if any(m.x > tgt.x for m in self._mates(tgt)):
                    cut += tgt.front_guard_pct
                else:
                    tgt.front_guard_until = 0.0
            if self.labyrinth and tgt.side == 1:
                cut += self.labyrinth.damage_cut
            amount *= max(0.0, 1 - cut / 100.0)
            amount *= max(0.0, 1 + (tgt.mod("taken", t) + tgt.mod("taken_p" if kind == "phys" else "taken_m", t)) / 100.0)
            if tgt.side == 0:
                amount *= max(0.0, 1 - self.mods.get("dmg_cut", 0.0) / 100.0)
            hit_amount = amount
        if not pierce or kind == "dot":
            for b in tgt.barriers:
                if amount <= 0:
                    break
                if b[2] > t and b[1] > 0 and b[0] in (kind, "both"):
                    used = min(b[1], amount)
                    b[1] -= used
                    amount -= used
                    if b[3] in ABSORB_BARRIER:
                        self._heal(tgt, tgt, used)
        if guard:
            v = counter["v"]
            retaliation = min(src.max_hp * (v[0] + v[1] * level) / 100, v[2])
            self._hurt(owner, src, retaliation, "phys", tp_rate=0.0, pierce=True)
            v = boost["v"]
            value = v[1] + v[2] * level
            for ally in self._mates(owner):
                self._aura(owner, ally, boost["d"][0], v[0] == 2, value, v[3] + v[4] * level)
        if tp_rate > 0 and hit_amount > 0:
            gain = TP_HIT * hit_amount / tgt.max_hp * (1 + tgt.stat("tpup", t) / 100.0) * tp_rate
            tgt.tp = min(1000.0, tgt.tp + gain)
        if amount <= 0:
            return 0.0
        reported_damage = amount
        amount = min(amount, tgt.hp)
        tgt.hp -= amount
        tgt.taken += amount
        if self.trace is not None:
            self.trace.append((round(t, 2), src.name if src is not None else "-", tgt.name, round(amount)))
        if src is not None and src.side != tgt.side:
            src.formation_owner.dealt += reported_damage
        if tgt.hp <= 0.5 and not self._recover_lethal(tgt):
            tgt.hp = 0.0
            tgt.dead_at = t
            if tgt.side == 0 and tgt.summoner is None:
                self.deaths.append((tgt.name, round(t, 1)))
            if src is not None and src.alive and src.side != tgt.side:
                src.tp = min(1000.0, src.tp + 200.0 * (1 + src.stat("tpup", t) / 100.0))
        if damage_action is not None and tgt.relic_tp_charges > 0:
            relic_combat.charge_on_hit(src, tgt, damage_action, t)
        if tgt.hp_phase is not None:
            self._check_enemy_hp_phase(tgt)
        if not pierce and src is not None and src.alive and src.side != tgt.side and not src.countering and tgt.alive:
            counter = tgt.sk.get("2001", {})
            if counter.get("id") in (1356101, 4356101):
                # 诗夏和分身反击命中自己的攻击者，不中断原动作，也不换到敌方前排。
                tgt.countering = True
                try:
                    self._damage(tgt, src, counter["acts"][1], tgt.level_of("2001"), {}, 1.0)
                finally:
                    tgt.countering = False
            elif tgt.summon_id == 430101 or (tgt.uid == 130101 and self._mark(tgt, 195)):
                self._spike_counter(tgt, src)
        return amount

    def _spike_counter(self, victim: Actor, attacker: Actor) -> None:
        if victim.summon_id == 430101:
            spike = victim
        else:
            spike = next((unit for unit in self._mates(victim)
                          if unit.summoner is victim and unit.summon_id == 430101), None)
        if spike is None:
            return
        counter = spike.sk.get("2002", {})
        acts = counter.get("acts", ())
        if counter.get("id") == 4301103 and len(acts) > 1 and acts[1]["id"] == 430110302:
            effect = acts[1]
            amount = _proportional_damage(attacker, effect["d"][0], effect["v"], spike.level_of("2002"))
            self._hurt(spike, attacker, amount, "phys", tp_rate=0.0, pierce=True)

    def _recover_lethal(self, target: Actor) -> bool:
        if target.death_ward and target.death_ward[0] > self.t:
            _, recovery, caster = target.death_ward
            target.death_ward = None
            self._heal(caster, target, recovery, skill=True)
            if target.hp > 0.5:
                return True
        skill = target.sk.get("2001") or {}
        if skill.get("id") == 1350101 and not target.lethal_skill_used:
            target.lethal_skill_used = True
            self._apply(target, skill, "2001")
        return target.hp > 0.5

    def _heal(self, src: Actor, tgt: Actor, amount: float, *, skill: bool = False) -> None:
        if not tgt.alive or amount <= 0:
            return
        bonus = src.mastery.get("heal", 0) if skill else 0.0
        if tgt.side == 0:
            bonus += self.mods.get("heal_pct", 0.0)
        amount *= max(0.0, 1 + bonus / 100.0)
        if self.labyrinth and tgt.side == 0:
            amount *= 1 - self.labyrinth.heal_down / 100
        if tgt.heal_inhibits:
            reduction = max((value for value, until in tgt.heal_inhibits.values() if until > self.t), default=0.0)
            amount *= 1 - reduction
        got = min(amount, tgt.max_hp - tgt.hp)
        tgt.hp += got
        tgt.healed += got
        src.healed += 0.0

    def _damage(self, a: Actor, tgt: Actor, act: dict[str, Any], lv: int, scale: dict[int, float],
                tp_rate: float, fraction: float = 1.0, *, hit_no: int = 1, forced_weight: float = 0.0) -> None:
        v, d = act["v"], act["d"]
        t = self.t
        attack_kind = "magic" if d[0] == 2 else "phys"
        power = a.stat("matk" if attack_kind == "magic" else "atk", t)
        damage_kind = attack_kind
        if d[1] == 1:
            physical, magical = (self._defense(tgt, kind) for kind in ("phys", "magic"))
            if physical != magical:
                damage_kind = "phys" if physical < magical else "magic"
        v3 = (v[2] + v[3] * lv) * scale.get(3, 1.0)
        base = (v[0] + v[1] * lv) * scale.get(1, 1.0) + v3 * power
        forced = v[4] < 0 or v[4] == hit_no
        self._strike(a, tgt, base, damage_kind, crit_rate=float(v[5] or 0), sure=(d[0] == 3), tp_rate=tp_rate, forced_crit=forced,
                     ignore_def=max(0, v[6]) if len(v) > 6 else 0, fraction=fraction, attack_kind=attack_kind,
                     damage_action=act["id"], forced_weight=forced_weight)

    def _defense(self, tgt: Actor, kind: str, *, harmonize: bool = True) -> float:
        key = "mdef" if kind == "magic" else "pdef"
        if harmonize and tgt.harmonized_until > self.t:
            value = max(tgt.stat("pdef", self.t), tgt.stat("mdef", self.t), 0.0)
        else:
            value = max(0.0, tgt.stat(key, self.t))
        if tgt.side == 1:
            if self.labyrinth:
                value += self.labyrinth.fixed_def
        return value

    def _strike(self, a: Actor, tgt: Actor, base: float, kind: str, crit_rate: float = 0.0, sure: bool = False,
                tp_rate: float = 1.0, forced_crit: bool = False, ignore_def: float = 0.0,
                fraction: float = 1.0, attack_kind: str | None = None, *, damage_action: int = 0,
                forced_weight: float = 0.0) -> None:
        t = self.t
        if base <= 0:
            return
        attack_kind = attack_kind or kind
        crit = a.stat("mcrit" if attack_kind == "magic" else "crit", t)
        chance = min(1.0, max(0.0, crit * 0.05 * (a.lv / max(1, tgt.lv)) / 100.0))
        bonus = a.stat("mcdmg" if attack_kind == "magic" else "cdmg", t)
        if a.side == 0:
            bonus += self.mods.get("cdmg_pct", 0.0)
        cmult = 2.0 * (crit_rate if crit_rate > 0 else 1.0) * (1 + bonus / 100)
        cmult *= max(0.0, 1 + tgt.mod("taken_crit", t) / 100)
        hit_chance = 1.0 if forced_crit else chance
        if forced_crit and forced_weight == 0:
            forced_weight = 1.0
        if a.side == 0 and tgt.side == 1:
            cmult *= 1+self.mods.get("crit_taken_pct",0)/100
            self.relic_crits = min(99,self.relic_crits+hit_chance)
        hit = 1.0
        if kind == "phys" and not sure:
            gap = tgt.stat("dodge", t) - a.stat("acc", t)
            if gap > 0:
                hit = 100.0 / (100.0 + gap)
        penetration = a.stat("m_pen" if kind == "magic" else "p_pen", t)
        dmg = base * defense_multiplier(self._defense(tgt, kind), ignore_def + penetration)
        dmg *= max(0.0, 1 + a.mod("dealt_m" if attack_kind == "magic" else "dealt_p", t) / 100.0)
        if a.side == 0:
            role_damage = a.mastery.get("damage_dealt", 0) if a.atk_type == attack_kind else 0
            account_damage = a.st.get("dealt_m" if attack_kind == "magic" else "dealt_p", 0)
            dmg *= 1 + (role_damage + account_damage) / 100
            dmg *= self.stress_damage.get("out", 1.0)
            dmg *= 1+self.mods.get("out_pct",0)/100
            if self.mods.get("weak_tier",0)>=15:
                debuffs = {k for k, v, _, end in tgt.buffs if end > t and _is_debuff(k, v)}
                dmg *= 1+min(10,len(debuffs))*.5
            if tgt.side != a.side:
                dmg *= self.formation.get(a.formation_owner.name, 1.0)
            critical = dmg * cmult
            if not self.labyrinth or tgt.side == a.side:
                dmg += hit_chance * (critical - dmg)
            else:
                damage = self.ub_damage
                track_ub = damage is not None and damage.caster is a and tgt.alive and tgt.invuln_until <= t
                key = id(tgt)
                previous = damage.before_action.get(key, (0.0, 0.0)) if track_ub else (0.0, 0.0)
                dmg, (raw_low, raw_high) = log_barrier_hit(dmg, critical, chance, forced_weight, forced_crit, previous)
                if track_ub:
                    total_low, total_high = damage.total.get(key, (0.0, 0.0))
                    damage.total[key] = (total_low + raw_low * fraction * hit,
                                         total_high + raw_high * fraction * hit)
        else:
            difficulty_damage = self.labyrinth.damage_up / 100 if self.labyrinth else 0.0
            dmg *= self.stress_damage.get("enemy_out", 1.0) * (1 + hit_chance * (cmult - 1))
            dmg *= 1 + difficulty_damage
            dmg *= 1+self.mods.get("incoming_pct",0)/100
        dmg *= hit * fraction
        got = self._hurt(a, tgt, dmg, kind, tp_rate=tp_rate, damage_action=damage_action)
        if a.side != tgt.side and got > 0 and a.hit_mark:
            mark, cap, duration, expiry = a.hit_mark
            if expiry > t:
                a.marks[mark] = [min(cap, self._mark(a, mark) + 1), t + duration]
        ls = a.stat("ls", t)
        if got > 0 and ls > 0:
            self._heal(a, a, got * ls / (ls + tgt.lv + 100.0))

    # ---------- 分支条件 ----------
    def _mark(self, x: Actor | None, sid: int) -> int:
        m = x.marks.get(sid) if x is not None else None
        return int(m[0]) if m and m[1] > self.t else 0

    def _cond(self, a: Actor, act: dict[str, Any], tg: list[Actor]) -> bool | None:
        """动作 23 / 28 的条件（d1）成立不成立；成立走 d2 那支，不成立走 d3 那支。None = 这种条件不认识。
        含义对照的是公开的技能说明项目 wthee/pcr-tool（IfStatus.kt / IfSpStatus.kt）。"""
        c, v, t = int(act["d"][0]), act["v"], self.t
        x = tg[0] if tg else None
        if c == 0:
            return bool(tg)
        if 0 < c < 100:                                   # 百分之几的概率
            return self.rng.random() * 100 < c
        if c == 100:                                      # 无法行动
            return bool(x and x.stun_until > t)
        if c == 101:                                      # 加速状态
            return bool(x and x.speed(t) > 1.0 + x.haste + 1e-6)
        if c in (200, 300, 1600, 1601):                   # 失明、魅惑、恐慌、隐匿：这里不算这些状态
            return False
        if c == 400:
            return bool(x and x.taunt_until > t)
        if c in DOT_CONDITIONS:
            return bool(x and any(self._has_dot_status(x, kind) for kind in DOT_CONDITIONS[c]))
        if c == 599:
            return bool(x and (any(self._has_dot_status(x, kind) for kind in (1, 2, 3, 4, 5, 9))
                               or any(u > t and effect is False for _d, u, effect, _s in x.dots)))
        if 600 <= c < 700 or 6000 <= c < 7000:            # 标记层数 ≥ max(v3, 1)
            return self._mark(x or a, c - (600 if c < 700 else 6000)) >= max(int(v[2]), 1)
        if c == 721:                                      # 特殊标记状态（v3 = 标记编号）
            return self._mark(x or a, int(v[2])) >= 1
        if c == 700 or 701 <= c <= 709:                   # 落单 / 正好剩几个
            side = self.ours if (x or a).side == 0 else self.foes
            return sum(1 for z in side if z.alive) == (1 if c == 700 else c - 700)
        if c == 720:                                      # 队里有某个角色（v3 = 角色编号）
            want = int(v[2]) // 100
            side = self.ours if (x or a).side == 0 else self.foes
            return any(z.alive and z.uid // 100 == want for z in side)
        if c == 900:                                      # 血是满的
            return bool(x and x.hp >= x.max_hp * 0.999)
        if 901 <= c <= 999:                               # 血量低于百分之几
            return bool(x and x.hp / x.max_hp * 100.0 < c - 900)
        if c == 1000:                                     # 上一个动作把目标打倒了
            return bool(x is not None and not x.alive)
        if c == 1001:                                     # 这一下暴击了
            y = x or (self._others(a) or [a])[0]
            crit = a.stat("mcrit" if a.atk_type == "magic" else "crit", t)
            return self.rng.random() < min(1.0, max(0.0, crit * 0.05 * (a.lv / max(1, y.lv)) / 100.0))
        if 1200 <= c < 1300:                              # 技能计数 ≥ 个位数（十位数是第几个计数）
            return (x or a).counters.get((c % 100) // 10, 0) >= c % 10
        if c in (1300, 2000):                             # 目标是物理攻击的角色
            return bool(x and x.atk_type == "phys")
        if c == 2001:
            return bool(x and x.atk_type == "magic")
        if c == 1700:                                     # 目标身上有某种增益 / 减益（v3 = 增益减益的编号）
            code = int(v[2])
            kind, down = AURA.get(code // 10), code % 10 == 1
            return bool(x and kind and any(k == kind and val and u > t and _is_debuff(k, val) == down
                                           for k, val, _p, u in x.buffs))
        if c == 1800:                                     # 多目标的敌人：部位这里没算
            return False
        if c == 1900:                                     # 身上有护盾
            return bool(x and any(b[2] > t and b[1] > 0 for b in x.barriers))
        if 3000 <= c < 4000:                              # 场上有某个环境效果
            return self.env.get(c - 3000, 0.0) > t
        return None

    # ---------- 一个动作 ----------
    def _aura(self, a: Actor, tgt: Actor, code: int, is_pct: bool, value: float, dur: float) -> None:
        down = code % 10 == 1
        kind = AURA.get((code % 1000) // 10 if code >= 10 else 0)
        if code == 1:
            kind = "hp"
        if kind is None or dur <= 0:
            return
        if kind == "hp":
            return
        if kind in ("atk", "matk", "pdef", "mdef", "crit", "mcrit", "cdmg", "mcdmg", "dealt_m", "dealt_p") or (
                down and kind in INCOMING_DAMAGE_STATS):
            stat = "debuff" if down else "buff"
            bonus = a.mastery.get(stat, 0)
            if a.side == 0 and (down or tgt.side == 0):
                bonus += self.mods.get(stat + "_pct", 0)
            # CN alpha nodes and relics grant the same enhancement stat (108/109).
            value *= 1 + bonus / 100
        # An incoming-damage debuff makes the target take more damage.
        signed = value if down == (kind in INCOMING_DAMAGE_STATS) else -value
        tgt.buffs.append([kind, signed, is_pct, self.t + dur])

    def _cut_max(self, x: Actor, amount: float, dur: float) -> None:
        """把 x 的最大生命降 amount，持续 dur 秒；现在的血超过新的最大生命就压下来。降到见底（剩不到 1）算倒下——
        真机上幽灵领主的 UB 范围里站了两个以上时，这些人就是这一下一起倒的。"""
        if not x.alive or amount <= 0 or dur <= 0:
            return
        x.hp_downs.append([amount, self.t + dur])
        self._remax(x)
        if x.max_hp <= 1.0:
            x.hp, x.dead_at = 0.0, self.t
            if x.side == 0:
                self.deaths.append((x.name, round(self.t, 1)))
            if self.trace is not None:
                self.trace.append((round(self.t, 2), "-", x.name, -1.0))

    def _remax(self, x: Actor) -> None:
        cut = sum(v for v, until in x.hp_downs if until > self.t)
        x.max_hp = max(1.0, x.base_max - cut)
        x.hp = min(x.hp, x.max_hp)

    def _timing_profile(self, actor: Actor):
        if actor.summoner is not None:
            catalog = self.data.summon_timing
        else:
            catalog = self.data.timing if actor.side == 0 else self.data.enemy_timing
        return catalog.get(str(actor.uid), {})

    def _apply(self, a: Actor, sk: dict[str, Any], code: str) -> None:
        timing = {}
        previous_damage = self.ub_damage
        if code == "ub" and a.side == 0:
            profile = self._timing_profile(a).get("skills", {}).get(str(sk.get("id")))
            if profile:
                timing = profile[2]
            if self.labyrinth:
                self.ub_damage = UnionBurstDamage(a)
        try:
            for _ in self._skill_effects(a, sk, code, timing, frozen=True):
                pass
        finally:
            self.ub_damage = previous_damage

    def _advance_effects(self, a: Actor, effects, *, action_bound: bool = True) -> None:
        when = next(effects, None)
        if when is not None:
            action_id = a.action_id if action_bound else None
            heappush(self.effects, (when, next(self.effect_order), a, action_id, effects))

    def _damage_hits(self, start, hits, a, targets, action, level, scale, tp_rate):
        total = sum(weight for _, weight in hits)
        guaranteed = int(action["v"][4])
        guaranteed_weight = hits[guaranteed - 1][1] / total if 0 < guaranteed <= len(hits) else 0.0
        for hit_no, (offset, weight) in enumerate(hits, start=1):
            if start + offset > self.t:
                yield start + offset
            for target in targets:
                self._damage(a, target, action, level, scale, tp_rate, fraction=weight / total,
                             hit_no=hit_no, forced_weight=guaranteed_weight)

    def _ratio_damage_hits(self, start, hits, a, targets, action_id, details, values, level, raw_totals):
        basis, kind, reduction = details
        kind = "magic" if kind == 2 else "phys"
        tp_rate = max(0.0, 1 - reduction / 100)
        total_weight = sum(weight for _, weight in hits)
        current_hp_values = {}
        for offset, weight in hits:
            if start + offset > self.t:
                yield start + offset
            for target in targets:
                if not target.alive:
                    continue
                key = id(target)
                full = current_hp_values.get(key)
                if full is None:
                    full = _proportional_damage(target, basis, values, level)
                amount = full * weight / total_weight
                if a.side == 1:
                    raw_totals[action_id] = raw_totals.get(action_id, 0.0) + max(0.0, amount)
                hp_cost = reduction == 100 and target.side == a.side
                got = self._hurt(a, target, amount, kind, tp_rate=tp_rate, pierce=hp_cost,
                                 damage_action=None if hp_cost else action_id)
                if basis == 2 and got > 0:
                    current_hp_values[key] = full

    def _normal_damage(self, a: Actor, target: Actor, fraction: float = 1.0) -> None:
        power = a.stat("matk" if a.atk_type == "magic" else "atk", self.t)
        bonus = a.mastery.get("normal_attack", 0)
        if a.side == 0:
            bonus += self.mods.get("normal_pct", 0.0)
        power *= 1 + bonus / 100
        rate = 1.0 if a.side == 0 or a.boss else MOB_TP_RATE
        self._strike(a, target, power, a.atk_type, tp_rate=rate, fraction=fraction)

    def _normal_hits(self, a: Actor, targets, hits):
        start = self.t
        total = sum(weight for _, weight in hits)
        for offset, weight in hits:
            if start + offset > self.t:
                yield start + offset
            for target in targets:
                self._normal_damage(a, target, weight / total)

    def _normal_projectile_hits(self, actor, target, launch, source_pose, target_pose):
        delay, = launch["seconds_from_skill_start"]
        if delay > 0:
            yield self.t + delay
        if not target.alive:
            return
        hit = yield from normal_impact_frames(launch, actor, target, source_pose, target_pose, self.t)
        if hit:
            self._normal_damage(actor, target)

    def _speed_lands(self, a, target, level):
        if not self.alpha_known or a.side != 0 or target.side != 1:
            return True
        chance = alpha_combat.speed_hit(
            level, target.lv, a.mastery.get("status_hit", 0) + self.mods.get("ailment_hit", 0),
            target.st.get("status_resist", 0), boss=target.boss)
        return chance >= 1 or (chance > 0 and self.rng.random() < chance)

    def _skill_effects(self, a: Actor, sk: dict[str, Any], code: str, timing, *, frozen=False, cut_in=None):
        lv = a.level_of(code)
        start = self.t
        acts, queue, children, field_branches, field_dependents, priority = plan_skill_actions(sk, timing)
        done: dict[int, list[Actor]] = {}
        branch_targets: dict[int, list[Actor]] = {}
        scale: dict[int, dict[int, float]] = {}
        add: dict[int, dict[int, float]] = {}          # 26：给某个动作的第几个数值加多少
        mul: dict[int, dict[int, float]] = {}          # 27：乘多少
        raw_ratio_damage = {}                       # 供动作 26 读取已生效的未减免比例伤害
        by_id = {act["id"]: act for act in acts}
        guard = 0
        while queue and guard < 40:
            guard += 1
            act = queue.pop(0)
            when = start + max(0.0, priority(act))
            if not frozen and when > self.t:
                yield when
            t = self.t
            ty, d, v = act["t"], act["d"], list(act["v"])
            if act.get("dep") in field_dependents and not done.get(act["dep"]):
                continue
            if ty in (9, 10) and act.get("dep") in children and not done.get(act["dep"]):
                continue
            for i, x in (add.get(act["id"]) or {}).items():
                if 1 <= i <= 7:
                    v[i - 1] += x
            for i, x in (mul.get(act["id"]) or {}).items():
                if 1 <= i <= 7:
                    v[i - 1] *= x
            dep = act.get("dep")
            anchor = by_id.get(dep)
            # Data can place a target-only marker after the effects it anchors.
            if dep not in done and anchor and anchor["t"] == 7 and dep not in children:
                done[dep] = self._targets(a, anchor, done)
            tg = done.get(act["id"]) if ty == 7 else None
            if tg is None:
                if act["id"] in branch_targets:
                    tg = [target for target in branch_targets.pop(act["id"]) if target.alive]
                else:
                    tg = self._targets(a, act, done)
                done[act["id"]] = tg
            if ty == 1:
                tp_rate = max(0.0, 1 - d[2] / 100)
                if self.ub_damage is not None and self.ub_damage.caster is a:
                    self.ub_damage.before_action = self.ub_damage.total.copy()
                hits = timing.get(str(act["id"]))
                values = {**act, "v": v}
                if hits:
                    if frozen:
                        hits = [(0.0, weight) for _, weight in hits]
                    effects = self._damage_hits(start, hits, a, tg, values, lv,
                                                scale.get(act["id"], {}), tp_rate)
                    if cut_in is None:
                        self._advance_effects(a, effects)
                    else:
                        cut_in(effects)
                else:
                    for x in tg:
                        self._damage(a, x, values, lv, scale.get(act["id"], {}), tp_rate)
            elif ty == 3 and d[0] in (1, 2, 3, 6):  # 击飞、击退，以及限制距离的击退
                for x in tg:
                    if (x.boss and CC_IMMUNE_BOSS) or x.invuln_until > t:
                        continue
                    if getattr(x, "relic_cc_guard", 0):
                        x.relic_cc_guard -= 1
                        continue
                    recover = t + KNOCK_RECOVERY
                    if d[0] in (3, 6):
                        origin = x.motion_return[1] if x.motion_return else x.x
                        x.x += v[0] if x.side == 1 else -v[0]
                        recover += abs(x.x - origin) / ALLY_MOVE_SPEED
                        x.motion_return = (recover, origin)
                    x.stun_until = max(x.stun_until, recover)
            elif ty == 4:
                power = a.stat("matk" if d[0] == 2 else "atk", t)
                for x in tg:
                    if v[0] == 2:
                        amt = x.max_hp * (v[1] + v[2] * lv) / 100.0
                    else:
                        amt = (v[1] + v[2] * lv + (v[3] + v[4] * lv) * power) * (1 + a.stat("hprec", t) / 100.0)
                    self._heal(a, x, amt, skill=True)
            elif ty == 6:
                if d[0] in BARRIER_KIND:
                    for x in tg:
                        self._barrier(x, d[0], v[0] + v[1] * lv, t + v[2] + v[3] * lv)
            elif ty == 8:
                dur = v[2] + v[3] * lv
                for x in tg:
                    if d[0] in (1, 2):
                        m = v[0] + v[1] * lv
                        if m > 0:
                            speed = m if d[0] == 2 or m < 1 else 1.0 / m
                            if speed < 1 and x.st.get("slow_resist", 0) >= 100:
                                continue
                            if speed < 1 and not self._speed_lands(a, x, lv):
                                continue
                            before = x.speed(t)
                            x.apply_speed(speed, t + dur, t)
                            if self.recruit_trace is not None and a.side == x.side == 0 and speed > 1:
                                key = f"{a.name}→{x.name}"
                                count = self.recruit_trace["speed"].setdefault(key, [0, 0])
                                count[int(x.speed(t) <= before)] += 1
                    elif not (x.boss and CC_IMMUNE_BOSS) and x.invuln_until <= t:
                        if not self._speed_lands(a, x, lv):
                            continue
                        if getattr(x,"relic_cc_guard",0):
                            x.relic_cc_guard -= 1
                        else:
                            x.stun_until = max(x.stun_until, t + dur)
            elif ty == 9:
                dps, dur = v[0] + v[1] * lv, v[2] + v[3] * lv
                if a.side == 0:
                    dps *= self.mods.get("dot_mult", 1.0)
                kind = {7: 1, 8: 3}.get(d[0], d[0])
                for x in tg:
                    if kind in (1, 2, 3, 4, 5):
                        if x.side == 1 and self._relic_status_damage(kind):
                            continue
                        status = StatusDamage(dps, t + dur, a, v[4] / 100 if kind == 5 else 0.0)
                        x.status_dots[kind] = status
                        self._advance_effects(x, self._status_damage_ticks(x, kind, status), action_bound=False)
                    else:
                        x.dots.append([dps, t + dur, False, a])
            elif ty == 10:
                value, dur = (v[1] + v[2] * lv) * scale.get(act["id"], {}).get(2, 1.0), v[3] + v[4] * lv
                for x in tg:
                    if int(d[0]) == 1 and a.side == 1 and x.side == 0:     # 敌人降我方的最大生命（幽灵领主的 UB）
                        self._cut_max(x, x.base_max * value / 100.0 if v[0] == 2 else value, dur)
                        continue
                    self._aura(a, x, int(d[0]), v[0] == 2, value, dur)
            elif ty == 15:
                if not self._summon(a, tg[0] if tg else a, int(d[1]), int(d[2]), v[6],
                                    action_id=act["id"], skill_level=lv):
                    self.skipped[ty] = self.skipped.get(ty, 0) + 1
            elif ty == 16:
                amt = v[0] + v[1] * lv
                for x in tg:
                    if d[0] in (1, 4):
                        x.tp = min(1000.0, x.tp + amt * ((1 + x.stat("tpup", t) / 100.0) if d[0] == 1 else 1.0))
                    elif not (x.side == 1 and self.mods.get("enemy_tp_guard")):
                        tp_cut = self.labyrinth.tp_cut if x.side == 1 and self.labyrinth else 0
                        tp_loss = amt * (1 - tp_cut / 100)
                        x.tp = max(0.0, x.tp - tp_loss)
            elif ty == 20:
                for x in tg:
                    x.taunt_until = t + (v[0] + v[1] * lv)
            elif ty == 21:
                for x in tg:
                    x.invuln_until = max(x.invuln_until, t + (v[0] + v[1] * lv))
            elif ty == 46:
                hits = timing.get(str(act["id"])) or [(0.0, 1.0)]
                if frozen:
                    hits = [(0.0, weight) for _, weight in hits]
                effects = self._ratio_damage_hits(start, hits, a, tg, act["id"], d, v, lv, raw_ratio_damage)
                if cut_in is None:
                    self._advance_effects(a, effects)
                else:
                    cut_in(effects)
            elif ty == 49 and d[0] == 1 and v[0] == 100:
                for x in tg:
                    x.buffs = [buff for buff in x.buffs
                               if not buff[1] or _is_debuff(buff[0], buff[1])]
            elif ty == 49 and d[0] == 2 and v[0] == 100:
                for x in tg:
                    x.buffs = [buff for buff in x.buffs if not _is_debuff(buff[0], buff[1])]
                    if self.labyrinth and x.side == 0:
                        self._apply_player_difficulty(x)
            elif ty == 48:
                power = a.stat("matk" if d[0] == 2 else "atk", t)
                per, dur = v[0] + v[1] * lv + (v[2] + v[3] * lv) * power, v[4] + v[5] * lv
                for x in tg:
                    if d[1] == 2:
                        x.dots.append([per, t + dur, "tp", a])
                    else:
                        x.dots.append([per * (1 + a.stat("hprec", t) / 100.0), t + dur, "skill_heal", a])
            elif ty == 83:
                if d[0] == 2:
                    for x in tg:
                        before = x.speed(t)
                        x.hastes = [h for h in x.hastes if len(h) < 3 or h[2] != act["id"]]      # 同一个动作再放一次：续上时间，不再叠一层
                        x.hastes.append([v[0] + v[1] * lv, t + v[2] + v[3] * lv, act["id"]])
                        if self.recruit_trace is not None and a.side == x.side == 0:
                            count = self.recruit_trace["speed"].setdefault(f"{a.name}→{x.name}", [0, 0])
                            count[int(x.speed(t) <= before)] += 1
            elif ty == 59 and d == [1, 0, 0] and v[1] > 0 and 0 < v[0] <= 1:
                for x in tg:
                    x.heal_inhibits[act["id"]] = (v[0], t + v[1])
            elif ty == 60 and d == [5, 1, 1]:
                for x in tg:
                    x.hit_mark = (int(v[1]), int(v[0]), v[2], t + v[4])
            elif ty == 71 and d[0] == 1:
                stat = "matk" if v[0] == 2 else "atk"
                recovery = (v[1] + v[2] * lv + v[3] * a.stat(stat, t)) * (1 + a.stat("hprec", t) / 100)
                for x in tg:
                    x.death_ward = (t + v[5] + v[6] * lv, recovery, a)
            elif ty == 72:
                kind = {1: "phys", 2: "magic", 3: "all"}.get(d[0], "all")
                for x in tg:
                    x.cuts[id(a), act["id"]] = (kind, v[0] + v[1] * lv, t + v[2] + v[3] * lv)
            elif ty == 123 and act["id"] in (135600301, 435600301):
                # 诗夏 and her duplicate share this stance; a separate transformation also uses 123.
                if any(m.x > a.x for m in self._mates(a)):
                    a.front_guard_pct = v[0] + v[1] * lv
                    a.front_guard_until = t + v[2] + v[3] * lv
            elif ty == 130:
                for x in tg:
                    x.harmonized_until = max(x.harmonized_until, t + v[0])
            elif ty == 22 and d[0] == 1 and d[2] == 0 and (v[0] == -1 or sk.get("id") in labyrinth_env.HP_PHASE_SKILLS):
                index = int(d[1]) % 100 - 1
                for x in tg:
                    if x.uid == int(d[1]) // 100 and 0 <= index < len(x.pats) and index != x.pattern_index:
                        x.pattern_index = index
                        x.idx = 0
                        x.next_code = self._peek(x)
            elif ty == 74:
                # 熔岩龙：打到的人越少越疼。v1 − v2 ×（人数 − 1），最少 1 倍，乘在目标动作的第 d2 个数值上
                n = len(tg)
                scale.setdefault(int(d[0]), {})[int(d[1])] = max(1.0, v[0] - v[1] * (n - 1))
            elif ty in (23, 28):
                if len(tg) > 1 and (scoped := hp_branch_children(act, by_id)):
                    yes, no = scoped
                    targets = {}
                    for target in tg:
                        pick = yes if self._cond(a, act, [target]) else no
                        if pick:
                            targets.setdefault(pick, []).append(target)
                    branch_targets.update(targets)
                    queue[0:0] = [by_id[pick] for pick in targets]
                    if timing:
                        queue.sort(key=priority)
                    continue
                ok = self._cond(a, act, tg)
                if ok is None:                         # 不认识的条件：按“不成立”走，记一笔
                    self.skipped[ty] = self.skipped.get(ty, 0) + 1
                    ok = False
                pick = d[1] if ok else d[2]
                if pick and int(pick) in by_id:
                    queue.insert(0, by_id[int(pick)])
                    if timing:
                        queue.sort(key=priority)
            elif act["id"] in field_branches:
                field, active, inactive = field_branches[act["id"]]
                pick = active if self.fields.get((id(a), field), 0.0) > t else inactive
                if pick in by_id:
                    queue.insert(0, by_id[pick])
                    queue.sort(key=priority)
            elif ty == 45:                             # 技能计数 +1（上限 v1）。“第一次放才有的大效果”都是：计数 < 1 时走大的那支，放完这里加一
                cid, lim = int(d[0]), int(v[0]) or 99
                for x in (tg or [a]):
                    x.counters[cid] = min(lim, x.counters.get(cid, 0) + 1)
            elif ty == 35:                             # 特殊标记：v2 = 标记编号，v4 = 加 / 减几层，v1 = 上限，v3 = 持续
                sid, top, delta = int(v[1]), int(v[0]) or 99, int(v[3])
                for x in tg:
                    cur = self._mark(x, sid)
                    until = t + float(v[2]) if delta > 0 else (x.marks.get(sid) or [0, t])[1]
                    x.marks[sid] = [float(max(0, min(top, cur + delta))), until]
            elif ty == 133:
                # 赋活之线：关联动作只在被标记的队友释放 UB 后回 TP。
                refund = by_id.get(int(d[0]))
                if not refund or refund["t"] != 16 or refund["d"][:2] != [1, -1]:
                    self.skipped[ty] = self.skipped.get(ty, 0) + 1
                    continue
                mark, count, cap = map(int, v[:3])
                amount = refund["v"][0] + refund["v"][1] * lv
                for x in tg:
                    x.marks[mark] = [min(cap, self._mark(x, mark) + count), t + v[3]]
                    x.ub_tp_refunds[mark] = amount
            elif ty == 125 and d[0] == 3 and d[1] > 0:
                for x in tg:
                    x.untargetable_mark = int(d[1])
            elif ty == 99 and d == [2, 1, 0]:
                rate, duration = v[0] + v[1] * lv, v[2] + v[3] * lv
                for x in tg:
                    self.speed_fields[a.side].append((x.x, v[4], rate, t + duration))
            elif ty == 105:                            # 环境效果（比如「妨魔塵」）：只记它在不在，别的技能会看
                self.env[int(d[1])] = t + float(v[0])
            elif ty == 114:                            # 铁气守护：全队受击共用施放者的层数
                for x in tg:
                    x.marks[int(v[0])] = [float(v[1]), t + float(v[3])]
                    if d[0] in by_id and d[1] in by_id:
                        self.iron_guards[x.side] = (x, int(v[0]), v[2], by_id[d[0]], by_id[d[1]], lv)
            elif ty == 37:
                power = a.stat("matk" if d[0] == 2 else "atk", t)
                per, dur = v[0] + v[1] * lv + (v[2] + v[3] * lv) * power, v[4] + v[5] * lv
                self.fields[id(a), act["id"]] = t + dur
                party_field = act["id"] == 129600108 and v[6] == ALL_RANGE
                for x in (self._mates(a) if party_field or not tg or tg[0].side != a.side else tg):
                    x.dots.append([per * (1 + a.stat("hprec", t) / 100.0), t + dur, "skill_heal", a])
            elif ty == 36:
                dur = v[4] + v[5] * lv
                self.fields[id(a), act["id"]] = t + dur
                if (act["id"] == 129600104 and d == [5, 0, 0] and act["tt"] == 7
                        and v[6] == ALL_RANGE and 1 in add.get(act["id"], {})):
                    # CN 129600103 adds 1.2 × MATK to v1. The field itself adds
                    # 1.2 × ATK via v3, regardless of each target's damage type.
                    per = v[0] + v[1] * lv + (v[2] + v[3] * lv) * a.stat("atk", t)
                    for x in self._others(a):
                        if "pdef" in x.st and "mdef" in x.st:
                            x.adaptive_fields.append((per, t + dur, a))
                        else:
                            self.skipped[ty] = self.skipped.get(ty, 0) + 1
                elif d[0] in (3, 4):
                    attack, defense = ("matk", "mdef") if d[0] == 4 else ("atk", "pdef")
                    power = a.stat(attack, t)
                    per = v[0] + v[1] * lv + (v[2] + v[3] * lv) * power
                    for x in self._others(a):
                        amount = per / (1 + max(0.0, x.stat(defense, t)) / 100.0)
                        x.dots.append([amount, t + dur,
                                       "magic" if d[0] == 4 else "phys", a])
                else:
                    self.skipped[ty] = self.skipped.get(ty, 0) + 1
            elif ty == 38:
                value, dur = v[0] + v[1] * lv, v[2] + v[3] * lv
                self.fields[id(a), act["id"]] = t + dur
                side = self._mates(a) if int(d[0]) % 10 == 0 else self._others(a)
                for x in side:
                    self._aura(a, x, int(d[0]), d[1] == 2, value, dur)
            elif ty in (26, 27):
                # 数值修正：把目标动作的第 d2 个数值 加上 / 乘上 (v2 + v3×等级) × 某个量（v1 说是哪个量：7 物攻、8 魔攻、9 物防、10 魔防、4 目标数、0 自己的血量比例、1 掉了多少血）
                key = int(v[0])
                x = tg[0] if tg else a
                val = {7: a.stat("atk", t), 8: a.stat("matk", t), 4: float(len(tg)),
                       0: a.hp / a.max_hp, 1: 1 - a.hp / a.max_hp}.get(key)
                if key in (9, 10):
                    if not tg:
                        continue
                    val = self._defense(x, "phys" if key == 9 else "magic", harmonize=False)
                elif 20 <= key < 30:                   # 技能计数
                    val = float(a.counters.get(key - 20, 0))
                elif 200 <= key < 300 or 2112 <= key < 3000:      # 标记层数
                    val = float(self._mark(x, key - (200 if key < 300 else 2000)))
                elif key == 2:                         # 已经打倒几个敌人
                    val = float(sum(1 for z in (self.foes if a.side == 0 else self.ours) if not z.alive))
                elif key == 6:
                    # 这个技能到这一步一共打出了多少伤害（所有目标加起来）。只在“敌人拿它去降我方最大生命”时算——幽灵领主的 UB：
                    # 范围里的人各掉一截血，再把范围里每个人的最大生命降掉“这一下的总伤害”。所以范围里只有一个人时她活得下来，
                    # 站了两个以上就一起倒（2026-11-27 拿 9 场真机记录核的）。别的用法（巨大吞拿鱼的 UB、我方十几个技能）没核过，照旧不算
                    target = by_id.get(int(d[0]))
                    if a.side == 1 and target is not None and target["t"] == 10 and int(target["d"][0]) == 1:
                        val = sum(raw_ratio_damage.values())  # 按未减免的伤害累加
                if val is not None:
                    amount = (v[1] + v[2] * lv) * val
                    cap = v[3] + v[4] * lv                 # 加成有上限（v4 + v5×等级）
                    if ty == 26 and cap > 0:
                        amount = min(amount, cap)
                    slot = add.setdefault(int(d[0]), {}) if ty == 26 else mul.setdefault(int(d[0]), {})
                    slot[int(d[1])] = slot.get(int(d[1]), 0.0 if ty == 26 else 1.0) + amount if ty == 26 else slot.get(int(d[1]), 1.0) * amount
                else:
                    self.skipped[ty] = self.skipped.get(ty, 0) + 1
            elif ty == 110 and d[0] == 0 and v[2] == -1:
                for target in tg:
                    target.dot_vulnerability = (v[0], t + v[1], v[6])
            elif ty in (2, 3, 7, 17, 18, 19, 90, 92, 93, 94, 95):
                pass                                   # 移动、击退、换目标、触发条件、被动：不影响这里的粗算
            else:
                self.skipped[ty] = self.skipped.get(ty, 0) + 1

    def _act(self, a: Actor) -> None:
        code = a.next_code
        t = self.t
        if a.stun_until > t:
            a.next_time = a.stun_until + 0.05
            return
        if code == "ub" and a.tp < TP_CAP:
            code = self._peek(a)
        a.action_id += 1
        unit_timing = self._timing_profile(a)
        skill_timing = unit_timing.get("skills", {}).get(str(a.sk.get(str(code), {}).get("id")))
        # Summer Eris's opening crown is a status setup before her first action
        # TP. Its self TP-up reduction applies immediately, even on the SET path.
        opening_crown = a.sk.get(str(code), {}).get("id") == 1350102
        gain_tp_at_start = a.side == 0 and bool(unit_timing) and not opening_crown
        if code != "ub" and gain_tp_at_start:
            grant_action_tp(a, t)
        if code != "ub":
            a.idx += 1
        if code == "ub":
            if a.side == 0:
                a.ub_ready_after = t + ANIM_UB
            spend_ub_tp(a, t)
            a.ub_count += 1
            if a.side == 1:
                self.enemy_ub.append(round(t, 1))
            ub = a.sk["ub"]
            cut_in_timing = (skill_timing[2] if a.side == 1 and skill_timing
                             and unit_timing.get("ub_cut_in") == ub.get("id") else None)
            if cut_in_timing:
                run_cut_in(lambda schedule: self._skill_effects(a, ub, "ub", cut_in_timing, cut_in=schedule))
            else:
                self._apply(a, ub, "ub")
            for mark, amount in tuple(a.ub_tp_refunds.items()):
                if self._mark(a, mark):
                    a.marks[mark][0] -= 1
                    a.tp = min(1000.0, a.tp + amount * (1 + a.stat("tpup", t) / 100))
                if not self._mark(a, mark):
                    del a.ub_tp_refunds[mark]
        elif code == 1:
            tg = self._targets(a, {"tt": 3, "ta": 1, "tc": 1, "rg": -1}, {})
            normal = unit_timing.get("normal", ())
            hits = normal[2] if len(normal) > 2 else ()
            source_pose = self.data.spine_geometry_trial.get(str(a.uid))
            target_pose = self.data.spine_geometry_trial.get(str(tg[0].uid)) if len(tg) == 1 else None
            launch = self.data.normal_projectile_trial.get(str(a.uid))
            if launch and source_pose and target_pose and len(target_pose["center_boxes"]) == 1:
                self._advance_effects(a, self._normal_projectile_hits(a, tg[0], launch, source_pose, target_pose))
            elif hits:
                self._advance_effects(a, self._normal_hits(a, tg, hits))
            else:
                for x in tg:
                    self._normal_damage(a, x)
        else:
            if skill_timing and skill_timing[2] and not opening_crown:
                self._advance_effects(a, self._skill_effects(a, a.sk[str(code)], str(code), skill_timing[2]))
            else:
                self._apply(a, a.sk[str(code)], str(code))
        if code != "ub" and not gain_tp_at_start:
            grant_action_tp(a, t)
        if a.first_action_tp:
            a.tp = min(1000, a.tp + a.first_action_tp)
            a.first_action_tp = 0
        kind = _code_kind(code)
        if self.recruit_trace is not None and a.side == 0:
            counts = self.recruit_trace["casts"].setdefault(a.name, {})
            counts[str(code)] = counts.get(str(code), 0) + 1
        a.next_code = self._peek(a)
        anim = ANIM_ENEMY if a.side == 1 else ANIM_UB if kind == "ub" else ANIM_ATTACK if kind == "attack" else ANIM_SKILL
        if kind == "attack" and unit_timing.get("normal"):
            anim = unit_timing["normal"][1] or anim
            if hits:
                anim = max(anim, hits[-1][0])
        elif kind != "ub" and skill_timing:
            _, duration, offsets = skill_timing
            if duration is not None:
                anim = duration
            if offsets:
                anim = max(anim, max(hits[-1][0] for hits in offsets.values()))
        standby_at = max(a.normal_ready, t + anim)
        a.standby_at = standby_at if unit_timing else None
        a.next_time = standby_at + self._cast(a, a.next_code)

    def _tick(self) -> None:
        t = self.t
        for fields in self.speed_fields:
            fields[:] = [entry for entry in fields if entry[3] > t]
        if self.ex_triggers:
            self._trigger_ex()
        self._relic_tick(int(t))
        for a in self.ours + self.foes:
            if not a.alive:
                continue
            for kind, status in list(a.status_dots.items()):
                if status.until + 1e-6 < t or (a.side == 1 and self._relic_status_damage(kind)):
                    del a.status_dots[kind]
            for dps, until, effect, src in a.dots:
                if until + 1e-6 < t:
                    continue
                if effect == "tp":
                    a.tp = min(1000.0, a.tp + dps)
                elif effect in ("phys", "magic"):
                    self._hurt(src, a, dps, effect, tp_rate=0.0, pierce=True)
                elif effect:
                    self._heal(src, a, dps, skill=effect == "skill_heal")
                else:
                    self._dot_hit(src, a, dps)
            for base, until, src in a.adaptive_fields:
                if until + 1e-6 < t:
                    continue
                pdef, mdef = self._defense(a, "phys"), self._defense(a, "magic")
                magic = mdef < pdef
                kind, defense = ("magic", mdef) if magic else ("phys", pdef)
                dealt = max(0.0, 1 + src.mod("dealt_m" if magic else "dealt_p", t) / 100.0)
                stress_out = self.stress_damage.get("out" if src.side == 0 else "enemy_out", 1.0)
                self._hurt(src, a, base * dealt * stress_out / (1 + defense / 100.0), kind, tp_rate=0.0)
            a.adaptive_fields = [field for field in a.adaptive_fields if field[1] > t]
            a.dots = [x for x in a.dots if x[1] > t]
            a.buffs = [x for x in a.buffs if x[3] > t]
            a.barriers = [x for x in a.barriers if x[2] > t and x[1] > 0]
            if a.hp_downs:
                a.hp_downs = [x for x in a.hp_downs if x[1] > t]
                self._remax(a)
            regen = self.mods.get("regen", 0.0)
            if regen and a.side == 0:
                self._heal(a, a, regen)
            if a.side == 1 and t >= relic_combat.RELIC_DOT_FIRST_TICK:
                for kind in (9, 3, 1):
                    if damage := self._relic_status_damage(kind):
                        self._dot_hit(None, a, damage)

    def _relic_status_damage(self, kind):
        return relic_combat.status_damage(self.mods, kind, self.t)

    def _has_dot_status(self, target: Actor, kind: int) -> bool:
        status = target.status_dots.get(kind)
        return bool((status and status.until > self.t)
                    or (target.side == 1 and self._relic_status_damage(kind)))

    def _status_damage_ticks(self, target, kind, status):
        start = self.t
        for tick in range(1, floor(status.until - start + 1e-6) + 1):
            yield start + tick
            if target.status_dots.get(kind) is not status:
                break
            if target.side == 1 and self._relic_status_damage(kind):
                del target.status_dots[kind]
                break
            self._dot_hit(status.source, target, status.amount * (1 + status.growth * (tick - 1)))

    def _dot_hit(self, src, target, amount):
        allied_damage = target.side == 1 and (src is None or src.side == 0)
        relic_bonus = self.mods.get("dot_pct", 0.0) if allied_damage else 0.0
        bonus, until, cap = target.dot_vulnerability
        if self.t <= until and until > 0.0:
            amount *= 1 + (bonus + relic_bonus) / 100
        else:
            cap = 0.0
            if relic_bonus:
                amount = min(500_000, amount * (1 + relic_bonus / 100))
        if self.labyrinth and allied_damage and src is None:
            amount = int(labyrinth_env.attenuate_damage(amount) * (1 - self.labyrinth.damage_cut / 100))
        if cap > 0:
            amount = min(amount, cap)
        self._hurt(src, target, amount, "dot", tp_rate=0.0, pierce=True)

    def _relic_hit(self, target, amount, kind):
        self._hurt(None,target,amount,kind,tp_rate=0)

    def _relic_tick(self, second):
        relic_combat.apply_set_tick(self, second)

    def run(self) -> Result:
        while True:
            live = [a for a in self.ours + self.foes if a.alive]
            if not any(a.side == 0 for a in live) or not any(a.side == 1 for a in live):
                break
            nxt, when, interrupt = next_actor_action(live, self.ours, self.t)
            effect_time = self.effects[0][0] if self.effects else float("inf")
            standby_time = min((a.standby_at for a in live if a.standby_at is not None), default=float("inf"))
            event_time = min(when, self.next_tick, effect_time, standby_time)
            if event_time > self.limit:
                self.t = self.limit
                break
            for actor in live:
                if actor.front_guard_until > self.t and not any(m.x > actor.x for m in self._mates(actor)):
                    actor.front_guard_until = 0.0
                if actor.motion_return and actor.motion_return[0] <= event_time:
                    _, actor.x = actor.motion_return
                    actor.motion_return = None
            if self.next_tick == event_time:
                self.t = self.next_tick
                self.next_tick += 1.0
                self._tick()
                continue
            if effect_time == event_time:
                self.t, _, actor, action_id, effects = heappop(self.effects)
                if actor.alive and action_id is None:
                    self._advance_effects(actor, effects, action_bound=False)
                elif actor.alive and actor.action_id == action_id:
                    if actor.stun_until <= self.t:
                        self._advance_effects(actor, effects)
                    else:
                        actor.action_id += 1
                continue
            if standby_time == event_time:
                self.t = standby_time
                for actor in live:
                    if actor.standby_at == standby_time:
                        actor.standby_at = None
                        actor.next_time = self.t + self._cast(actor, actor.next_code)
                continue
            self.t = when
            if interrupt:
                nxt.next_code = "ub"
            self._act(nxt)
        win = not any(a.alive for a in self.foes)
        left = sum(a.hp for a in self.foes if a.summoner is None) / max(1.0, self.total_foe_hp)
        team = [a for a in self.ours if a.summoner is None]
        return Result(win=win, time=round(self.t, 1), deaths=list(self.deaths), left=round(left, 4), alive=sum(1 for a in team if a.alive),
                      dealt={a.name: round(a.dealt) for a in team}, taken={a.name: round(a.taken) for a in team},
                      enemy_ub=list(self.enemy_ub), skipped=dict(self.skipped),
                      enemy_hp=tuple(a.hp if a.alive else 0.0 for a in self.stage_enemies))


def simulate(data: Data, team: list[str], stage: str, mods: dict[str, float] | None = None,
             limit: float = 90.0, seed: int = 7, *, enemy_start_hp: tuple[float | None, ...] | None = None) -> Result:
    # The UI fixes positions by character. Resolve simultaneous events in a
    # consistent order even when callers supply the same lineup in another order.
    ordered = sorted(team, key=lambda name: (data.units[name]["range"], data.units[name].get("id") or 0, name))
    return Battle(data, ordered, stage, mods, limit, seed, enemy_start_hp=enemy_start_hp).run()


def simulate_boss_chain(data: Data, stage: str, formations: list[tuple[list[str], dict]], *,
                        enemy_start_hp: tuple[float | None, ...] | None = None) -> list[Result]:
    """Simulate consecutive parties against one wave, carrying its original enemies' HP."""
    results = []
    for team, mods in formations:
        result = simulate(data, team, stage, mods, enemy_start_hp=enemy_start_hp)
        results.append(result)
        if result.win:
            break
        enemy_start_hp = result.enemy_hp
    return results
