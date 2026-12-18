"""局内策略（纯计算，不碰画面）：带谁上场、开局选谁、招募选谁、印记选什么属性、遗物选哪个。

方向（2026-11-18 用户定的，账号是高练度全角色）：
- 不用每场都带坦克和治疗（奶妈和坦克一个道理：不需要就不选、不上）：所有的关第一次打都先不上坦克治疗、全输出、尽快打完，
  没打过再换——重打时才看谁点名要（对策表里写了 need 的，或者首领战编组页面上「对首领的有效效果」里游戏自己写着“坦克型”的），
  并换成带坦克、带治疗的稳妥队；而且只在队伍真的倒了的时候，时间到了输的（人还活着）是伤害不够，照样全输出。开局三人和招募也一样，坦克和治疗排在最后。
- 坦克要站在最前面才有意义（站位数最小，data/characters.json 的 pos）：坦克前面还站着别人，这个坦克就不算数。
- 敌人是一群还是一个：一群时先带打一群的输出，一个大敌人时先带打单体的（data/characters.json 的 hits）。
- 物理队和法队分开：一队里的输出、破防、增益、减益尽量是同一种伤害类型（每个角色是物理还是魔法见 data/characters.json 的 atks）。
- 同一角色不同版本可以同队，同一版本只占一位。
- 2026-11-18 晚（真机上厄勒克特拉夫人三次没打过之后）用户又定的：
  · 厄勒克特拉夫人默认就带一个坦克（对策表里写 always 的职能第一次打就带）；区域 3 首领只用一队打。
  · 打输了看是怎么输的：从最前面开始一个个倒 → 加坦克；全队血量一起崩 → 加治疗；时间到了人还活着 → 伤害不够，保命的人留着、把输出换一批。
    加过的坦克 / 治疗不会再拿掉（那一趟第三次又退回了不带坦克的队）。
  · 选人看强度：给每个角色标了强度档（data/characters.json 的 power），别的条件一样时先带强的，强的增益 / 强化排在弱的输出前面。

- 2026-11-19（真机第六趟之后）用户又定的：
  · 敌人是一群还是一个要真的管用：每个角色擅长打一群还是打一个，改成按技能说明标（data/characters.json 的 hits，320 个里 284 个有）。
  · 极难里机制很强的关（好朋友X、美空、几组装置……对策表里 mech = true 的）第一次打就按机制来：攻略点名的效果先带齐。
  · 其他的关先定队伍路线——看名单里哪种队凑得最好（暗属性法队、火属性物理队……，同属性有加成、物理和魔法不混），
    对策表里写了敌人吃哪边（side）的照它来——再在这条路线里挑人。
  · 要带奶的时候不一定带职能是“治疗”的：技能里能给全队回血的都算（data/characters.json 的 heals），谁强带谁（比如厄里斯）。
    毒液沙罗曼蛇带奶、不用坦克：它是全队血量一起掉，才一个个倒的。
  · 打输了怎么分“要坦克 / 要奶”补了一条：第一个人倒下以后，后排的人没站到最前面也一直在掉血 → 是全队一起掉血，要奶。

- 2026-11-19 晚（真机第八趟之后）：用户要“以后战斗一次过”，那一趟输的三场逐场看过以后加的——
  · 自损的角色（杏奈：用完连结爆发自己大幅降防、残血自爆；伊莉亚：每个技能都扣自己的血）不站全队最前面：那一趟两场输的都是她站最前面、几秒就倒；
  · 极难、首领战里站最前面的人越肉越好（不是硬带坦克，是同样好的队里挑前面扛得住的）；
  · 这一局里赢过的人优先沿用（那一趟物理队连赢六场，打首领却换了一队没上过场的法队）；
  · 熔岩龙：站位要集中（对策表的 pack）；冰霜魔狼、愤怒巨龙：多目标，要打一群的输出（need_hit）；对策表可以点名角色（picks）；
  · 输过的队不原样再上；输的那一队已经带了奶 / 有人顶着还是倒 → 奶带两个、另一种保命位一起加；
  · 首领战失败页面上还有人活着、但倒了一大半：不算“时间到了伤害不够”，按战斗中是怎么倒的来分；
  · 纯竞技场用的角色不上（data/characters.json 的 pvp：只标攻略站“竞技场评价很高、打怪两项评价都低”的，两边都强的不动）。
  同一晚用户又要“查敌我双方的数值、技能、机制，每场上最优解”——能查到的部分：
  · 对策表每个敌人记了面板数值（stats）和技能各打谁（moves），并写了 hits = 它的技能打我方最前面几个人、是物理还是魔法；
    会挨打的位置上的人按“对这种伤害的耐打程度”（Unit.tough_p / tough_m）加分，自损的不站这些位置，坦克也按这种伤害挑；
  · 对策表写了敌人吃哪边（side）：现在是每一队都按它实际是哪边加减分再比（以前另一边的强角色混进路线时，吃的那一边的队排不上来）；
  · 敌人技能的倍率查不到，所以算不出“哪一队最快”——这里做的仍然是按规则打分，不是模拟战斗。
- 2026-11-19 夜：用户要“学战斗的数值计算，按伤害、回复的公式算，每场确定最优解”，随后又定：
  **“之前定的每场战斗选人规则都推倒，按新的模拟来。”** 倍率找到了（公开的 Expugn/priconne-diff），做了战斗估算
  （battle.py 推演、advisor.py 挑队、data/battle.json 是数据）。现在的分工：
  · 极难和区域 3 首领（估算认得敌人、名单里认得的人够 5 个）：上面这些规矩都不作数了——这个文件排出来的几队只当搜索的起点，
    估算在整个名单里换人推演，上估算最好的一队（flows/walk.py 的 _estimate）。带不带坦克、带不带奶、哪一边、谁站最前面、
    要不要打一群的输出、是不是竞技场角色，都不再由规则定。plan_of() 是给它用的：按挑好的五个人补出谁上谁下。
  · 估算管不了的地方还是这个文件：普通小怪战、敌人没认出来的战斗、名单里认得的人不够、估算关掉（walk.estimate = false）的时候；
    开局三人、招募、印记、遗物、商店也还是这里的规则（估算只管“这一场上哪五个人”）。
- 2026-11-19 傍晚（真机第七趟之后）用户又定的：
  · 名单里没有坦克的时候，可以让够肉的前排顶在最前面当坦克用（那一趟打厄勒克特拉夫人：名单 27 人没有一个坦克，工具三次都上同一队全输出；
    用户换成 纯（夏日）站最前面就打过了）。谁肉看 data/characters.json 的 tough（按资料站的生命值、物防、魔防算的耐打程度，一般坦克 = 1）。
  · 迷宫遗物优先选削弱（弱体）系列，其次加速。
- 2026-11-27（正式版 V1.06，两个玩家的排查包）：
  · 幽灵领主：它的 UB 打“最前面的人和她周围”，范围里站了两个以上就一起倒，只站一个她反而活得下来（手头 9 场输的记录都是这么倒的）。
    用户要“按攻略上一个坦克和四个后排”：对策表给它写了 spread——最前面只留一个人，其余的人都要比她靠后这么多。规则排队和战斗估算都照这个来
    （估算只在站位拉开的队里挑；battle.py 也把这一下补上了）。第一次打就带坦克站最前面（always），名单里没有坦克就让最耐打的前排顶。
  · 攻略点名要范围输出的关（need_hit = aoe：回复装置、破防装置、炸弹装置、美空……）以前只是“加一点分”，被同属性加成和“沿用赢过的人”盖过去，
    排出来的还是一队打单体的。现在：**极难关**里这种关会打一群的输出至少要 AOE_WANT 个（名单里没那么多就有几个带几个）；首领战不动。
    页面上没有名字、画面也认不出是哪一组的极难关，按“要范围输出”排（没见过的那两组——回复装置、炸弹装置——攻略都点名要范围输出）。

出处（细节见开发计划「策略细则」）：
- note ω4.1《黎明界ラビリンスで「スコアを高くするために」考えていること》（日服，目标极难全踩、稳定 5 万分）：
  除最终首领外，每场赢了给的金币随剩余秒数涨，所以要最快打完；普通战带强力范围输出、自己回 TP 的输出、能给全队回 TP 的角色；
  巨型魔像双防是 0、不用坦克；冰霜魔狼多带输出比堆持续伤害快；毒液沙罗曼蛇、厄勒克特拉夫人、暗黑滴水嘴兽前排放坦克。
- note あのあれ《黎明界ラビリンスで高得点を取るために意識していること》：普通战 5～20 秒打完；开局没有专职坦克；
  角色属性优先 火 ≧ 暗 > 光 >>>> 风 ≧ 水。
- GameWith《難易度5攻略まとめ》《攻略と報酬》：首领的有效效果；究极守护者血量 50% 以上物理队、以下法队；各公会开局推荐（面向一般练度）。
- 巴哈姆特讨论串：路上的战斗打得越快拿的金币越多。
- 属性加成（GameWith / rwiki）：同属性上场 2 / 3 / 4 / 5 人，这个属性的角色伤害 +5% / 10% / 25% / 50%；敌人有弱点属性时另有加成。
- 早先那条“开局必须带坦克”（note あまうさ）是面向一般练度的，按用户的方向不再用。

职能用游戏自己的 8 类（角色卡右下角的图标）：坦克 tank、治疗 heal、攻击 attack、破防 break、
强化 support（回 TP、加速）、增益 buff、减益 debuff、干扰 jam。

极难、区域 3 首领、最终首领各有各的对策（data/counters.json，按攻略整理）：认出敌人以后，choose_team 的 tweak
就是表里那一条——need（一定要带的职能）、roles（某种职能加减分）、profiles（先用哪种打法）、
effect（要从「有效效果」页签里优先带几个，只有攻略点名要持续伤害 / 降攻这类特定效果时才用）、
sides（首领战每一队是物理队还是法队）。
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from importlib import import_module
from itertools import combinations
from typing import Any, Iterable, Sequence

try:
    abilities = import_module(".abilities", __package__)
except ModuleNotFoundError as exc:
    if exc.name != f"{__package__}.abilities":
        raise
    abilities = None

ROLES = ("tank", "heal", "attack", "break", "support", "buff", "debuff", "jam")
GUARD = ("tank", "heal")                               # 保命的两种职能：不需要就不带
ATTRS = ("fire", "water", "wind", "light", "dark")
DAMAGE = ("attack", "break")

PROFILES = ("fast", "burst", "steady", "sturdy")
# 每种战斗第 1、2、3 次打各用哪种打法：先全输出，输了才换稳妥的
ATTEMPTS = {"normal": ["fast", "steady", "sturdy"], "extreme": ["burst", "steady", "sturdy"], "boss": ["burst", "steady", "sturdy"]}
SIDES = ("phys", "magic")
SIDE_CN = {"phys": "物理队", "magic": "法队"}
ABILITY_POINTS = 30.0  # 100 分的一个能力标签约值一个首发输出位
GUIDE_METRIC = {"patk_down": "patkdown", "matk_down": "matkdown", "tp_start": "tpopen"}
TARGETS_CN = {"multi": "敌人是一群，打一群的输出优先", "single": "敌人是一个，打单体的输出优先"}
EFFECTIVE = 40.0                                       # 对策要特定效果时：有这种效果的角色每个加多少分（比一个主力输出位还高：攻略点名的对策先带齐）
MECH = 150.0                                           # 机制很强的关（对策表里 mech = true）：有这种效果的角色每个加这么多——别的都靠后，先把机制带齐
TAG_CN = {"tp_start": "开局充能", "tp_start_phys": "开局给物理角色充能", "dot": "持续伤害", "patk_down": "降物攻", "matk_down": "降魔攻", "top": "攻略推荐",
          "selfharm": "自损"}
NEED = 40.0                                            # 对策表里写着“一定要带”的职能：队里有就加这么多（名单里没有也没办法）
NEED_GUARD = 200.0                                     # 这一场定了要带的坦克 / 治疗：名单里有就一定带上——而且坦克得站在最前面才算，所以挡在坦克前面的人会被换掉
# 没有坦克时拿肉的前排顶上（2026-11-19 用户定的）：名单里一个坦克都没有、这一场又要坦克时，队里站最前面的那个人耐打程度
# （Unit.tough，一般坦克 = 1）到了 TOUGH_MIN，就算“有人顶在前面”。数是量出来的：坦克大多 0.9～1.1，一般的攻击 / 破防 0.07～0.12，
# 肉一点的前排 0.3～0.5（用户那一局手动打赢母鸡用的 纯（夏日）是 0.34，工具输掉的那一队最前面的 嘉夜 是 0.12）。
TOUGH_MIN = 0.3                                        # 耐打程度至少要有一般坦克的这么多，才敢让她顶在最前面
FRONT_ROW = 300                                        # 站位数比这个小的算前排
STAND_IN_ROW = 600                                     # 能顶的人得站在前排或中排（站位数比这个小）：让后排的人站全队最前面、别人都缩在她后面，那不叫顶
STAND_IN_FAILED = 40.0                                 # 上一次顶在最前面的人没顶住（从前面一个个倒）：这一次最前面的人不比她更肉就扣这么多（有更肉的就换，没有还是她）
PACK_FREE, PACK_STEP = 150, 12.0                       # 对策表写了 pack（站位要集中，比如熔岩龙）：其他人比最前面的人靠后超过 PACK_FREE 的部分，每 100 扣 PACK_STEP（每人各算）
TOUGH_ALL = 20.0                                       # 对策表写了 tough_all（会随机点杀脆皮的关：攻击装置、炸弹装置）：每个人按耐打程度加分 × min(耐打程度, 1)
HEAL_BACK = 15.0                                       # 对策表写了 heal_back（毒液沙罗曼蛇：前 3 个位置会被降攻击，而奶量看奶自己的攻击力）：有奶的人站最后两个位置加这么多，站前三个扣这么多
SPREAD_NEAR = 200.0                                    # 对策表写了 spread（敌人的大招打“最前面的人和她周围”：幽灵领主）：除了最前面那个人，每多一个站在这个范围里的扣这么多
                                                       # ——比“攻略点名的效果”（MECH 150）还大：带降魔攻的人站在范围里一样会一起倒，先把站位拉开，再在这样的队里挑人
AOE_WANT = 3                                           # 极难关里攻略点名要范围输出（need_hit = aoe）的：队里会打一群的输出至少要这么多个（名单里没那么多就有几个带几个）
MARK_ORDER = ["dark", "fire", "light", "water", "wind"]
ROLE_CN_S = {"tank": "坦克", "heal": "治疗", "attack": "攻击", "break": "破防", "support": "强化", "buff": "增益", "debuff": "减益", "jam": "干扰"}
SIDE_FULL = 4                                          # 一边的输出位（攻击 + 破防）凑到这么多个，招募就转去凑另一边
# 遗物三选一（高分向攻略 ω4.1 / あのあれ / 台服高分打法）：分数只看遗物个数、不看星数，所以路上拿星多的（升级快，也让商店多出便宜的 ★1）；
# 2026-11-19 用户定的：削弱（弱体）系列最厉害，优先选；其次加速。三个里有削弱就拿削弱（有几个拿星多的），没有削弱有加速就拿加速，
# 都没有再按老办法在剩下的里挑（星多的升得快，正好跨过 4 / 9 / 15 级的加分；强化 ≥ 暴击 > 守备）。
# （之前照高分向攻略写的是“各系列均衡着升，削弱前期加的火力少、不要一味堆”——以用户实际打出来的感受为准。）
SERIES_FIRST = ("weaken", "speed")
SERIES_WEIGHT = {"weaken": 1.3, "speed": 1.15, "power": 1.0, "crit": 0.95, "guard": 0.8, None: 0.4}
SERIES_CN_S = {"power": "强化", "speed": "加速", "crit": "暴击", "weaken": "削弱", "guard": "守备"}
SERIES_STEPS = (4, 9, 15)
STEP_BONUS = {4: 2.0, 9: 1.2, 15: 1.2}                 # 这一下正好让系列跨过 4 / 9 / 15 级：加多少分（4 级最要紧）


@dataclass
class Unit:
    """名单里的一张角色卡。key 由调用方定（比如 (页签, 第几张)），这里只原样带回去。"""
    key: Any
    role: str | None
    attr: str | None
    selected: bool = False
    effective: bool = False
    order: int = 0
    name: str | None = None                             # 认出来是哪个角色（头像库里有才有）
    tags: frozenset = frozenset()                       # 这个角色的特点（data/characters.json）
    atk: str | None = None                              # "phys" 物理 / "magic" 魔法（认出名字才有）
    base: str | None = None                             # 本名（去掉“（版本）”），供旧调用方传入
    hit: str | None = None                              # "aoe" 擅长打一群 / "single" 擅长打一个 / "both"；没有资料是 None
    pos: int | None = None                              # 站位（数越小越靠前，一队里最小的站最前面）；不认识名字是 None
    func: str | None = None                             # 实际按哪种职能用（游戏标的职能不合用时才有，比如标着治疗的强力增益）
    aid: str | None = None                              # 增益 / 支援是给物理队（"phys"）、法队（"magic"）还是两边（"both"）；不知道是 None
    power: float = 1                                    # 强度（data/characters.json 的 power，数字越大越强、没有上限）；不认识名字是 1
    heal: float = 0.0                                   # 会不会给队友回血（data/characters.json 的 heals）：≥1 = 有几个技能能给全队回，0.5 = 只能回一个人，0 = 不会
    pvp: bool = False                                   # 纯竞技场用的角色（data/characters.json 的 pvp）：不是坦克时基本不上
    tough: float = 0.0                                  # 耐打程度（data/characters.json 的 tough）：按生命值、物防、魔防算，一般坦克 = 1；不认识名字是 0
    tough_p: float | None = None                        # 只算挨物理伤害时的耐打程度（data/characters.json 的 tough_phys，一般坦克 = 1）；没有资料是 None，用 tough 代替
    tough_m: float | None = None                        # 只算挨魔法伤害时的（tough_magic）

    unlisted: bool = False
    abilities: dict[str, float | None] | None = None

    def __post_init__(self) -> None:
        if abilities is not None and isinstance(self.abilities, abilities.AccountRewardProfile):
            return
        if self.name and abilities is not None:
            scores = abilities.profile(self.name, self.unlisted)
            if self.abilities is not None:
                scores.update((k, v) for k, v in self.abilities.items() if v is not None)
            self.abilities = scores

    @property
    def kind(self) -> str | None:
        """编队时算哪种职能：有改写用改写的，没有就是游戏标的。"""
        return self.func or self.role

    @property
    def helps(self) -> str | None:
        """这个人算物理这边还是魔法这边：输出看她自己；增益、强化、减益看她帮的是哪边（"both" = 两边都行）。"""
        if self.kind in DAMAGE or self.aid is None:
            return self.atk
        return self.aid


def tough_vs(u: Unit, kind: str | None = None) -> float:
    """这个人对某一种伤害有多耐打：kind = "phys" / "magic"；别的（两种都有、不知道）或者没有分开的资料时用总的 tough。"""
    v = u.tough_p if kind == "phys" else u.tough_m if kind == "magic" else None
    return float(u.tough if v is None else v)


def can_heal(u: Unit) -> bool:
    """这个人算不算“有奶”：职能是治疗的，或者技能里能给全队回血的（2026-11-19 用户定的：不一定带纯奶）。"""
    return ability_score(u, "heal") > 0 if knows_ability(u, "heal") else u.kind == "heal" or u.heal >= 1


def ability_score(u: Unit, key: str) -> float:
    return min(100.0, max(0.0, (u.abilities or {}).get(key) or 0.0))


def has_abilities(u: Unit) -> bool:
    return bool(u.abilities and any(v is not None for v in u.abilities.values()))


def knows_ability(u: Unit, key: str) -> bool:
    return (u.abilities or {}).get(key) is not None


def ability_value(team: Sequence[Unit], targets: str | None, tweak: dict[str, Any] | None = None) -> float:
    if abilities is None or not any(u.abilities for u in team):
        return 0.0
    return float(abilities.team_value(team, targets, tweak))


def _weakness_value(team: Sequence[Unit], weak: str | None, targets: str | None, tweak: dict[str, Any]) -> float:
    """弱点只放大对应属性的已测伤害。默认 10% 是排队估值，可由攻略覆盖。"""
    if weak not in ATTRS:
        return 0.0
    tag = "d3" if targets == "multi" else "d1"
    weight = tweak["tag_weights"].get(tag, 1.0)
    if not isinstance(weight, (int, float)) or weight < 0:
        weight = 1.0
    factor = max(0.0, float(tweak.get("weak_damage_multiplier", 1.1)) - 1.0)
    return factor * weight * sum(ability_score(u, tag) for u in team if u.attr == weak) / 100.0


def ability_tweak(tweak: dict[str, Any] | None, side: str | None, targets: str | None) -> dict[str, Any]:
    """把攻略场景转成能力权重。对策明写的权重优先。"""
    tw = tweak or {}
    weights = {"speed": 1.0, "tpopen": 1.4 if targets == "multi" else 1.0}
    if targets == "multi":
        weights.update(opening_aoe=1.8, opening_aoe_total=1.0)
    weights.update(pbreak=1.0, mbreak=1.0, pbuff=1.0, mbuff=1.0)
    needs = set(tw.get("need") or ()) | set(tw.get("always") or ())
    hit_kind = (tw.get("hits") or {}).get("type")
    guard = bool(needs.intersection(GUARD) or hit_kind or tw.get("spread") or tw.get("tough_all"))
    weights.update(heal=1.7 if "heal" in needs else 0.65 if guard else 0.35,
                   shield=1.2 if guard else 0.35,
                   patkdown=1.5 if hit_kind == "phys" else 1.0 if guard else 0.4,
                   matkdown=1.5 if hit_kind == "magic" else 1.0 if guard else 0.4)
    weights.update(tw.get("tag_weights") or {})
    return {**tw, "side": side if side in SIDES else tw.get("side"), "tag_weights": weights}


def has_damage(u: Unit) -> bool:
    return (bool(abilities is not None and abilities.adaptive_damage(u))
            or max(ability_score(u, "d1"), ability_score(u, "d3")) >= 50
            or (u.kind in DAMAGE and any(not knows_ability(u, k) or ability_score(u, k) > 0 for k in ("d1", "d3"))))


def damage_sides(u: Unit, tweak: dict[str, Any] | None = None) -> tuple[str, ...]:
    return abilities.damage_sides(u, tweak) if abilities is not None else (u.atk,) if u.atk in SIDES else ()


def deals_aoe(u: Unit) -> bool:
    if knows_ability(u, "d3"):
        return (has_damage(u) and ability_score(u, "d3") > 0
                and (u.hit in ("aoe", "both") or ability_score(u, "opening_aoe") > 0))
    return u.kind in DAMAGE and u.hit in ("aoe", "both")


def matches_guide(u: Unit, want: frozenset) -> bool:
    for tag in want:
        metric = GUIDE_METRIC.get(tag, tag)
        if knows_ability(u, metric):
            if ability_score(u, metric) > 0:
                return True
        elif tag in u.tags or (u.effective and (tag != "dot" or not u.name)):
            return True
    return False


def guide_effect_limit(want: frozenset, count: int) -> int:
    return min(1, count) if want == {"dot"} else count


def guide_effect_count(team: Iterable[Unit], want: frozenset) -> int:
    units = distinct_units(team)
    if "dot" not in want:
        return sum(matches_guide(u, want) for u in units)
    other = want - {"dot"}
    if not other:
        return int(any(matches_guide(u, frozenset({"dot"})) for u in units))
    covered = [u for u in units if matches_guide(u, other)]
    extra_dot = any(u not in covered and matches_guide(u, frozenset({"dot"})) for u in units)
    return len(covered) + int(extra_dot)


def tank_score(u: Unit, hit_kind: str | None, tweak: dict[str, Any] | None = None) -> float:
    keys = tank_metrics(hit_kind)
    weights = (tweak or {}).get("tag_weights") or {}
    values = [ability_score(u, key) * weights.get(key, 1.0) for key in keys if knows_ability(u, key)]
    return sum(values) / len(values) if values else 0.0


def tank_metrics(hit_kind: str | None) -> tuple[str, ...]:
    if hit_kind in SIDES:
        return ("ptank" if hit_kind == "phys" else "mtank",)
    return ("ptank", "mtank")


def knows_tank(u: Unit, hit_kind: str | None) -> bool:
    return any(knows_ability(u, key) for key in tank_metrics(hit_kind))


def can_stand_in(u: Unit, hit_kind: str | None = None) -> bool:
    if u.pos is None:
        return False
    if knows_tank(u, hit_kind):
        return tank_score(u, hit_kind) >= 65.0
    return u.pos < STAND_IN_ROW and tough_vs(u, hit_kind) >= TOUGH_MIN


def selfharm_risk(u: Unit, team: Sequence[Unit], hit_kind: str | None, targets: str | None = None,
                  tweak: dict[str, Any] | None = None) -> float:
    """剩余自损风险，按耐打、有效输出和队友能给的保护折减。"""
    if "selfharm" not in u.tags:
        return 0.0
    survival = tank_score(u, hit_kind, tweak) / 100.0
    output = ability_score(u, "d3" if targets == "multi" else "d1") / 100.0
    heal = max((ability_score(v, "heal") / 100.0 for v in team if v is not u), default=0.0)
    recovery = ability_score(u, "selfheal") / 100.0 * ((tweak or {}).get("tag_weights") or {}).get("selfheal", 1.0)
    return max(0.0, 1.0 - 0.85 * survival - 0.3 * output - 0.45 * heal - 0.3 * recovery)


@dataclass
class TeamPlan:
    team: list[Unit]
    score: float
    profile: str
    side: str | None = None                             # 这一队是物理队（"phys"）还是法队（"magic"）；分不出来是 None
    concept: str = ""                                   # 队伍路线，写日志用（“暗属性·法队”“混合属性·物理队”）
    add: list[Unit] = field(default_factory=list)       # 要点上场的
    drop: list[Unit] = field(default_factory=list)      # 要点下场的
    why: str = ""


def team_side(team: Sequence[Unit], tweak: dict[str, Any] | None = None) -> str | None:
    """用实测输出识别主攻方向，仅用于说明和攻略校验。"""
    values = dict.fromkeys(SIDES, 0.0)
    preferred = (tweak or {}).get("side")
    for u in team:
        lanes = damage_sides(u, tweak)
        if len(lanes) == 1:
            values[lanes[0]] += max(ability_score(u, "d1"), ability_score(u, "d3"))
    if values["phys"] == values["magic"]:
        return preferred if preferred in SIDES and any(
            has_damage(u) and preferred in damage_sides(u, tweak) for u in team) else None
    return max(SIDES, key=values.get)


def side_bonus(team: Sequence[Unit], prefer: str | None, tweak: dict[str, Any] | None = None) -> float:
    """兼容试排调用，阵营条件由攻略及实际能力协同处理。"""
    return 0.0


def has_dup(team: Sequence[Unit]) -> bool:
    """完整角色名相同才是同一张卡，未识别的卡按各自的位置保留。"""
    names = [u.name for u in team if u.name]
    return len(set(names)) != len(names)


def distinct_units(units: Iterable[Unit]) -> list[Unit]:
    cards = {}
    for u in units:
        key = u.name or id(u)
        if key not in cards or (u.selected and not cards[key].selected):
            cards[key] = u
    return list(cards.values())


def crowd(team: Sequence[Unit], gap: float) -> int | None:
    """除了站最前面的那个人，还有几个人站在离她 gap 以内（敌人打“最前面的人和她周围”的技能会把她们一起带上）。
    有人的站位不知道就说不准，返回 None。"""
    if not team or gap <= 0 or any(u.pos is None for u in team):
        return None
    front = min(team, key=lambda z: z.pos)
    return sum(1 for u in team if u is not front and u.pos - front.pos < gap)


def roster_facts(units: Sequence[Unit], tweak: dict[str, Any] | None = None) -> dict[str, Any]:
    """名单里“做得到什么”（核对攻略要求时用：名单里根本没有那种人，就不算差）。一份名单算一次，排队时每一队都拿它对。"""
    units = distinct_units(units)
    want = frozenset((tweak or {}).get("want") or [])
    hit_kind = ((tweak or {}).get("hits") or {}).get("type")
    return {"tank": any(u.kind == "tank" for u in units),
            "sturdy": any(can_stand_in(u, hit_kind if u.abilities else None) for u in units),
            "hit_kind": hit_kind,
            "official_tank": bool((tweak or {}).get("official_tank")),
            "heal": any(can_heal(u) for u in units),
            "aoe": aoe_dealers(units),
            "side": {sd: sum(has_damage(u) and sd in damage_sides(u, tweak) for u in units) for sd in SIDES},
            "want": guide_effect_count(units, want) if want else 0,
            "placed": sum(1 for u in units if u.pos is not None)}


def weak_front(team: Sequence[Unit], units: Sequence[Unit] | dict[str, Any]) -> bool:
    """站位拉开的打法里，独自站最前面的那个人要撑到敌人放大招：名单里有坦克就该是坦克；没有坦克、但有够肉的前排 / 中排（能顶的人），就该是够肉的。
    返回 True = 这一队最前面的人不合这个要求（名单里明明有更合适的）。名单里既没有坦克也没有够肉的人、或者站位说不准，返回 False（没得挑）。
    units 可以是名单，也可以是 roster_facts 算好的那份。"""
    if not team or any(u.pos is None for u in team):
        return False
    facts = units if isinstance(units, dict) else roster_facts(units)
    front = min(team, key=lambda z: z.pos)
    if not facts.get("official_tank") and stand_in_tank(team, facts.get("hit_kind")) is not None:
        return False
    if facts["tank"]:
        return front.kind != "tank"
    if facts["sturdy"]:
        return (not can_stand_in(front, facts.get("hit_kind"))) if front.abilities else front.tough < TOUGH_MIN
    return False


def aoe_dealers(units: Iterable[Unit]) -> int:
    """名单里会打一群的输出（攻击 / 破防，打一群或者两样都行）有几个；每个版本分别计数。"""
    return len({u.name or id(u) for u in units if deals_aoe(u)})


PACK_FAR = 450                                         # 对策表写了 pack（站位要集中：熔岩龙）：比最前面的人靠后超过这么多的人，算“没挤在一起”。
                                                       # 熔岩龙的范围技能是“最前面的人和她周围 400”，按真机上幽灵领主量出来的余量再加 50；
                                                       # 真机记录：五个人都在 450 以内的三场都赢了，有两个人在 450 以外的那一场输了
SIDE_MIN = 2                                           # 对策表写了敌人吃哪边（side）：名单里那一边的输出至少有这么多个，才硬要求用那一边
WANT_HARD = 2                                          # 攻略点名的效果（持续伤害……）：硬要求最多带这么多个（再多的只是加分——同一种持续伤害不叠，工具分不出是哪一种）
GUIDE_GAP = 200.0                                      # 极难关按攻略来（tweak 里 strict）：和攻略点名的要求每差一个扣这么多——和“要带的坦克 / 奶”（NEED_GUARD）一个量级


def guide_gaps(team: Sequence[Unit], units: Sequence[Unit] | dict[str, Any], tweak: dict[str, Any] | None) -> list[tuple[str, int]]:
    """这一队和攻略对这个敌人点名的要求差在哪：[(差的是什么, 差几个)]，空的 = 都合。只数“名单里明明做得到”的——
    名单里根本没有那种人，不算差（units 可以是名单，也可以是 roster_facts 算好的那份）。
    2026-11-27 用户定的：极难关按攻略来；估算下来秒得掉（敌人放大招之前就打完）才不管机制。
    看这几样（对策表里写了才看）：
      spread 站位拉开（除了最前面那个人，范围里还站着几个）、独自站最前面的人是不是坦克 / 够肉的人；
      side 敌人吃哪边（名单里那一边凑得出输出才要求）；need_hit = aoe 会打一群的输出够不够数；
      want + effect 攻略点名的效果（持续伤害……）带了几个；always 第一次打就要带的坦克 / 奶；pack 站位集中。"""
    tw = tweak or {}
    out: list[tuple[str, int]] = []
    if not team:
        return out
    facts = units if isinstance(units, dict) else roster_facts(units, tw)
    front = min(team, key=lambda z: z.pos) if all(u.pos is not None for u in team) else None
    gap = float(tw.get("spread") or 0.0)
    if gap > 0:
        n = crowd(team, gap) or 0
        if n:
            out.append((f"站位没拉开：除了最前面的人，还有 {n} 个人站在离她 {gap:g} 以内", n))
        if weak_front(team, facts):
            out.append(("独自站最前面的人不是坦克" if facts["tank"] else "独自站最前面的人不够肉", 1))
    side = tw.get("side")
    if side in SIDES and facts["side"].get(side, 0) >= SIDE_MIN and team_side(team, tw) != side:
        out.append((f"攻略说这个敌人吃{SIDE_CN[side]}，这一队不是", 1))
    if tw.get("need_hit") == "aoe":
        short = min(AOE_WANT, facts["aoe"]) - aoe_dealers(team)
        if short > 0:
            out.append((f"会打一群的输出少 {short} 个", short))
    want = frozenset(tw.get("want") or [])
    eff = guide_effect_limit(want, min(WANT_HARD, int(tw.get("effect", 0) or 0)))
    if want and eff > 0 and gap <= 0:                # 要站位拉开的敌人：点名的效果带不带看站不站得开，不硬要求
        short = min(eff, facts["want"]) - guide_effect_count(team, want)
        if short > 0:
            out.append((f"攻略点名的效果（{'、'.join(TAG_CN.get(t, t) for t in sorted(want))}）少带 {short} 个", short))
    always = [r for r in (tw.get("always") or []) if r in GUARD]
    if ("tank" in always and gap <= 0 and (facts["tank"] or facts["sturdy"]) and front_guard(team, tw) is None):
        out.append(("没带站最前面的坦克", 1))
    if "heal" in always and facts["heal"] and not any(can_heal(u) for u in team):
        out.append(("没带有奶的人", 1))
    if tw.get("pack") and front is not None and facts["placed"] >= 5:
        far = sum(1 for u in team if u is not front and u.pos - front.pos > PACK_FAR)
        if far:
            out.append((f"站位不集中：有 {far} 个人比最前面的人靠后 {PACK_FAR} 以上（它的范围技能打不到她们，前面的人就要多挨）", far))
    return out


def tank_in_front(team: Sequence[Unit]) -> bool | None:
    """队里的坦克是不是站在最前面（站位数比其他人都小）。坦克不在最前面就挡不了刀，带了也没意义。
    队里没有坦克、或者坦克的站位不知道，返回 None（不判断）；和别人站位一样、分不出谁在前，算 False。"""
    tanks = [u.pos for u in team if u.kind == "tank" and u.pos is not None]
    if not tanks:
        return None
    front = min(tanks)
    return all(front < u.pos for u in team if u.kind != "tank" and u.pos is not None)


def stand_in_tank(team: Sequence[Unit], hit_kind: str | None = None) -> Unit | None:
    """找出确实站在最前、能扛伤害的非坦克。后面的坦克不影响判断。"""
    if not team or any(u.pos is None for u in team):
        return None
    front = min(team, key=lambda z: z.pos)             # 敌人先打离得最近的人：谁站位数最小谁挨打
    if front.kind == "tank" or sum(1 for u in team if u.pos == front.pos) > 1 or not can_stand_in(front, hit_kind):
        return None
    return front


def front_guard(team: Sequence[Unit], tweak: dict[str, Any] | None = None) -> Unit | None:
    """Return the uniquely exposed front guard, including durable non-tanks."""
    if not team or any(u.pos is None for u in team):
        return None
    front = min(team, key=lambda u: u.pos)
    if sum(u.pos == front.pos for u in team) != 1:
        return None
    hit_kind = ((tweak or {}).get("hits") or {}).get("type")
    if front.kind == "tank":
        return front
    if (tweak or {}).get("official_tank"):
        return None
    return stand_in_tank(team, hit_kind)


def team_protection(team, hit_kind):
    tags = ["heal", "shield"]
    tags.extend({"phys": ["patkdown"], "magic": ["matkdown"]}.get(hit_kind, []))
    return sum(max((ability_score(u, tag) for u in team), default=0) for tag in tags)


def missing_boss_healer(team, tweak):
    tw = tweak or {}
    return int(bool(tw.get("boss") and "heal" in (*(tw.get("need") or ()), *(tw.get("always") or ()))
                    and not any(can_heal(u) for u in team)))


def lineup_violations(team: Sequence[Unit], side: str | None, tweak: dict[str, Any] | None) -> tuple[int, int]:
    """指定阵营及前排保护的缺口。调用方可比较可用名单中最少的缺口。"""
    tw = tweak or {}
    needs = set(tw.get("need") or ()) | set(tw.get("always") or ())
    wrong_side = 0
    if side in SIDES:
        for u in team:
            if max(ability_score(u, "d1"), ability_score(u, "d3")) <= 0:
                continue
            lanes = damage_sides(u, tw)
            if not lanes or side in lanes:
                continue
            if (u.kind not in DAMAGE and abilities is not None
                    and abilities.has_support_beneficiaries(u, team, side, tw)):
                continue
            wrong_side += 1
    guard = front_guard(team, tw) if "tank" in needs else None
    front_gap = (2 if tw.get("failed_fronts") else 1) if "tank" in needs and guard is None else 0
    if guard and tw.get("failed_fronts"):
        hit = (tw.get("hits") or {}).get("type")
        toughness = tank_score(guard, hit)
        for previous in tw["failed_fronts"]:
            if guard.name != previous["name"] and toughness > previous["toughness"]:
                continue
            protection = previous.get("protection")
            if protection is None or team_protection(team, hit) < protection + 15:
                front_gap = 1
                break
    return wrong_side, front_gap


def _required_gaps(team: Sequence[Unit], tweak: dict[str, Any] | None) -> int:
    tw = tweak or {}
    needs = set(tw.get("need") or ()) | set(tw.get("always") or ())
    missing = sum(not any(u.kind == role for u in team) for role in needs - set(GUARD))
    if "heal" in needs:
        minimum = max(1, int(tw.get("heal_min") or tw.get("heals") or 1))
        missing += max(0, minimum - sum(can_heal(u) for u in team))
    facts = tw.get("_facts")
    if facts:
        missing += sum(n for _, n in guide_gaps(team, facts, tw))
    return missing


def _learned_slot_survival(team: Sequence[Unit], observations, hit_kind: str | None) -> float:
    if not observations or not team or any(unit.pos is None for unit in team):
        return 0.0
    formation = sorted(team, key=lambda unit: unit.pos)
    exposures = set()
    for observation in observations:
        position = observation["position"]
        rank = 1 if position == "front" else len(formation) if position == "back" else observation["rank"]
        if not 1 <= rank <= len(formation) or (position == "middle" and rank == len(formation)):
            continue
        typed = hit_kind if hit_kind in SIDES else observation.get("hit_type")
        exposures.add((rank, typed if typed in SIDES else None))
    survivals = []
    for rank, typed in sorted(exposures, key=lambda exposure: (exposure[0], exposure[1] or "")):
        exposed_pos = formation[rank - 1].pos
        # Equal database positions have no reliable ordering.
        tied = [tank_score(unit, typed) for unit in formation if unit.pos == exposed_pos]
        survivals.append(sum(tied) / len(tied))
    return 12.0 * sum(survivals) / (100.0 * len(survivals)) if survivals else 0.0


def team_score(team: Sequence[Unit], profile: str, weak: str | None = None, tweak: dict[str, Any] | None = None,
               side: str | None = None, targets: str | None = None, avoid: dict[str, float] | None = None) -> float:
    """按实测能力、攻略机制和已知战斗条件评分，缺失能力无基础分。"""
    tw = tweak or {}
    eff_max = int(tw.get("effect") or 0)
    want = frozenset(tw.get("want") or ())
    need = set(tw.get("need") or ()) | set(tw.get("always") or ())
    mech = bool(tw.get("mech"))
    heal_min = max(1, int(tw.get("heal_min") or tw.get("heals") or 1))
    hits = tw.get("hits") or {}
    hit_kind = hits.get("type")
    hard = profile != "fast"
    total = -26.0 * sum(u.unlisted and not has_abilities(u) for u in team)
    speed = tw.get("clear_speed")
    if speed and all(u.name for u in team):
        key = "|".join(("?" if u.unlisted else "") + u.name for u in sorted(team, key=lambda u: u.name))
        total += speed.get(key, 0.0)
    total += _learned_slot_survival(team, tw.get("learned_protection"), hit_kind)
    if eff_max > 0:
        effect_count = guide_effect_count(team, want)
        total += min(guide_effect_limit(want, eff_max), effect_count) * (MECH if mech else EFFECTIVE)
    healers = sum(1 for u in team if can_heal(u))
    front = min(team, key=lambda z: z.pos) if team and all(u.pos is not None for u in team) else None      # 站最前面的人（有人站位不知道就不看）
    front_matters = hard or "tank" in need or (tweak or {}).get("spread") or hits
    if front_matters and front is not None:
        total += 20.0 * tank_score(front, hit_kind, tweak) / 100.0
        n_hit = int(hits.get("n") or 0)
        if n_hit > 1:
            total += 5.0 * sum(tank_score(u, hit_kind) / 100.0
                               for u in sorted(team, key=lambda z: z.pos)[1:n_hit])
    if any("selfharm" in u.tags for u in team):
        exposed_count = max(1, int(hits.get("n") or 1))
        rows = sorted(team, key=lambda z: z.pos) if front is not None else []
        cutoff = rows[min(exposed_count, len(rows)) - 1].pos if rows else None
        for u in team:
            exposure = (1.0 if front is not None and u.pos == front.pos else
                        0.6 if cutoff is not None and u.pos <= cutoff else
                        0.4 if (tweak or {}).get("tough_all") else 0.12)
            risk_tweak = tweak if front_matters and u is front else None
            total -= (40.0 if front_matters else 18.0) * exposure * selfharm_risk(u, team, hit_kind, targets, risk_tweak)
    if (tweak or {}).get("tough_all"):
        total += TOUGH_ALL * sum(tank_score(u, hit_kind) / 100.0 for u in team)
    if (tweak or {}).get("heal_back") and front is not None and len(team) >= 4:
        back = sorted(team, key=lambda z: z.pos)[-2:]
        total += sum((HEAL_BACK if any(u is b for b in back) else -HEAL_BACK) for u in team if can_heal(u))
    facts = (tweak or {}).get("_facts")
    if (tweak or {}).get("strict") and facts:        # 极难关按攻略来：和攻略点名的要求每差一个都重扣（名单里做不到的不算）
        total -= GUIDE_GAP * sum(n for _, n in guide_gaps(team, facts, tweak))
    else:                                            # 不是极难关（首领战 / 普通战）：只留“站位拉开”这一条软的；范围输出的个数不硬凑（首领战照 11-19 那一套）
        gap = float((tweak or {}).get("spread") or 0.0)
        if gap > 0:                                  # 站位拉开：最前面只留一个人，其余的人都要比她靠后 gap 以上
            total -= SPREAD_NEAR * (crowd(team, gap) or 0)
    if (tweak or {}).get("pack") and front is not None:
        total -= PACK_STEP * sum(max(0.0, u.pos - front.pos - PACK_FREE) for u in team if u is not front) / 100.0
    for role in need:
        if role == "heal":
            ok = healers >= heal_min
        elif role == "tank":
            guard = front_guard(team, tweak)
            ok = guard is not None
        else:
            ok = any(u.kind == role for u in team)
        if ok:
            total += NEED_GUARD if role in GUARD else NEED
            if (role == "tank" and guard.kind != "tank" and not tw.get("failed_fronts")
                    and 0 < float(tw.get("front_lost") or 0.0) >= tank_score(guard, hit_kind)):
                total -= STAND_IN_FAILED
    if any(has_abilities(u) for u in team):
        context = ability_tweak(tweak, side, targets)
        total += ABILITY_POINTS * (ability_value(team, targets, context)
                                   + _weakness_value(team, weak, targets, context))
    return total


def _shortlist(units: Sequence[Unit], weak: str | None, cap: int = 30, must_tags: frozenset = frozenset(), small: int = 20,
               need: Sequence[str] = (), targets: str | None = None, tweak: dict[str, Any] | None = None,
               companions: Sequence[Unit] = ()) -> list[Unit]:
    """以能力分缩小枚举范围，并为攻略所需能力和实际协同保留候选。"""
    if len(units) <= small:
        return list(units)
    tw = tweak or {}
    tw = ability_tweak(tw, tw.get("side"), targets)
    damage = "d3" if targets == "multi" else "d1"
    dealers = sorted((u for u in units if ability_score(u, damage) > 0),
                     key=lambda u: (-ability_score(u, damage), u.order))
    side = tw.get("side")
    channels = (side,) if side in SIDES else SIDES
    partners = distinct_units([*companions, *(u for lane in channels
                                              for u in [d for d in dealers if lane in damage_sides(d, tw)][:2])])
    base = ability_value(partners, targets, tw)
    partner_ids = {id(u) for u in partners}

    def marginal(u):
        if id(u) in partner_ids:
            return base - ability_value([p for p in partners if p is not u], targets, tw)
        return ability_value([*partners, u], targets, tw) - base

    values = {id(u): ABILITY_POINTS * (marginal(u) + _weakness_value((u,), weak, targets, tw)) for u in units}

    def rank(u):
        penalty = 26.0 if u.unlisted and not has_abilities(u) else 0.0
        return (penalty - values[id(u)], u.unlisted, u.order)

    ranked = sorted(units, key=rank)
    keep: dict[int, Unit] = {}

    def add(candidates):
        for u in candidates:
            if len(keep) == cap:
                break
            keep.setdefault(id(u), u)

    if must_tags:
        add([u for u in ranked if matches_guide(u, must_tags)][:5])
    if "tank" in need:
        hit = (tw.get("hits") or {}).get("type")
        guards = [u for u in ranked if u.pos is not None and
                  (u.kind == "tank" or (not tw.get("official_tank") and can_stand_in(u, hit)))]
        add(sorted(guards, key=lambda u: (-tank_score(u, hit, tw), u.pos, rank(u)))[:3])
        add(sorted(guards, key=lambda u: (u.pos, rank(u)))[:2])
    if "heal" in need:
        add(sorted((u for u in ranked if can_heal(u)), key=lambda u: (-ability_score(u, "heal"), rank(u)))[:3])
    if tw.get("need_hit") == "aoe":
        add([u for u in ranked if deals_aoe(u)][:AOE_WANT])
    side = tw.get("side")
    if side in SIDES:
        compatible = [u for u in ranked if not has_damage(u) or not damage_sides(u, tw) or side in damage_sides(u, tw)]
        add(compatible[:5])
    add(ranked[:cap // 2])
    for tag, weight in (tw.get("tag_weights") or {}).items():
        if weight > 0:
            providers = [u for u in ranked if ability_score(u, tag) > 0]
            add(sorted(providers, key=lambda u: (-ability_score(u, tag), rank(u)))[:1])
    add(ranked)
    return sorted(keep.values(), key=lambda u: u.order)


def first_try(tweak: dict[str, Any] | None) -> dict[str, Any] | None:
    """第一次打用的对策：把“要带坦克 / 治疗”去掉（2026-11-18 用户定的：所有的关第一次都先不上坦克治疗，没打过再换）。
    别的要求（破防多带、要持续伤害、物理队还是法队……）照旧。"""
    if not tweak:
        return tweak
    always = [r for r in (tweak.get("always") or []) if r in GUARD]      # 这个敌人第一次打就要带的（用户点名的，比如厄勒克特拉夫人带坦克）
    tw = dict(tweak)
    tw["need"] = [r for r in (tweak.get("need") or []) if r not in GUARD] + always
    return tw


FRONT_REST = 0.6        # 第一个人倒下时，其他人平均还剩这么多血以上：算“从前面一个个倒”（要坦克）；不到：算“全队一起崩”（要治疗）
BACK_FULL = 0.9         # 第二个人倒下时，还没轮到站最前面的那些人平均血量不到这么多：后排也一直在掉血，是全队一起掉的（要治疗）
LOSS_CN = {"protection": "有人倒下，存活者中未看到输出", "front": "从最前面开始一个个倒的", "collapse": "全队血量一起崩的", "wiped": "队伍倒了（没看清是怎么倒的）", "timeout": "时间到了、人还活着"}


def loss_cause(samples: Sequence[tuple[float, Sequence[float]]], final: Sequence[float] | None = None) -> str | None:
    """这一场是怎么输的（2026-11-18 用户定的分法）。samples = 战斗中隔一会儿读一次的血量 [(第几秒, [最前面的人, …, 最后面的人])]，
    每个数 0～1；final = 失败页面上的血量（首领战才有）。返回：
      "timeout"   时间到了还有人活着——伤害不够，不是扛不住
      "front"     从最前面开始一个个倒：第一个人倒下的时候，后面的人血还多——要坦克顶在前面
      "collapse"  全队血量一起崩：第一个人倒下的时候，其他人的血也没剩多少（或者几个人几乎同时倒）——要治疗
      "wiped"     倒光了，但战斗中的血量没读到，分不出是哪一种
      None        什么都看不出来"""
    last = list(final) if final else (list(samples[-1][1]) if samples else [])
    if final is None and not samples:
        return None
    alive = sum(1 for v in last if v > 0.02)
    if alive and (final is None or alive * 2 >= len(last)):
        return "timeout"
    # 失败页面上还有人活着，但倒了一大半（2026-11-19 冰霜魔狼：前三个人 12 秒内倒光，剩两个辅助满血站到时间到）：
    # 那不是伤害不够，是前面的人没顶住——接着看战斗中是怎么倒的
    rows = [(t, list(hp)) for t, hp in samples if hp]
    start = next((i for i, (_t, hp) in enumerate(rows) if all(v >= 0.5 for v in hp)), None)      # 从“大家都还好好的”那一下开始看（开场血条还没亮起来的不算）
    rows = rows[start:] if start is not None else []

    def gone(i: int) -> list[int]:                      # 这一下谁倒了：下一下还是空的才算（免得把特效挡住血条的那一下当成倒了）
        return [k for k, v in enumerate(rows[i][1]) if v <= 0.02 and (i + 1 >= len(rows) or rows[i + 1][1][k] <= 0.02)]

    first = next((i for i in range(1, len(rows)) if gone(i)), None)
    if first is None or len(rows) < 3:
        return "timeout" if alive else "wiped"         # 战斗中没读清：页面上有人活着就还按时间到算
    hp = rows[first][1]
    before = rows[first - 1][1]
    dead = gone(first)
    rest = [max(v, b) for i, (v, b) in enumerate(zip(hp, before)) if i not in dead]      # 取倒下前后两次里高的那次：免得把特效挡住的那一下当成掉血
    if not rest:
        return "collapse"                               # 同一下全倒了
    mean = sum(rest) / len(rest)
    if len(dead) >= 3 or mean < FRONT_REST:
        return "collapse"
    # 第二个人倒下的时候再看一眼：还没轮到站最前面的那些人如果也掉了不少血，说明伤害是全队一起吃的（中毒、全体攻击），
    # 只是前排先撑不住——这种要的是奶，不是坦克（2026-11-19 真机上的毒液沙罗曼蛇就是这样：前排 5 秒倒，后排没挨过正面的打也一直在掉）
    gone_all = set(dead)
    second = next((i for i in range(first + 1, len(rows)) if set(gone(i)) - gone_all), None)
    if second is not None:
        down = gone_all | set(gone(second))
        alive = [k for k in range(len(rows[second][1])) if k not in down]
        back = alive[1:]                               # 活着的人里最前面那个接下来要挨打，不算；看他后面的
        if back:
            prev = rows[second - 1][1]
            if sum(max(rows[second][1][k], prev[k]) for k in back) / len(back) < BACK_FULL:
                return "collapse"
    if 0 in dead:
        return "front"
    return "wiped"


def plan_retry(kind: str, tries: Sequence[dict[str, Any]], tweak: dict[str, Any] | None) -> tuple[str, dict[str, Any], dict[str, float], str]:
    """这一场接下来这一次怎么编队。tries = 这一场前面每次是怎么输的 [{"how": loss_cause 的结果, "team": [名字…], "front_tough": 那一次顶在最前面的替身坦克有多肉（没有就不写）}]（第一次打是空的）。
    返回（打法, 这一次用的对策, 兼容用空字典, 一句说明）。规矩：
    - 第一次全输出，只带对策表里写了 always 的保命职能；
    - 一个个倒 → 加坦克（名单里没有坦克时是“够肉的前排顶在最前面”；已经有人顶了还是从前面倒 → 有更肉的就换更肉的，见 front_tough）；一起崩 → 加治疗；倒了但分不出 → 先加攻略点名的（need 里的），再坦克、再治疗；带了还是那样倒 → 再加另一种，都带了就换最稳的打法；
    - 时间到了 → 不加保命的，按能力标签试另一套阵容；
    - 加过的保命职能不再拿掉。"""
    tw = dict(tweak or {})
    order = [p for p in (tw.get("profiles") or []) if p in PROFILES] or ATTEMPTS.get(kind, ATTEMPTS["extreme"])
    named = [r for r in (tw.get("need") or []) if r in GUARD]
    guards = [r for r in (tw.get("always") or []) if r in GUARD]
    sturdy = False
    notes: list[str] = []
    for t in tries:
        how = t.get("how")
        if how == "timeout":
            notes.append("上一次时间到了没打完：试另一套阵容")
            continue
        if how == "collapse" and tw.get("retry_group_heal"):
            tw["heal_min"] = 2
            if "heal" not in guards:
                guards.append("heal")
            notes.append("上次全队血量一起崩：优先补第二个回复来源")
            continue
        want = "tank" if how == "front" else "heal" if how == "collapse" else next((r for r in named + ["tank", "heal"] if r not in guards), None)
        if how == "front" and isinstance(t.get("front_tough"), (int, float)):      # 那一次是肉的前排在顶、没顶住：记下她有多肉
            tw["front_lost"] = max(float(tw.get("front_lost") or 0.0), float(t["front_tough"]))
            if kind == "boss" and t.get("front"):
                tw.setdefault("failed_fronts", []).append({"name": t["front"], "toughness": t["front_tough"],
                                                         "protection": t.get("protection")})
            if not any("没顶住" in x for x in notes):
                notes.append("名单里没有坦克，上一次顶在最前面的人没顶住：有更肉的就换更肉的来顶（没有就还是她）")
        had = set(t.get("had") or [])                   # 输的那一队本来就带着哪种保命的人（walk 记的）
        if want and want not in guards and want in had:
            # 那一队其实已经有这种人了（比如队里本来就有个会回血的强化）还是这样倒：只写“要带”排出来还是原来那队——奶带两个，另一种保命位一起加
            guards.append(want)
            other = next((r for r in GUARD if r not in guards), None)
            if other:
                guards.append(other)
            if "heal" in guards:
                tw["heal_min"] = 2
                tw["heals"] = max(2, int(tw.get("heals", 1) or 1))
            notes.append(f"上一次是{LOSS_CN.get(how, '打输了')}，那一队已经带着{'坦克' if want == 'tank' else '有奶的人'}还是这样："
                         + ("奶带两个" if "heal" in guards else "") + (f"，再加{'坦克' if other == 'tank' else '治疗'}" if other else ""))
        elif want and want not in guards:
            guards.append(want)
            notes.append(f"上一次是{LOSS_CN.get(how, '打输了')}：加{'坦克' if want == 'tank' else '治疗'}")
        else:
            other = next((r for r in GUARD if r not in guards), None)
            if other:
                guards.append(other)
                notes.append(f"上一次是{LOSS_CN.get(how, '打输了')}，已经带了还是这样：再加{'坦克' if other == 'tank' else '治疗'}")
            else:
                sturdy = True
                notes.append("坦克和治疗都带了还是倒：换最稳的打法")
    tw["need"] = [r for r in (tw.get("need") or []) if r not in GUARD] + guards
    profile = ("sturdy" if "sturdy" in PROFILES else order[-1]) if sturdy else order[0]
    return profile, tw, {}, "；".join(notes)


CONCEPT_CAP = 16                                       # 队伍枚举的候选上限
ATTR_CN_S = {"fire": "火", "water": "水", "wind": "风", "light": "光", "dark": "暗"}


def concept_name(team: Sequence[Unit], side: str | None) -> str:
    """队伍路线的叫法：输出里最多的那个属性在队里有 3 个人以上就叫“X 属性”，不然叫“混合属性”；后面跟 物理队 / 法队。"""
    dmg = [u.attr for u in team if u.kind in DAMAGE and u.attr]
    top = max(sorted(set(dmg)), key=dmg.count) if dmg else None
    n = sum(1 for u in team if u.attr == top) if top else 0
    return (f"{ATTR_CN_S[top]}属性" if top and n >= 3 else "混合属性") + (f"·{SIDE_CN[side]}" if side in SIDES else "")


def choose_team(units: Sequence[Unit], kind: str = "normal", weak: str | None = None, attempt: int = 0,
                must: Iterable[Unit] = (), size: int = 5, tweak: dict[str, Any] | None = None, side: str | None = None,
                targets: str | None = None, profile: str | None = None, avoid: dict[str, float] | None = None,
                *, exclude_teams: Iterable[frozenset[str]] = ()) -> TeamPlan:
    """以同一套标签评分挑选队伍，攻略和首领阵营作为可行性约束。"""
    if profile not in PROFILES:
        order = ATTEMPTS.get(kind, ATTEMPTS["extreme"])
        custom = [p for p in ((tweak or {}).get("profiles") or []) if p in PROFILES]
        if custom:
            order = custom
        profile = order[min(attempt, len(order) - 1)]
        if attempt == 0:                             # 第一次打：不管对策表和游戏怎么说，先不上坦克治疗（写了 always 的除外）
            tweak = first_try(tweak)
    must = distinct_units(must)
    units = distinct_units(units)
    excluded = set(exclude_teams)
    if kind == "boss":
        tweak = {**(tweak or {}), "boss": True}
    if tweak and (tweak.get("strict") or tweak.get("mech") or tweak.get("need_hit")) and "_facts" not in tweak:
        tweak = {**tweak, "_facts": roster_facts(units, tweak)}
    if kind == "normal" and profile == "fast":
        targets = "multi"
    if kind == "normal":
        tweak = {**(tweak or {}), "road_opening": True}
    if targets is not None:
        tweak = {**(tweak or {}), "targets": targets}
    locked = {u.name for u in must if u.name}
    rest = [u for u in units if u not in must and u.name not in locked]
    n0 = max(0, min(size, len(rest) + len(must)) - len(must))
    want_tags = frozenset((tweak or {}).get("want") or ())
    context = ability_tweak(tweak, side, targets)
    needs = set(context.get("need") or ()) | set(context.get("always") or ())
    if context.get("spread"):
        needs.add("tank")
    pool = _shortlist(rest, weak, cap=max(CONCEPT_CAP, n0), must_tags=want_tags, small=CONCEPT_CAP,
                      need=needs, targets=targets, tweak=context, companions=must)
    best = None
    for n in range(n0, -1, -1):
        for combo in combinations(pool, n):
            cand = must + list(combo)
            if has_dup(cand) or (excluded and all(u.name for u in cand)
                                 and frozenset(u.name for u in cand) in excluded):
                continue
            wrong_side, front_gap = lineup_violations(cand, side, tweak)
            score = team_score(cand, profile, weak, tweak, side, targets, avoid)
            priority = (-missing_boss_healer(cand, tweak), -wrong_side, -front_gap, -_required_gaps(cand, tweak), score, -sum(u.unlisted for u in cand))
            if best is None or priority > best[0]:
                best = (priority, cand, score)
        if best is not None:
            break
    team = best[1] if best else must
    team.sort(key=lambda z: z.order)
    plan = TeamPlan(team, best[2] if best else 0.0, profile, side if side in SIDES else team_side(team, tweak))
    plan.concept = concept_name(team, plan.side)
    plan.add = [u for u in team if not u.selected]
    plan.drop = [u for u in units if u.selected and not any(u is t for t in team)]
    return plan


def plan_of(units: Sequence[Unit], team: Sequence[Unit], profile: str, weak: str | None = None, tweak: dict[str, Any] | None = None,
            targets: str | None = None) -> TeamPlan:
    """就带这几个人（战斗估算挑出来的）：做成和 choose_team 一样的编队计划（要点谁上场、谁下场）。"""
    team = sorted(team, key=lambda z: z.order)
    plan = TeamPlan(list(team), team_score(team, profile if profile in PROFILES else "burst", weak, tweak, None, targets), profile, team_side(team, tweak))
    plan.concept = concept_name(team, plan.side)
    plan.add = [u for u in team if not u.selected]
    plan.drop = [u for u in units if u.selected and not any(u is t for t in team)]
    return plan


def choose_new_team(units: Sequence[Unit], kind: str = "normal", weak: str | None = None, attempt: int = 0,
                    lost: Sequence[Iterable[str]] = (), **kw: Any) -> tuple[TeamPlan, bool]:
    """有同样满足阵营和保护条件的足员替代队时，避开已输过的阵容。"""
    plan = choose_team(units, kind, weak, attempt, **kw)
    seen = {frozenset(x) for x in lost if x}
    names = frozenset(u.name for u in plan.team if u.name)
    if names not in seen or len(names) != len(plan.team):
        return plan, False
    retry = {**kw, "exclude_teams": set(kw.get("exclude_teams") or ()) | seen}
    again = choose_team(units, kind, weak, attempt, **retry)
    if len(again.team) < len(plan.team):
        return plan, False
    tweak = kw.get("tweak")
    if attempt == 0 and kw.get("profile") not in PROFILES:
        tweak = first_try(tweak)
    if kind == "boss":
        tweak = {**(tweak or {}), "boss": True, "targets": kw.get("targets")}
    if tweak and (tweak.get("strict") or tweak.get("mech") or tweak.get("need_hit")) and "_facts" not in tweak:
        tweak = {**tweak, "_facts": roster_facts(units, tweak)}
    previous = lineup_violations(plan.team, kw.get("side"), tweak)
    current = lineup_violations(again.team, kw.get("side"), tweak)
    if (any(new > old for new, old in zip(current, previous))
            or missing_boss_healer(again.team, tweak) > missing_boss_healer(plan.team, tweak)
            or _required_gaps(again.team, tweak) > _required_gaps(plan.team, tweak)):
        return plan, False
    return again, True


def roster_side(units: Iterable[Unit]) -> str | None:
    """招募时往哪边凑：先把输出位多的那边凑到 SIDE_FULL 个，够了转去凑另一边，两边都够了就不挑（返回 None）。"""
    n = {sd: 0 for sd in SIDES}
    for u in units:
        lanes = damage_sides(u) if has_damage(u) else ()
        if lanes:
            n[min(lanes, key=n.get)] += 1
    main = max(SIDES, key=lambda sd: n[sd])
    other = SIDES[1 - SIDES.index(main)]
    if n[main] == n[other]:
        return None
    if n[main] < SIDE_FULL:
        return main
    return other if n[other] < SIDE_FULL else None


def roster_counts(units: Iterable[Unit]) -> dict[str, int]:
    out: dict[str, int] = {}
    for u in units:
        if u.kind:
            out[u.kind] = out.get(u.kind, 0) + 1
    return out


def choose_recruit(cands: Sequence[tuple[str | None, str | None]], have: dict[str, int],
                   attr_order: Sequence[str] = MARK_ORDER, tags: Sequence[frozenset] | None = None,
                   atks: Sequence[str | None] | None = None, side: str | None = None,
                   powers: Sequence[float] | None = None, wants: dict[str, Any] | None = None,
                   heals: Sequence[float] | None = None, unlisted: Sequence[bool] | None = None,
                   eligible: Sequence[int] | None = None, *, names: Sequence[str | None] | None = None,
                   aids: Sequence[str | None] | None = None,
                   roster: Sequence[Unit] = (), targets: str | None = None,
                   tweak: dict[str, Any] | None = None,
                   abilities: Sequence[dict[str, float | None] | None] | None = None) -> tuple[int, str]:
    """按能力增益挑奖励，在候选资格内优先补首领攻略缺口。"""
    tags = list(tags) if tags is not None else [frozenset()] * len(cands)
    atks = list(atks) if atks is not None else [None] * len(cands)
    powers = list(powers) if powers is not None else [1] * len(cands)
    need_roles = [r for r in ((wants or {}).get("roles") or []) if have.get(r, 0) == 0]
    need_tags = set((wants or {}).get("tags") or [])
    heals = list(heals) if heals is not None else [0.0] * len(cands)
    offers = [
        Unit(i, role, attr, name=names[i] if names is not None else None, atk=atks[i], tags=tags[i],
             aid=aids[i] if aids is not None else None,
             power=powers[i], heal=heals[i], unlisted=bool(unlisted and unlisted[i]),
             abilities=abilities[i] if abilities is not None else None)
        for i, (role, attr) in enumerate(cands)
    ]
    roster = distinct_units(roster)
    need_tags.difference_update(tag for tag in tuple(need_tags)
                                if any(matches_guide(u, frozenset({tag})) for u in roster))
    targets = targets or (tweak or {}).get("targets") or "multi"
    context = ability_tweak(tweak, side, targets)
    base = ability_value(roster, targets, context)

    def for_boss(i: int) -> bool:
        offer = offers[i]
        return (offer.kind in need_roles if offer.kind != "heal" else False) or (
            "heal" in need_roles and can_heal(offer)) or (
            bool(need_tags) and matches_guide(offer, frozenset(need_tags)))

    def rank(i: int) -> tuple:
        offer = offers[i]
        gain = ability_value([*roster, offer], targets, context) - base
        penalty = 26.0 if offer.unlisted and not has_abilities(offer) else 0.0
        return (not for_boss(i), penalty - ABILITY_POINTS * gain, offer.unlisted, i)

    best = min(range(len(cands)) if eligible is None else eligible, key=rank)
    return best, "补首领攻略缺口" if for_boss(best) else "按能力标签和持有状态选人"


def choose_start(cands: Sequence[tuple[str | None, str | None]], n: int = 3, attr_order: Sequence[str] = MARK_ORDER,
                 names: Sequence[str | None] | None = None, tags: Sequence[frozenset] | None = None,
                 atks: Sequence[str | None] | None = None, bases: Sequence[str | None] | None = None,
                 funcs: Sequence[str | None] | None = None, aids: Sequence[str | None] | None = None,
                 powers: Sequence[float] | None = None, *, unlisted: Sequence[bool] | None = None,
                 positions: Sequence[int | None] | None = None,
                 abilities: Sequence[dict[str, float | None] | None] | None = None,
                 boss_guide: dict | None = None, extreme_guide: dict | None = None,
                 boss_guides: Sequence[dict] = (), road_learned: bool = False) -> list[int]:
    """选择兼顾清场、极难和首领的开局组合。"""
    def opt(lst: Sequence | None, i: int, default: Any = None) -> Any:
        return lst[i] if lst is not None and i < len(lst) and lst[i] is not None else default

    units = [Unit(i, cands[i][0], cands[i][1], order=i, name=opt(names, i), tags=opt(tags, i, frozenset()),
                  atk=opt(atks, i), base=opt(bases, i), func=opt(funcs, i), aid=opt(aids, i), power=float(opt(powers, i, 1)),
                  pos=opt(positions, i), unlisted=bool(opt(unlisted, i, False)),
                  abilities=opt(abilities, i)) for i in range(len(cands))]
    units = distinct_units(units)
    if not units or n <= 0:
        return []
    groups = list(combinations(units, min(len(units), n)))
    long_units = {}
    if road_learned:
        from .abilities import AccountRewardProfile
        long_units = {u.key: replace(u, abilities=None) for u in units
                      if not isinstance(u.abilities, AccountRewardProfile)}
    totals = [0.0] * len(groups)
    guides = list(boss_guides) or [boss_guide or {}]
    for weight, profile, guide, target in (
            (.40, "fast", {"road_opening": True}, "multi"),
            (.30, "burst", extreme_guide or {}, "multi"),
            *((.30 / len(guides), "burst", {**g, "boss": True}, "single") for g in guides)):
        target = guide.get("targets") or target
        guide = {**guide, "targets": target}
        if guide.get("strict"):
            guide["_facts"] = roster_facts(units, guide)
        scores = []
        for group in groups:
            members = [long_units.get(u.key, u) for u in group] if long_units and profile != "fast" else group
            scores.append(team_score(members, profile, tweak=guide, side=guide.get("side"), targets=target))
        best = max(scores)
        for i, score in enumerate(scores):
            totals[i] += weight * (score - best) / max(1, abs(best))
    index = max(range(len(groups)), key=lambda i: (totals[i], -sum(u.unlisted for u in groups[i])))
    return sorted(u.key for u in groups[index])


def choose_mark(attrs: Sequence[str | None], order: Sequence[str] = MARK_ORDER,
                values: dict[str, dict[str, float]] | None = None) -> tuple[int, str]:
    """按剩余候选的平均能力选属性，同分按印记顺序。"""
    rank = lambda i: (order.index(attrs[i]) if attrs[i] in order else 9, i)       # noqa: E731
    if values and any(a in values for a in attrs):
        best = max(range(len(attrs)), key=lambda i: ((values.get(attrs[i] or "") or {}).get("value", -1.0), [-x for x in rank(i)]))
        say = "；".join(f"{ATTR_CN_S[a]} {values[a]['value']:.2f}（名单内 {values[a]['left']} 人，名单外 {values[a]['unlisted']} 人按借用面板）"
                       for a in attrs if a in values)
        return best, "按账号里各属性的角色算：" + say
    best = min(range(len(attrs)), key=rank)
    if attrs[best] is None:
        return 0, "属性没认出来，选最左边"
    return best, "属性优先顺序 " + " > ".join(order)


def choose_relic(options: Sequence[tuple[str | None, int]], levels: dict[str, int] | None = None,
                 weights: dict | None = None) -> tuple[int, str]:
    """迷宫遗物三选一。options = [(系列, 星数), …]；levels = 各系列现在几级（自己记的）。

    先看系列：有削弱拿削弱，没有削弱有加速拿加速（SERIES_FIRST，用户 2026-11-19 定的）；同一个系列有几个时拿星多的。
    都没有时：一颗星让系列升 1 级，所以星多的升得快；正好能跨过 4 / 9 / 15 级的加分；系列之间 强化 ≥ 暴击 > 守备。
    """
    levels = levels or {}
    w = dict(SERIES_WEIGHT)
    w.update(weights or {})

    def value(i: int) -> float:
        ser, stars = options[i]
        stars = max(1, stars)
        v = w.get(ser, w[None]) * stars
        cur = levels.get(ser, 0) if ser else 0
        if ser:
            v += sum(b for step, b in STEP_BONUS.items() if cur < step <= cur + stars)
        return v - 0.001 * i

    first = next((f for f in SERIES_FIRST if any(ser == f for ser, _ in options)), None)
    pool = [i for i in range(len(options)) if options[i][0] == first] if first else list(range(len(options)))
    best = max(pool, key=lambda i: (max(1, options[i][1]), value(i)) if first else (value(i),))
    ser, stars = options[best]
    if ser is None:
        return best, "系列没认出来，按星数选"
    cur = levels.get(ser, 0)
    crossed = [step for step in SERIES_STEPS if cur < step <= cur + max(1, stars)]
    lead = (f"{SERIES_CN_S[ser]}系列优先（" + ("最厉害" if ser == SERIES_FIRST[0] else "没有削弱时选它") + "）；") if first else ""
    return best, lead + f"这个系列现在 {cur} 级，拿了升 {max(1, stars)} 级" + (f"，正好到 {crossed[-1]} 级" if crossed else "")


# ---- 商店：买什么 ----
# 难度 5 的最终分数里，多 1 个迷宫遗物 +400、多 1 名角色 +200（score.py）；遗物几星分数都一样。所以按“每 1 分花多少金币”从便宜到贵买：
#   ★1 遗物 1,350 ÷ 400 = 3.4    随机印记（多 1 名角色）900 ÷ 200 = 4.5    ★2 遗物 2,100 ÷ 400 = 5.25
#   ★3 遗物 2,850 ÷ 400 = 7.1    ★4 遗物 7,499 ÷ 400 = 18.7（2026-11-18 真机上区域 4 那家商店卖的）
# 价格是从画面上读的。有的公会商店打折（咲恋救济院：★1 遗物 1,170、随机印记 780、★2 遗物 1,820，都是平常的 13/15）：
# 打折是所有东西一起便宜，哪件更划算并没有变，所以**买不买按平常的价来判断**（先算出这家店打了几折，见 shop_discount），
# 要留的钱按折后的价算。2026-11-25 以前是直接拿折后的价去比下面这几条按平常价定的线，结果在救济院：★2 遗物掉进“划算”线里被当便宜货买，
# “更新以后至少留 900 买一个印记”这些数也没跟着变。
SHOP_POINTS = {"relic": 400, "random": 200}
SHOP_SET_STEP_POINTS = 50       # 遗物选择的 STEP_BONUS 每单位折成的商店等效分
SHOP_BASE = {("relic", 1): 1350, ("relic", 2): 2100, ("relic", 3): 2850, ("relic", 4): 7499, ("random", None): 900, ("choose", None): 2100}   # 平常的价
SHOP_MAX_RATE = 5.0             # 平时只买每 1 分不超过这么多金币的（★1 遗物、随机印记）：金币是有限的，留给后面的商店买同样划算的
SHOP_LAST_RATE = 8.0            # 钱富余时也肯买的价（★2、★3 遗物）
SHOP_REFRESH_COSTS = (300, 600)  # 一家商店能更新两次，第一次 300、第二次 600（录制里两家商店都是；实际花多少以「更新确认」上读到的为准）
SHOP_SET_COST = 4300            # 更新出来的一批里，划算的那几件（★1 遗物、随机印记）大约一共要这么多：录制和真机见过的 8 批平均 1.5 个 ★1、2.5 个随机印记
SHOP_RELIC_SET = 2000           # 其中 ★1 遗物大约要这么多（1.5 个）
SHOP_BEST_RATE = 3.5            # 每 1 分不超过这么多金币的是“最划算的”（★1 遗物），见到就买
SHOP_KEEP = 900                 # 更新以后至少还买得起一件最便宜的（随机印记）才更新
SHOP_CARRY = 12000              # 不是最后一个区域时，手里留着这么多（最后一家店的便宜货大约吃得下这么多）以外的钱才买贵一点的（★2、★3）；
                                # 台服高分打法里区域 4 那家店“金币 ≥ 15,000 才买元素宝珠（★3，2,850）”，和这个数正好对上
SHOP_TRAP = 4000                # 遗物卖到这个价以上的是区域 4 那种卖 ★4 遗物的店（7,499 一个）：只买它最下面一排的印记，不更新
SHOP_ROLE_ORDER = ["attack", "break", "support", "buff", "debuff", "jam", "heal", "tank"]     # 价钱一样时先买哪种职能的印记


def shop_rate(kind: str | None, price: int | None) -> float | None:
    """这件商品每 1 分要花多少金币；不算分的（选择印记、不认识的）返回 None。"""
    pts = SHOP_POINTS.get(kind or "")
    return price / pts if pts and price else None


def shop_discount(items: Sequence[Sequence]) -> float:
    """这家商店的价是平常的几成（不打折 = 1.0）。看货架上认得出来的每一件：读到的价 ÷ 平常的价，取大多数商品都对得上的那个数。

    卖掉的、钱不够的也算（价照样读得出）；星数没认出来的遗物、不认识的东西不算。个别商品星数认错了会算出一个离谱的比例——
    所以不取平均，取“最多商品一致”的那个比例；一样多时取更接近不打折的。认不出就当不打折。"""
    ratios = []
    for kind, stars, _series, _role, price, _state in items:
        base = SHOP_BASE.get((kind, stars if kind == "relic" else None))
        if base and price and 0.6 <= price / base <= 1.02:
            ratios.append(price / base)
    if not ratios:
        return 1.0
    best = max(ratios, key=lambda r: (sum(1 for x in ratios if abs(x - r) <= 0.015), r))
    return 1.0 if best >= 0.985 else best


def choose_shop(items: Sequence[Sequence], coins: int | None, can_refresh: bool, refreshes_done: int = 0, last: bool = False,
                skip: Sequence[tuple] = (), max_rate: float = SHOP_MAX_RATE, discount: float | None = None, *,
                series_points: dict[str, int] | None = None, refresh_max: int = SHOP_REFRESH_COSTS[-1],
                refresh_cost: int | None = None) -> tuple[str, int | None, str]:
    """商店里下一步做什么。items = [(种类, 星数, 系列, 职能, 价格, 状态), …]（vision.shop.Item.as_list()）。

    items 可以只是现在看得见的那几件（列表要拖着看）：流程里看得见的没有要买的就往下拖，拖到底了才照这里说的更新 / 离开。
    返回（"buy" / "refresh" / "leave", 买第几件, 说明）。规则：
    1. 先买划算的（每 1 分不超过 max_rate）。提供 series_points 时，已识别系列的遗物按 4 / 9 / 15 档进度加等效分。
       随机印记通常要留钱给更新后的 ★1 遗物；五区或更新后买不起同价遗物时，更新前先买货架上买得起的遗物。
    2. 更新费用已知时用 refresh_cost，否则按已更新次数估算。费用在 refresh_max 内，且更新后还买得起东西才考虑更新。
    3. 最后一个区域（last）：金币带不走，不能再更新时买得起的从划算到不划算都买；
       前四区有余钱时可以买贵一点的（买完还剩 SHOP_CARRY 以上）；
       卖 ★4 遗物的那种店（看得见 SHOP_TRAP 以上的遗物）：印记照买，钱富余再买 ★3 的宝珠，不更新；
    4. 「选择印记」不买（买了要进一个没见过的选人页面）；认不出、价格读不出、skip 里的（上次核对金额没对上）也不买。
    5. 商店打折（discount = 价是平常的几成；不给就从 items 里算）：划不划算按平常的价比（折后的价 ÷ discount），要留的钱按折后的算；
       更新的花费不打折，照实算。
    """
    f = float(discount) if discount else shop_discount(items)
    f = f if 0.5 <= f <= 1.0 else 1.0
    cands = []
    for i, it in enumerate(items):
        kind, stars, series, role, price, state = it
        rate = shop_rate(kind, price)
        if state != "buy" or rate is None or (kind, stars, series, role, price) in skip:
            continue
        if coins is not None and price > coins:
            continue
        if kind == "relic" and series_points is not None and series in SERIES_CN_S and stars:
            before = series_points.get(series, 0)
            after = before + stars
            points = SHOP_POINTS["relic"]
            for step, bonus in STEP_BONUS.items():
                if before < step <= after:
                    points += SHOP_SET_STEP_POINTS * bonus
                elif 1 <= step - after <= 2:
                    points += SHOP_SET_STEP_POINTS * bonus / (step - after + 1)
            rate = price / points
        pref = -SERIES_WEIGHT.get(series, SERIES_WEIGHT[None]) if kind == "relic" else \
            (SHOP_ROLE_ORDER.index(role) if role in SHOP_ROLE_ORDER else len(SHOP_ROLE_ORDER))
        cands.append((rate, 0 if kind == "relic" else 1, pref, i))
    cands.sort()
    good = [c for c in cands if c[0] / f <= max_rate]
    trap = any(it[0] == "relic" and it[4] and it[4] / f >= SHOP_TRAP for it in items)
    left = []
    if can_refresh and (last or not trap):
        for i, fee in enumerate(SHOP_REFRESH_COSTS[max(0, refreshes_done):]):
            cost = refresh_cost if i == 0 and refresh_cost is not None else fee
            if not 0 < cost <= refresh_max:
                break
            left.append(cost)
    if left and coins is not None and coins - left[0] < SHOP_KEEP * f:
        left.clear()
    if good:
        rate, _, _, i = good[0]
        kind, _, _, _, price, _ = items[i]
        need = sum(left) + SHOP_RELIC_SET * f * len(left)                # 后面每更新一次，留够买那一批 ★1 遗物的钱
        if kind == "relic" or rate / f <= SHOP_BEST_RATE or coins is None or not left or coins - price >= need:
            return "buy", i, f"每 1 分 {rate:.1f} 金币"
        # 钱不够两头都顾：更新是为了等 ★1 遗物——更新完得买得起一个才值得更新（2026-11-25 以前只要求“买得起一个印记”：
        # 真机上 1,730 金币花 600 更新，剩 1,130，★1 遗物 1,170 差 40 买不起，白花了更新的钱，还把货架上现成的印记换没了）
        if coins - left[0] < SHOP_BASE[("relic", 1)] * f:
            return "buy", i, f"每 1 分 {rate:.1f} 金币（更新完也买不起 ★1 遗物，不更新了）"
        refresh_why = f"钱不多，印记先不买，花 {left[0]} 更新一批看有没有 ★1 遗物"
    else:
        if cands:
            rate, _, _, i = cands[0]
            price = items[i][4]
            reserve = sum(left) + SHOP_SET_COST * f * len(left)
            room = coins is not None and rate / f <= SHOP_LAST_RATE and coins - price >= reserve
            if last and (not left or room):
                return "buy", i, f"最后一个区域，金币带不走（每 1 分 {rate:.1f} 金币）"
            if not last and room and coins - price >= reserve + SHOP_CARRY * f:
                return "buy", i, f"钱富余，买完还剩 {coins - price:,}（每 1 分 {rate:.1f} 金币）"
        if not left:
            return "leave", None, "剩下的不划算（留着金币去后面的商店买便宜的）" if cands else "没有要买的了"
        refresh_why = f"划算的买完了，花 {left[0]} 更新一批"

    for rate, _, _, i in cands:
        kind, _, _, _, price, _ = items[i]
        if kind != "relic":
            continue
        if last or rate / f <= max_rate or (coins is not None and coins - left[0] < price):
            return "buy", i, f"先买现货遗物（每 1 分 {rate:.1f} 金币）"
    return "refresh", None, refresh_why
