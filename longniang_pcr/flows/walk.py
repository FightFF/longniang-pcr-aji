"""出发 → 走几格 → 撤退（阶段 2 第一步）。

和阶段 1 的演练一样从迷宫首页出发、最后「撤退（无报酬）」，所以通行证照样原样退回；
不同的是中间真的往前走：选开局三人、点格子、打战斗（AUTO）、选角色 / 遗物、过事件、路过商店。
走满指定的格数就撤退。这一步的目的是把“打通一局”要用到的每个页面都实打实走一遍。

首领（2026-11-17 加的），由 boss 参数决定打到哪：
- "stop"：见到首领就撤退。
- "mid"：打区域 3 的首领——打完还能照样撤退退通行证；走到最终首领跟前撤退。
- "all"：最终首领也打。打完游戏自动结算（RESULT → 宝箱开封结果 → 获得道具 → 迷宫首页），这一局就结束了，
  通行证不会退回。2026-11-17 你定的：「打通一局」也在最终首领前撤退、不花通行证，所以现在没有哪个入口会用 "all"；
  这段代码留着，等阶段 3 做“分数够了才领奖”时再接上。
首领战的队伍先用最省事的编法：按名单顺序每队 5 个。区域 3 的首领只编队伍 1（你那局录制里就是一队打掉的，
而且用的队伍越少金币越多）；最终首领三队都编上，求稳。怎么按属性和有效效果编队留给阶段 3。

选路（2026-11-16 按你的要求改）：
- 每进一个区域，先拖动地图把整层看完（格子、每格是什么、格子之间的连线），再排这一层的路线：
  有极难的列，每一列的极难都要走到；极难数一样的路线里挑“路上的格子加起来最值分”的（2026-11-17，阶段 3），再一样才取靠上的。
- 有哪一列的极难走不到 → 撤退（无报酬），由外面决定要不要重开。
- 每走一格都按“现在真正发光的格子”重新排一次后面的路，和看全图时的判断不一致会记下来。

其余还没有策略（那是阶段 3）：
- 三选一（角色、遗物）：选最左边；
- 事件：按 data/events.json 里的默认选法；没见过的事件交给你；
- 商店：扫全每批货架，按期望分数选择购买、更新或离店；金币读不出时用原有购买规则。
  点「确认」之前核对「购买确认」上的金额；设置里 walk.shop.buy 关掉就直接关闭。
"""
from __future__ import annotations

import json
import re
import unicodedata
import sqlite3
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from copy import copy, deepcopy
from dataclasses import replace
from enum import Enum, auto
from inspect import signature
from itertools import combinations, islice, permutations
from math import comb
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

import cv2
import numpy as np

from ..plan import KIND_NAMES, AreaMap, Plan, locate, make_plan, pick_visible_tile, row_name, shop_value, tile_value
from .. import advisor as AD
from .. import chars as CH
from .. import damage as DM
from .. import ocr, ui_goal
from ..ui_goal import GoalKind, TaskGoal
from .. import recruit as RC
from .. import relics as RL
from .. import recruit_account
from .. import recruit_horizon
from .. import relic_combat
from .. import shopplan
from ..economy import last_shop_history, road_income, shop_forecast, victory_gold
from .. import journey_combined, journey_inputs, journey_policy, relic_shadow
from .. import strategy as ST
from .. import joint_boss
from .. import abilities as AB
from ..tag_learning import Scope, TagLearning
from ..runner import Halt, NBox, PageStall, Runner, Seen, refund_layout
from ..mzq_inputs import MZQInputError, player_observations_missing
from ..score import TARGET, score_if_cleared
from ..vision import cards as CD
from ..vision import enemy as EN
from ..vision import battle as VB
from ..vision import boss_status
from ..vision import hud as HUD
from ..vision import report as RP
from ..vision import routes as RT
from ..vision import shop as SH
from ..vision import team as TM
from ..vision import tiles as TL
from ..vision.pages import to_norm
from .survey import Survey
from .. import guilds as GD
from .. import alpha, knight, openings, paths
from .. import accessories as AC
from .. import loot as LT
from .. import tiers as TR
from .. import wins as WN
from ..vision import loot as VL
from .retreat_drill import BOX as DRILL_BOX
from .retreat_drill import guild_button

BOX: dict[str, NBox] = dict(DRILL_BOX)
BOX.update({
    "pick3.invite": (990, 612, 200, 40),          # 角色选择的「去邀请」
    "splash.any": (1120, 84, 110, 44),            # 角色登场画面：点右上角空白处翻过去
    "dialog.outside": (1070, 300, 80, 140),       # 获得道具 / 角色加入：点对话框右边的空白处关掉（录制里你也是这么点的）
    "move.ok": (680, 478, 210, 36),               # 移动目标确认的「确认」
    "move.cancel": (392, 478, 200, 36),           # 移动目标确认的「取消」
    "ready.fight": (990, 588, 200, 38),           # 战斗准备的「挑战」
    "team.equip": (800, 588, 36, 34),             # 队伍编组的「特别装备」
    "team.cancel": (880, 581, 137, 45),           # 队伍编组的「取消」
    "team.start": (1060, 586, 150, 40),           # 队伍编组的「战斗开始」
    "equip.auto": (690, 618, 200, 40),            # 特别装备设定的「自动装备」
    "equip.ok": (985, 618, 200, 40),              # 特别装备设定的「装备确定」
    "equip.cancel": (95, 620, 200, 36),           # 特别装备设定的「取消」
    "autoequip.ok": (690, 618, 190, 40),          # 自动特别装备设定的「确认」
    "map.boss1": (657, 30, 32, 30), "map.boss2": (811, 30, 32, 30), "map.characters": (38, 637, 34, 32),
    "map.back": (28, 30, 28, 22),  # 左上角蓝色箭头。右下角的“返回”会结算。
    "monster.close": (586, 624, 100, 30), "end3.retreat": (585, 480, 110, 32),
    "defeat.retry": (960, 636, 230, 40), "defeat.end": (655, 636, 230, 40), "ready.map": (690, 588, 210, 38),
    "win.next": (1010, 636, 200, 38),             # WIN! 的「下一步」
    "scene.skip": (1140, 36, 60, 36),             # 演出画面右上角的跳过
    "shop.close": (985, 616, 180, 38),            # 商店的「关闭」
    "shop.refresh": (375, 636, 150, 26),          # 商店的「用×××更新」
    "buy.ok": (700, 562, 180, 34),                # 购买确认的「确认」
    "buy.cancel": (405, 562, 180, 34),            # 购买确认的「取消」
    "bought.ok": (550, 478, 180, 34),             # 购买完毕的「确认」
    "refresh.ok": (700, 478, 180, 34),            # 更新确认的「确认」
    "refresh.cancel": (405, 478, 180, 34),        # 更新确认的「取消」
    "shop_exit.ok": (680, 478, 210, 38),          # 商店确认的「确认」
    "result.btn": (540, 646, 200, 34),            # RESULT 页下面的「下一步」/「关闭」
    "chest.ok": (540, 622, 200, 34),              # 宝箱开封结果的「确认」
    "chest.open": (560, 470, 260, 60),            # 宝箱开封结果：宝箱还没翻开时，点对话框下半截的空白处翻开
    "daychange.ok": (540, 474, 200, 40),          # 日期变更的「确认」（2026-11-24 真机截图上量的：按钮 503～775 × 463～527）
    "sort.lv": (92, 293, 22, 20),                 # 「分类」里“显示顺序”的第一个选项「等级」前面那个圆点
    "sort.ok": (700, 624, 170, 32),               # 「分类」的「确认」（用户截图上按钮 650～922 × 610～668）
    "sort.cancel": (410, 624, 170, 32),           # 「分类」的「取消」（357～630 × 610～668）
    "notice.ok": (550, 478, 180, 34),             # 只有一个「确认」的提示框（“无法获得报酬。”）：按钮和购买完毕的「确认」在同一个位置
})
OUTSIDE = ("lab_home", "home", "adventure", "guild_select", "dlg_guild_confirm", "dlg_daychange")     # 还没进到一局里面的页面


def read_passes(img: np.ndarray) -> int | None:
    """迷宫首页「持有通行证 75/99」里的 75。没有读字的组件、或者没读出来返回 None。"""
    if not ocr.available():
        return None
    try:
        for _how, text in ocr.label_reads(to_norm(img), (836, 430, 90, 38), ink=None):
            m = re.search(r"(\d{1,3})/(\d{2,3})", text.replace(" ", "").replace("／", "/"))
            if m and int(m.group(1)) <= int(m.group(2)):
                return int(m.group(1))
    except Exception:  # noqa: BLE001
        pass
    return None


AFK_BLIND = ("这台电脑上读字的组件没装好，我看不出标题画面、公告上写的是什么（有没有密码、验证码、支付这些字），"
             "所以不自己走回迷宫，停在这里。在界面上点一次「准备运行环境」再试")


class Hold(Exception):
    """停在最终首领跟前，保留本局交给用户。"""


class Relap(Exception):
    """换日 / 掉线以后走回迷宫，发现原来那一局已经不在了：外面从头再开一局（游戏这时停在公会选择页）。"""


class LineupBlocked(Halt):
    """已用尽本场编队恢复机会。只有多局模式可转为退票补打。"""

    def __init__(self, reason, page):
        super().__init__(reason)
        self.page = page


class NoMZQWin(Exception):
    """本场可比试打均已完成，且全部战败。"""


class RelayStatus(Enum):
    INACTIVE = auto()
    INPUTS = auto()
    PENDING = auto()
    READY = auto()
    RECOVERING = auto()


MOVE_KEYS = ["move_normal", "move_extreme", "move_mark", "move_relic", "move_event", "move_shop", "move_boss"]
MOVE_NAMES = {"normal": "战斗格子（普通）", "extreme": "战斗格子（极难）", "mark": "连结印记格子", "relic": "迷宫遗物格子",
              "event": "事件格子", "shop": "商店格子", "boss": "首领战格子"}
PICK_KEYS = ["pick_0", "pick_1", "pick_2", "pick_3"]
EVENT_KEYS = ["ev_arena", "ev_lost", "ev_box", "ev_tablet", "ev_guild_office", "ev_venue", "ev_picnic", "ev_picnic2", "ev_slot2", "ev_janken", "ev_slot"]
EVENT_NAMES = {"arena": "斗技场", "lost": "迷路", "box": "箱子", "tablet": "石板", "guild_office": "公会管理协会",
               "venue": "活动会场出现了魔物（纯）",       # 2026-11-19 真机上第一次见：右边是“纯成为伙伴 + 全体随机印记 ×2～4”，用户定的选纯
               "picnic": "郊游做料理",                    # 2026-11-24 真机上第一次见：只有一个选项（50% 概率进入下一个事件）
               "picnic2": "郊游做料理（做好了）",          # 做成了：左边收手拿“随机职能的印记 ×2”，右边接着做（50% 概率再进下一个事件）。事件表里定的：收手
               # 2026-11-26 用户发来截图：标题「再较量一次！」，左边“挑战结束”，右边“50% 概率获得阿尔法金币 ×4000 并进入下一个事件”（消耗 2000）。
               # 对照事件表应该是老虎机赢了第一把以后的第二步（它的第一步国服长什么样还没见过）。
               # 18:38 用户说保持选左边；19:28 改成押；21:30 看了金币是怎么进出的以后定下来：不押（见 _slot_pick；押的那套留在 walk.slot_bet 后面）。
               # 选了左边会弹一个「确认」框“无法获得报酬。”——见主循环里的 dlg_no_reward；押完以后出什么还没见过
               "slot2": "再较量一次（押金币）",
               # 老虎机的第一步「是老虎机！要挑战吗？」：只有一个选项（50% 概率获得阿尔法金币 ×2000 并进入下一个事件），不花钱。
               # 2026-11-26 玩家排查包里见到两次：赢了那次金币 4,950 → 6,950（当场进口袋），接着就是「再较量一次！」；输了那次 +500（保底）
               "slot": "老虎机（要挑战吗）",
               "janken": "石头剪刀布"}                    # 2026-11-26 玩家排查包里第一次见：三项一样（赢了 3000 金币、输了 1000），选哪个都行
EVENT_OPTIONS = {"arena": 2, "lost": 2, "box": 2, "tablet": 3, "guild_office": 2, "venue": 2, "picnic": 1, "picnic2": 2, "slot2": 2, "janken": 3, "slot": 1}
# 公会管理协会：给出一组两种职能，二选一。计划里定的选法（每组里选哪个）：
#   坦克 / 治疗 → 治疗（队里只有 1 名坦克时选坦克——这条要能读出队伍职能才做得了，留到阶段 3）
#   攻击 / 破坏 → 破坏；辅助 / 增益 → 增益；减益 / 干扰 → 减益
ROLE_KEYS = {"tank": "role_tank", "heal": "role_heal", "debuff": "role_debuff", "jam": "role_jam",
             "support": "role_support", "buff": "role_buff",
             "attack": "role_attack", "break": "role_break"}   # 攻击 / 破防这一组：2026-11-24 真机上第一次遇到，照那张截图补的
ROLE_NAMES = {"tank": "坦克", "heal": "治疗", "attack": "攻击", "break": "破坏", "support": "强化", "buff": "增益",
              "debuff": "减益", "jam": "干扰"}
ROLE_RULE = [({"tank", "heal"}, "heal"), ({"attack", "break"}, "break"), ({"support", "buff"}, "buff"), ({"debuff", "jam"}, "debuff")]
LABEL_NAMES = {"normal": "普通", "extreme": "极难", "boss": "首领", None: "非战斗格"}
KIND_CN = {"normal": "普通战", "extreme": "极难", "boss": "首领战"}
# 「更多选项」里绕商店那个勾在日志里的叫法（界面上的全名见 tools/gui.py 的 shop2）。2026-11-28 用户定的：必须绕过商店且经过极难才不重开
SHOP_OPT = "区域 2 绕店走极难"
PROFILE_CN = {"fast": "打法：快攻", "steady": "打法：稳（带坦克和治疗）", "sturdy": "打法：加厚", "burst": "打法：全输出"}
TEAM_SOURCE_CN = {"l1l2": "L1/L2", "replacement": "规则补试单队",
                  "reserve": "保护阵容补试",
                  "offline": "离线模型", "rules": "规则配队"}
RELAY_COUNT_CN = {2: "两队", 3: "三队"}
HIT_CN = {"aoe": "打一群", "single": "打单体", "both": "单体和一群都行"}
# 队伍编组的名单一屏放不下时往下翻：每次拖多远（1280×720 坐标）。首领战一屏只有一行（行距 147），普通战两行；
# 都少拖十几个像素，新露出来的那一行就不会被名单上沿切掉“等级”两个字
# 名单怎么翻（2026-11-19 真机上出过事以后重写的）：
#   名单在最上面时再往下拉，会拉出一条「用角色名搜索」的输入框，按到它会弹出输入法——那一趟就是从 y=190 起手拖，正好按在上面。
#   所以：起手和落手都在 LIST_DRAG 这条竖线上（第 4、5 列卡片中间的缝），而且最高不超过 y=232（输入框露出来时在 160～203）；
#   往上翻之前先看“这个页签的第一张卡是不是已经看得见”，看得见就不再往上拉；每次只翻需要的那几行，不多拉。
LIST_STEP = {True: 135.0, False: 236.0}  # 看名单时一次往下翻多少：首领战一屏只有一行，翻一行；平时一屏两行多，翻一行半（不会漏行）
ROW_STEP = {True: 135.0, False: 147.0}   # 找某一张卡时，差一行就拖这么多
LIST_DRAG = (640.0, 470.0)               # 从这里往上拖（两列卡片中间的缝里，不会按到卡片上）
# 拖名单时手指最高到哪（1280×720 的 y）。平时 232：再往上是「用角色名搜索」的输入框可能露出来的地方。
# 首领战的页面顶上多一条“对首领的有效效果”，名单整个低一截（从 y≈240 才开始），232 落在名单上沿外面、页签那一行底下——从那里起手游戏不认这次拖动。
# 2026-11-27 一位玩家的截图：最终首领、暗属性页签 4 行、看完名单停在最底下，要上的人在第 1 行，“往上翻 2 行”连拖 14 次名单一动不动，那张卡就没上场
# （另外两个排查包里也各有 3 次 team_card_lost，全是暗属性——暗是最后看的页签）。首领战一次只拖一行：335～470 之间，和看名单时用的是同一段，真机上一直是好的。
LIST_TOP = {True: 335.0, False: 232.0}
MAX_LIST_SCROLL = 10                     # 一个页签最多往下翻几次（一行 8 张，翻 10 次能看 100 多张）
MAX_TEAM_SCROLLS = 80
IME_ROI = (100, 655, 1000, 60)           # 弹出输入法时，画面最下面这一条是白的（右边有「确定」）
IME_OK = (1205.0, 664.0, 54.0, 34.0)     # 那条白栏右边的「确定」
TAB_CN = {"all": "全部", "fire": "火", "water": "水", "wind": "风", "light": "光", "dark": "暗", "effect": "有效效果"}
# 同一个页面连续出现多少次还没过去就停（有些页面本来就要点好几下）
SAME_LIMIT = {"dlg_team": 90, "dlg_pick3": 10, "map": 12, "win": 8, "win_next": 5, "defeat_next": 8, "join_splash": 8, "event": 6,
              "relic_pick": 10, "recruit_pick": 10, "result": 12, "dlg_chest_result": 8,
              "dlg_shop": 20, "dlg_buy": 8, "dlg_refresh": 8,
              "guild_select": 40}      # 公会选择页要左右拖着找公会：它自己数着拖了几次、到头没有（_on_guild_select），不靠这里的 3 次
GUILD_ONE_WAY = 10                 # 公会选择页上一个方向最多拖这么多次（十个公会、一屏三个，五六次就到头了；到头会自己掉头）
SHOP_DRAG = ((434.0, 520.0), (434.0, 330.0))     # 把商品列表往上拖一截（190 像素；普通商店一共只能拖 70，一下就到底）：从两列商品中间的缝里拖
SHOP_MAX_BUYS = 24                               # 一家商店最多买这么多件（6 件一批、最多 3 批是 18 件；再多说明哪里不对）
SHOP_MAX_SWIPES = 24
SHOP_MAX_HUNT = 6
SAME_DEFAULT = 3            # 其他页面：点了 3 次还在原地就停（多半是按钮是灰的，或者点的位置不对）
MZQ_DECISION_TIMEOUT = 60.0
SINGLE_RESCUE_REQUIRED_LOSSES = 6
MZQ_RELAY_DECISION_TIMEOUT = 120.0
REWARD_DECISION_TIMEOUT = journey_combined.journey_mark.REWARD_TIMEOUT


def auto_equip_disabled(img: np.ndarray) -> bool:
    """全员借用时白底「自动装备」变灰。用同排「取消」排除整页变暗的过渡帧。"""
    norm = to_norm(img)

    def background(key: str) -> float:
        x, y, w, h = BOX[key]
        inner = norm[y + 6:y + h - 6, x + 15:x + w - 15]
        return float(np.percentile(cv2.cvtColor(inner, cv2.COLOR_BGR2GRAY), 75))

    cancel = background("equip.cancel")
    return cancel >= 210 and cancel - background("equip.auto") >= 50


def button_lit(img: np.ndarray, box: NBox) -> bool:
    """蓝色按钮现在能不能点。能点时是亮蓝底白字（这一块平均亮度 150 左右），灰掉时是暗蓝底暗字（95 左右）。"""
    x, y, w, h = (int(v) for v in box)
    gray = cv2.cvtColor(to_norm(img)[y + 6:y + h - 6, x + 15:x + w - 15], cv2.COLOR_BGR2GRAY)
    return float(gray.mean()) >= 125.0


SLOT_DIGIT_COLS = (46, 59)      # “消耗2000”那一块（标记 slot_cost2000）里，第一个数字占的那几列
SLOT_BET_COST = 2000            # 「再较量一次！」只押这一步（押 2000 赌 4000）；按钮上不是这个数就不押
PAID_LABEL_Y = 566              # 「选择」两个字的位置：不花金币的按钮在 y≈576；要花金币的按钮下面多一行“消耗 N”，字往上挪到 y≈556


def _orange(bgr: np.ndarray) -> np.ndarray:
    """按钮上那行橙色字（“消耗2000”）的字芯，0/1。"""
    b, g, r = (bgr[..., i].astype(np.int16) for i in range(3))
    return ((r > 200) & (g > 120) & (b < 140)).astype(np.uint8)


def slot_cost_is_2000(book: Any, img: np.ndarray) -> tuple[bool, float, float]:
    """「再较量一次！」右边按钮上写的是不是“消耗2000”。返回（是不是, 整块的相似度, 第一个数字的字形重合度）。

    整块比灰度的话“消耗4000”“消耗8000”也有 0.97（六个字里只差一个），分不开；所以整块对上以后，再单独比第一个数字的橙色字芯：
    同一个“2”重合度是 1.0，换成别的数字只有 0.4 左右。两样都够才算——认错了就是白白多押一次金币，所以宁可不认。"""
    if "slot_cost2000" not in book.marks or "slot_digit2" not in book.tmpl:
        return False, 0.0, 0.0
    whole, (x, y, w, h) = book.find_mark(img, "slot_cost2000")
    if whole < float(book.marks["slot_cost2000"].get("thr", 0.9)):
        return False, float(whole), 0.0
    c0, c1 = SLOT_DIGIT_COLS
    got = _orange(to_norm(img)[y:y + h, x + c0:x + c1])
    ref = (book.tmpl["slot_digit2"] > 0).astype(np.uint8)
    if got.shape != ref.shape:
        return False, float(whole), 0.0
    union = int((got | ref).sum())
    digit = int((got & ref).sum()) / union if union else 0.0
    return digit >= 0.8, float(whole), digit


def choose_button(label_box: tuple[int, int, int, int]) -> NBox:
    """「选择」两个字的位置 → 按钮里可以点的范围。"""
    x, y, w, h = label_box
    return (x - 30.0, y - 6.0, w + 60.0, h + 12.0)


def load_event_defaults(folder: Path) -> dict[str, int]:
    out: dict[str, int] = {}
    try:
        data = json.loads((folder / "events.json").read_text(encoding="utf-8"))
        for e in data.get("events", []):
            pick = (e.get("default") or {}).get("pick")
            if isinstance(pick, int):
                out[e["id"]] = pick
    except Exception:  # noqa: BLE001
        pass
    return out


def shops_summary(shops: list[dict[str, Any]], coins: int | None = None) -> str:
    """这一趟逛过的商店合起来的小结（给最后的结果用）。shops 是 Walk.result["shops"]。"""
    if not shops:
        return "这一趟没有路过商店。"
    n_relic = sum(1 for sh in shops for b in sh["bought"] if b[0] == "relic")
    n_char = sum(len(sh["bought"]) for sh in shops) - n_relic
    spent = sum(int(sh["spent"]) for sh in shops)
    gained = 400 * n_relic + 200 * n_char
    return (f"商店：逛了 {len(shops)} 家，买了遗物 {n_relic} 个、随机印记 {n_char} 个（多 {n_char} 名角色），"
            f"一共花了 {spent:,} 金币、换来 {gained:,} 分" + (f"；最后还剩 {coins:,} 金币" if coins is not None else "") + "。")


class Walk:
    name = "走几格再撤退"

    def __init__(self, runner: Runner, guild_mark: str = "guild_cile", guild_name: str = "慈乐之音",
                 steps: int = 3, pick: tuple[int, ...] = (0, 7, 11), event_defaults: dict[str, int] | None = None,
                 battle_timeout: float = 300.0, survey: bool = True, edge_thr: float = RT.EDGE_THR,
                 unknown_event: str = "ask", boss: str = "stop", teams_mid: int = 1, teams_final: int = 3, slot_bet: bool = False,
                 route_values: dict | None = None, team_mode: str = "order", defeat_retries: int = 2,
                 counters: dict | None = None, chars: "CH.CharBook | None" = None,
                 shop_buy: bool = True, shop_rate: float = ST.SHOP_MAX_RATE, shop_refresh_max: int = 600,
                 scout: bool = True, boss_avoid: tuple[str, ...] | list[str] = (), advisor: "AD.Advisor | None" = None,
                 damage: "DM.DamageBook | None" = None, damage_report: bool = True, adopt: bool = False,
                 tier: "TR.Tier | int | None" = None, reroll: dict | None = None, loot: "LT.LootBook | None" = None,
                 wins: "WN.WinBook | None" = None, keep_passes: int = 0,
                 auto_equip: bool = True, settle_score: int = 0, settle_spend: bool = False, final_stop: bool = False,
                 resume: bool = False, tag_learning: TagLearning | None = None,
                 combined_policy: journey_combined.CombinedPolicy | None = None, estimate: bool = True,
                 combined_rewards_required: bool = False, capture_battle_hud: bool = False,
                 can_restart: Callable[[], bool] | None = None, batch_restart: bool = False):
        self.r = runner
        self.capture_battle_hud = capture_battle_hud
        if getattr(runner, "book", None) is not None:
            runner.book.opening_preview = False
            runner.book.opening_dialog_expected = False
        self.relics = RL.Observer(getattr(runner, "log", None))
        # 2026-11-24 晚用户要的三个开关：
        self.auto_equip = bool(auto_equip)           # 队伍换过人以后点「特别装备」→「自动装备」。关了就不碰装备（你自己配好的不会被换掉）
        self.settle_score = max(0, int(settle_score or 0))     # 走到最终首领跟前时估分达到这个数才算合格；0 = 不凹分数（照旧到了就撤退）
        self.settle_spend = bool(settle_spend)       # 合格以后由工具打最终首领并结算（用 1 张通行证）。不给 = 合格了停在最终首领跟前等你
        self.settled = ""                            # 这一趟在最终首领跟前定的是什么：fight / hold / redo
        # V1.0（2026-11-25 用户定的）：走到最终首领跟前不再自动撤退——没勾「使用门票」就停在那里、任务结束；勾了才打它、结算。
        # final_stop = 这一趟按这个规矩来（界面上的「开始」）；不给就是老样子（到了就撤退，自测和连续刷里别的用法）
        self.final_stop = bool(final_stop) or self.settle_score > 0 or self.settle_spend
        self.passes: int | None = None               # 迷宫首页上读到的通行证张数（读不出来是 None）
        self.keep_passes = max(0, int(keep_passes))  # 会用通行证的那种跑法（打最终首领）：通行证不多于这个数就不出发
        # 真机胜队可作为编队候选；只输没赢过的队不进估算搜索。
        self.wins = wins
        self.shop_free_path: list[tuple[int, int]] = []     # 第一档：上一次说过的“绕开商店的路”（同一条路不重复说）
        self.fights: list[dict[str, Any]] = []       # 这一趟每一场战斗：区域、类型、敌人、输赢、游戏里几秒
        # 按饰品连续刷时才读取结算奖励，用账本判断饰品目标是否刷够。
        self.loot = loot
        self.loot_done = False
        self.loot_items: dict[str, int] = {}
        self.loot_info: dict[str, Any] | None = None
        self.guild_swipes = 0                        # 公会选择页上没看到要选的公会：朝现在这个方向拖了几次
        self.guild_nudges = 0                        # 看到名字但卡片只露出半张：朝那边拖了几次
        self.guild_dir = -1                          # 现在朝哪边拖：-1 = 手指往左（看右边的公会），+1 = 手指往右（看左边的公会）
        self.guild_turns = 0                         # 拖到头掉过几次头（两头都到过还没有 = 找遍了）
        self.guild_view: dict[str, float] | None = None      # 上一次拖之前这一屏读到的公会名字和位置（拖完一样 = 到头了）；None = 上一步不是拖
        self.guild_blank = 0                         # 连着几次一个公会的名字都没读出来
        self.effect_said = 0.0                       # 上一次记「迷宫遗物效果」是什么时候（同一个对话框不重复记）
        self.hands_seen = 0                          # 已经知道的“你动过模拟器、我让过手”的次数（多了就把记着的进度清掉，见 _sync_hands）
        self.team_empty = 0                          # 连着几次“队伍里没人、名单里也挑不出人”
        # 凹度档位（方案 2026-11-19 定，2026-11-24 做）：没给 = 第二档，就是以前一直用的打法。见 tiers.py
        self.tier: TR.Tier = tier if isinstance(tier, TR.Tier) else TR.get(tier)
        self.reroll = TR.reroll_of(reroll)           # 第一档凹什么：想要 / 不要的首领、事件至少给多少分
        self.ev_before: dict[str, Any] | None = None  # 刚走上一个事件格：走之前地图上的数字（事件完了拿来算这个事件给了多少）
        self.ev_area = 0
        self.sort_tries = 0                          # 这一场战斗的队伍编组里，为了把排序换回「等级」点开过几次「分类」
        self.sort_taps = 0                           # 「分类」里点过几次「等级」那个圆点还没选上
        self.slot_bets = 0                           # 这一个事件格里已经押过几次金币（「再较量一次！」只押一次；走上事件格时清零）
        self.bet_watch = 0                           # 刚押完：接下来这么多个画面各存一张原图（押完以后出什么还没见过，留着以后补认法）
        self.event_gains: list[float | None] = []    # 这一趟每个事件折成多少分
        # 挂机恢复（2026-11-24）：换日、连接出错以后游戏会退回标题画面，afk.Recovery 负责走回来；这里记“正在往回走”的状态
        self.afk = getattr(runner, "recovery", None)
        self.rejoin = False                          # 从游戏外面走回来的路上（回到一局里面的页面就清掉）
        self.rejoin_taps = 0
        self._daychange_reverify_retreat = False
        self.pass_unsure = bool(adopt)               # 换过日 / 中途接手：出发前后的通行证数字没法比，就不比了
        # 真机伤害（2026-11-24 用户定的：测试的时候每场打完看一下输出，输出角色谁伤害高就调高比重）。没给 = 不看
        self.dmg = damage
        self.report_teams = {}
        self.boss_lineups = {}
        self.retry_clear_tabs = []
        self.retry_clear_steps = 0
        self.first_boss_setup = False
        self.boss_ready_tabs: set[int] = set()
        self.joint_boss_scan = None
        self._relay_resume = None
        self.boss_preview = None
        self.road_preview = None
        self.joint_boss_disabled = False
        self.boss_tab_unread = 0
        self.report_attempts = {}
        self.report_row = 0
        self.report_waits = 0
        self.boss_dmg = damage.scene_history("boss") if damage is not None else None
        self.road_dmg = damage.scene_history("normal") if damage is not None else None
        self.report_on = bool(damage_report) and damage is not None
        self.report_done = True                      # 这一场的伤害报告看过了没有（开打时置回 False）
        self.faces: list[np.ndarray | None] = []     # 开打前成员栏里每个位置的头像（打完去伤害报告里找同一张脸）
        self.face_names: list[str | None] = []       # 每个位置是谁
        self.faces_tab = 0                           # 这些头像是在首领战的第几队那个页签上截的（0 = 不是首领战）
        self.last_shares: dict[str, float] = {}      # 刚看的那张伤害报告里每个人占几成（没读全是空的）
        self.defeat_report = False                   # 这一场输在伤害不够：点「重新挑战」之前先看一眼伤害报告
        self.defeat_next_pending = False
        self.defeat_next_report_checked = False
        self.defeat_next_report_full = False
        self.last_roles: dict[str, str | None] = {}  # 这一场上场的人各算哪种职能
        self.last_secs: float | None = None          # 这一场现实里用了多少秒
        self.last_game: int | None = None            # 这一场游戏里用了多少秒（读战斗画面右上角的计时器）
        # 只有可比较的单队场景使用 MZQ；其他场景按标签编队。
        self.advisor = advisor
        self.combined_policy = combined_policy
        self.combined_rewards_required = combined_rewards_required or combined_policy is not None
        self.estimate = estimate
        self._mzq_paused = False
        self.alpha_snapshot = None
        growth_path = getattr(advisor, "account_growth", None)
        if isinstance(growth_path, (Path, str)):
            try:
                growth = alpha.read(Path(growth_path))
            except (OSError, ValueError) as exc:
                growth = {}
                self.r.log.event("alpha_read_error", reason=str(exc))
            self.alpha_snapshot = snap = alpha.for_run(growth)
            supported = {row["node_id"] for row in alpha.catalog()["nodes"] if row["v53_delta"]}
            active = set(snap["active_ids"])
            self.r.log.event("alpha_snapshot", snapshot=snap, model_panel_ids=sorted(active & supported),
                             outside_panel_ids=sorted(active - supported), mzq_enabled=self.estimate)
            if snap["status"] == "conflict":
                self.r.log.say("  阿尔法记录冲突，无法精确试打。请核对强化前置和三路合流。")
            elif snap["source"] == "default_full":
                self.r.log.say("  阿尔法强化默认全满。")
            else:
                self.r.log.say(f"  阿尔法已确认 {len(active)}/{len(alpha.node_ids())}，来源 {snap['source']}。")
        self.last_est: dict[str, Any] | None = None  # 这一场上场的那队估算下来会怎样（打完和真的结果一起记下来，以后拿来校）
        # 开局看首领（2026-11-18 用户定的）：到了区域 1 的地图先点进度条上的两个 BOSS 图标，看这一局区域 3 首领和最终首领是谁——
        # boss_avoid 里写了的首领直接撤退重开；别的就记下它们要什么（坦克、降魔攻……），招募时对应着拿
        self.scout, self.boss_avoid = bool(scout), [str(x) for x in (boss_avoid or [])]
        if self.tier.reroll:
            self.boss_avoid += [x for x in self.reroll["boss_avoid"] if x not in self.boss_avoid]
        self.scout_step = 0                          # 0 = 还没看区域 3 首领，1 = 还没看最终首领，2 = 看完了（或者看不了）
        self.scout_wait, self.scout_miss = False, 0  # 刚点了图标、在等「魔物详情」弹出来；点了没反应的次数
        self.bosses: list[str | None] = [None, None]  # 这一局的 [区域 3 首领, 最终首领]（对策表里的名字；没认出来是 None）
        self.boss_wants: dict[str, list[str]] = {"roles": [], "tags": []}     # 后面两个首领要的职能 / 效果：招募时名单里还没有就优先拿
        self.roster_tags: set[str] = set()           # 名单里的人已经有哪些特点（上一次编队时看的）
        self.unknown_joins = 0                       # 上一次看名单以后，加入了几个没认出名字的角色
        self.roster_heal = False                     # 名单里有没有“有奶”的人（职能是治疗，或者技能能给全队回血）
        self.run_units: dict[str, tuple[str | None, str | None]] = {}     # 这一局已经有的角色：全名 → (属性, 职能)。编队时看名单、角色加入时读名字，两边都往里记
        self.run_unnamed: list[tuple[str | None, str | None]] = []       # 名单里认不出名字的卡：(属性, 职能)（上一次编队时看的）
        self.ime_taps = 0                            # 输入法被弹出来的次数（不该发生；发生了点「确定」收起来）
        self.tries: list[dict[str, Any]] = []        # 这一场前面每次是怎么输的 [{"how": …, "team": [名字]}]：下一次怎么编队看它
        self.hp_log: list[tuple[float, list[float]]] = []     # 这一场战斗中隔一会儿读一次的血量 [(第几秒, [最前面的人 … 最后面的人])]
        # 商店：shop_buy = 买不买；shop_rate = 平时只买“每 1 分不超过这么多金币”的；shop_refresh_max = 更新一次最多肯花多少
        self.shop_buy, self.shop_rate, self.shop_refresh_max = bool(shop_buy), float(shop_rate), int(shop_refresh_max)
        self.shop: dict[str, Any] | None = None      # 正在逛的这家商店：更新了几次、买了什么、哪件核对不上不买了
        self.shop_factor: float | None = None        # 这一局商店价格相对原价的系数
        self.shops: list[dict[str, Any]] = []        # 这一趟逛过的每家商店的小结
        # 编队方式："role" = 认卡片上的职能和属性，按 strategy.py 的规则挑人（阶段 3）；"order" = 老办法，按名单顺序补满
        self.team_mode = team_mode
        self.defeat_retries = max(0, int(defeat_retries))   # 一场战斗打输以后最多再打几次；再输就撤退重开
        if self.tier.retries is not None:            # 第三、四档多给几次
            self.defeat_retries = max(self.defeat_retries, self.tier.retries)
        self.tb: dict[str, Any] | None = None        # 这一场的编队进度（看了哪些页签、打算带谁、还要点谁）
        self.attempt = 0                             # 这一场是第几次打（0 = 第一次）
        self.losses = 0                              # 这一趟一共输了几场
        self.boss_extra = 0                          # 首领战输过以后多编几队
        self.mzq_relay_required = False
        self.weak: str | None = None                 # 这一场敌人的弱点属性
        self.counters: dict[str, Any] = dict((counters or {}).get("enemies") or {})     # 对策表：敌人名字 → 攻略里的对策
        self.unseen_group: dict[str, Any] = dict((counters or {}).get("unseen_group") or {})   # 极难格子里一排敌人、认不出是哪一组时用的对策（要范围输出）
        self.enemy: str | None = None                # 这一场认出来的敌人（对策表里的名字）
        self.enemy_stage: str | None = None
        self.arena_event = False
        self.enemy_levels: tuple[int, ...] = ()
        self.road_enemy_count: int | None = None
        self.enemy_max_hp: int | None = None
        self.tweak: dict[str, Any] | None = None     # 对策表里这个敌人的那一条
        self.enemy_done, self.enemy_tries = False, 0
        self.chars: CH.CharBook = chars if chars is not None else CH.CharBook()      # 头像库：头像 → 名字（没给就只在这一趟里记）
        self.tag_learning = tag_learning
        tag_path = getattr(damage, "path", None) or getattr(self.chars, "path", None)
        if self.tag_learning is None and tag_path:
            try:
                self.tag_learning = TagLearning(Path(tag_path).with_name("tag_learning.sqlite3"))
            except Exception as exc:
                self.r.log.event("tag_learning_error", operation="open", error=str(exc))
        self.tag_attempts: dict[int, dict[str, Any]] = {}
        self.tag_result: str | None = None
        self.timed_hp: list[tuple[int, list[float]]] = []
        self._hp_anchor = None
        self.join_seen: tuple | None = None          # 上一屏已经读到的入队名字
        self.join_tries = 0
        self.join_scrolls = 0
        self.recruit_team = []
        self.recruit_win = False
        self.last_team: list[str] = []               # 这一场上场的人（认得出名字的写名字，认不出的写 职能/属性）
        self.last_had: list[str] = []                # 这一场上的队带着哪种保命的人（"tank" = 有坦克或肉的前排顶在最前面，"heal" = 有会给全队回血的人）
        self.run_wins: dict[str, int] = {}           # 本局角色胜场记录，供战绩展示
        self.last_front: tuple[str | None, float] | None = None     # 这一场顶在最前面的“替身坦克”（名字, 耐打程度）；队里有真坦克或没人顶是 None
        self._reported_inputs: set[tuple[str, str]] = set()
        self.battle_kind = "normal"
        self.roster: dict[str, int] = {}             # 名单里各职能有几个人（上一次编队时数的，加上之后招的）
        self.recruit_side: str | None = None         # 招募时往物理队还是法队凑（上一次编队时看名单定的）
        self.eff_tank = False                        # 这一场首领战，游戏在「对首领的有效效果」里写着“坦克型”
        self.lost_how: str | None = None             # 这一场上一次是怎么输的："timeout" 时间到了人还活着 / "wiped" 队伍倒了 / None 看不出来
        self.targets: str | None = None              # 这一场的敌人是一群（"multi"）还是一个（"single"）：战斗准备页面上看的
        self.full_tabs: set[str] = set()             # 这一场编队时，哪些页签满了一屏（后面可能还有没看到的角色）
        self.series: dict[str, int] = {}             # 各遗物系列现在几级（自己记的）
        self._clear_opening()
        self.opening_map = False
        self.opening_checked = False
        self.opening_route_checked = False
        self.pick_auto: list[int] | None = None
        self.battle_logged = False                   # 这一场的结果已经记进日志了
        self.guild_mark, self.guild_name = guild_mark, guild_name
        self.steps = max(0, int(steps))              # 0 = 只看全图、排路线，不走
        self.survey, self.edge_thr = survey, edge_thr
        self.route_values = dict(route_values or {})  # 每种格子值多少分（覆盖 plan.ROUTE_VALUES）；极难数相同的路线之间按它挑
        self.unknown_event = unknown_event           # 没见过的事件 / 认不出的选项："ask" 交给你，"first" 先选第 1 项
        self.slot_bet = bool(slot_bet)               # 「再较量一次！」押不押金币：默认不押（用户 2026-11-26 21:30 定的）；设置里 walk.slot_bet = true 才押
        self.boss = boss                             # "stop" 见到首领就撤退；"mid" 打区域 3 的首领；"all" 最终首领也打
        self.teams_mid, self.teams_final = max(1, min(3, teams_mid)), max(1, min(3, teams_final))
        if self.tier.boss_mid_teams is not None:     # 第四档：区域 3 首领一开始就多编一队
            self.teams_mid = max(self.teams_mid, min(3, self.tier.boss_mid_teams))
        if self.reroll["boss3_single"]:              # 勾了「区域 3 首领限一队」：只编队伍 1，重打也不加队
            self.teams_mid = 1
        self.cleared = False                         # 最终首领打完了，正在走结算
        self.at_final = False                        # 走到最终首领跟前了（这一趟不打，撤退）
        self.chest_taps = 0
        self.team_expect: tuple[int, int, int] | None = None     # 刚点了名单里的一格：（成员栏应该变成几个, 那一格的位置）
        self.choice_wait = 0
        self.area = 0                                # 现在在第几个区域
        self.area_map: AreaMap | None = None
        self.visible_route_area: int | None = None   # 看全图失败后，这个区域按亮格走
        self.plan: Plan | None = None
        self.col = 0                                 # 在这个区域里已经走到第几列（0 = 还在出发点）
        self.cur_ly: int | None = None               # 现在站的那格在哪一行
        self.pending: TL.Tile | None = None          # 点了、还没确认移动的那一格
        self.restart = False                         # 撤退是因为极难走不到（外面可以据此重开）
        self.surveys: list[dict[str, Any]] = []
        self.hud: dict[str, int | None] = {"chars": None, "relics": None, "chests": None, "coins": None}   # 地图上最近一次读到的四个数字
        self.pending_victory_gold = 0  # 仅用于战后购买力估算，不写入实测余额或 MZQ 开战输入。
        self.reward_counts: dict[str, int] = {}  # 已确认结算，等待地图数字刷新。
        self.final_score: int | None = None          # 战前估分；接手续打时为下限
        self.result_score: int | None = None         # 结算页的实得分
        self.pick = "auto" if pick == "auto" else tuple(pick)
        self.event_defaults = event_defaults or {}
        self.battle_timeout = battle_timeout
        self.pass_before: np.ndarray | None = None
        self.departed = self.seen_confirm = self.seen_pick3 = self.ended = False
        if adopt:                                    # 接手：游戏已经停在公会选择页上了（上一局在换日时没了），当成已经点过「出发」
            self.departed = True
        # 接着打进行中的一局（2026-11-27 用户要的“从中途打”）：开始前勾了才有。游戏里有一局打到一半时，点「出发」会直接回到那一局的地图——
        # 没勾：照旧停下，不动它；勾了：从地图接手，后面和工具自己开的局一样走。只有地图能接（地图上看得到区域、数字和能走的格子，
        # 路线是从现在站的地方往后排的）；停在战斗准备上可以先点「查看地图」回去，别的页面（编队、战斗中、事件……）前面发生了什么不知道，不接。
        self.resume = bool(resume)
        self.took_over = False                       # 这一局是接手的（出发前的通行证数字、前面走过的格子都没看到）
        self.resume_roster_due = False
        self.marks_said = False                      # 「区域 1 凑齐双印记」说不准的那句话说过没有
        self.resume_said = False
        self.mid_area = False                        # 接手以后还没看过图：第一次看图是从区域中途看起的
        self.pass_block: str | None = None           # 勾了接着打时：通行证不够出发的那句话先留着，点了「出发」真到了公会选择页（没有进行中的一局）再停
        self.want_retreat = False
        self._retreat_request = None
        self._stall_counts = Counter()
        self._stall_panel = False
        self._stall_resume = None
        self._stall_home_page = None
        self._stall_retreat = None
        self._refund_pending = False
        self._enemy_retry_key = None
        self._can_restart = can_restart
        self.batch_restart = batch_restart
        self._lineup_retreat = None
        self._resume_battle = False
        self._moving = None
        self._map_counts = {}
        self.why_retreat = ""
        self.moves: list[str] = []                   # 走过的格子类型
        self.battles = 0
        self.fighting = False                        # 点了「战斗开始」，还没见到 WIN!
        self.arriving = False                        # 刚确认了移动，这一格的内容（战斗 / 三选一 / 事件 / 商店）还没弹出来
        self.arrive_wait = 0
        self.team_changed = self.equip_done = self.auto_done = False
        self.map_idle = 0
        self.win_wait = 0
        self.team_retry = 0
        self.beat = 0.7                              # 点完名单里的格子后停这么久再看（对勾要半秒左右才盖上去）
        self.patience = 1.0                          # 各种“再等等看”的时长倍数（测试里调小）
        self.result: dict[str, Any] = {}

    # ---- 小工具 ----
    def _read_passes(self, img: np.ndarray) -> int | None:
        return read_passes(img)

    def _same_pass(self, img: np.ndarray) -> tuple[bool, float]:
        if self.pass_unsure or self.pass_before is None:     # 换过日（通行证可能每天会变）/ 中途接手：不比，按“对得上”算
            return not self.cleared, 0.0
        now = self.r.book.crop(img, "pass_count")
        diff = float(np.abs(now.astype(np.int16) - self.pass_before.astype(np.int16)).mean())
        return diff < 2.5, diff

    def _pass_check(self, img: np.ndarray) -> tuple[bool, float, str, int | None]:
        """回到迷宫首页：通行证对不对得上。返回（对得上吗, 数字那一块的图像差异, 要说的话, 现在读到几张）。

        游戏每天北京时间 12 点会发一张通行证（2026-11-27 两台电脑上都撞上了：一趟跨过 12 点，撤退回来比出发前多 1 张，
        以前只比“数字那一块图像变没变”，把变多也当成出错、整次任务停掉）。所以读得出数字时按数字比，只有**变少**才算对不上：
          撤退回来：不比出发前少就对；打通结算回来：这一局用掉 1 张，不比“出发前 - 1”少就对。
        数字读不出来时照旧比图像（撤退：应该没变；打通：应该变了）。"""
        same, diff = self._same_pass(img)
        if self.pass_unsure or self.pass_before is None:
            return True, diff, "", None
        after = self._read_passes(img)
        before = self.passes
        if not self.cleared and same:                # 撤退回来、数字那一块和出发前一模一样：没变，不用再看读出来的数（免得读错一位闹误会）
            return True, diff, "", after
        if before is None or after is None or not 0 <= after <= 999:
            return ((not same) if self.cleared else same), diff, "", after
        expect = before - 1 if self.cleared else before
        if after < expect:
            return False, diff, f"出发前 {before} 张，现在 {after} 张，比应该有的 {expect} 张少了 {expect - after} 张", after
        if after > expect:
            return True, diff, (f"出发前 {before} 张、现在 {after} 张，比应该有的 {expect} 张多 {after - expect} 张："
                                "游戏每天北京时间 12 点会发通行证，不是出错"), after
        return True, diff, "", after

    def _tap_wait(self, s: Seen, box: NBox, label: str, think: bool = False, timeout: float = 6.0) -> str:
        # 12.6.1 将旧地图按钮的位置改成了跳过。所有恢复和撤退路径都经过这里。
        controls = getattr(getattr(s, "res", None), "controls", {})
        if s.page == "battle_ready" and controls:
            if box == BOX["ready.map"]:
                box = controls.get("ready_map_round") or controls["ready_map"]
            elif box == BOX["ready.fight"]:
                box = controls.get("ready_challenge") or controls["ready_fight"]
        elif s.page == "win_next" and controls and box == BOX["win.next"]:
            box = controls["win_next_btn"]
        elif s.page == "battle_ready" and "ready_map_round" in getattr(s.res, "hits", {}):
            if box == BOX["ready.map"]:
                box = (700, 587, 32, 38)
            elif box == BOX["ready.fight"]:
                box = (1040, 588, 160, 38)
        res = self.r.tap(s, box, label, think)
        if res != "changed":
            self.r.wait_leave(s.page, timeout)
        return res

    def _read_hud(self, img: np.ndarray) -> int | None:
        """读地图上的角色数 / 遗物数 / 宝箱数 / 金币。前三个一局里只增不减：读到比上次小的就不信（多半是漏了一位）。"""
        h = HUD.read_hud(self.r.book, img).as_dict()
        self._merge_hud(h)
        # 只有本帧可信读数能作为低分重开的依据，展示仍可使用缓存。
        self._map_counts = {k: v for k, v in h.items() if v is not None and v == self.hud.get(k)}
        return h["chars"] if h["chars"] == self.hud["chars"] else None

    def _merge_hud(self, h):
        new = dict(self.hud)
        for k, v in h.items():
            if v is None:
                continue
            if k != "coins" and new[k] is not None and v < new[k]:
                self.r.log.event("hud_drop", field=k, was=new[k], read=v)
                continue
            new[k] = v
            if k == "coins":
                self.pending_victory_gold = 0
            self.reward_counts.pop(k, None)
        if new != self.hud:
            self.hud = new
            self.r.log.event("hud", **new, moves=len(self.moves))

    def _advance_reward_count(self, key):
        count = self.reward_counts.get(key, self.hud.get(key))
        if type(count) is int:
            self.reward_counts[key] = count + 1

    def _auto_shop_route(self) -> bool:
        return self.shop_buy and self.survey and not isinstance(self.route_values.get("shop"), (int, float))

    def _route_budget(self):
        coins = self.hud.get("coins")
        if self.area == 5 and self._auto_shop_route() and coins is not None and not self._shop_rule():
            return (coins, *road_income(self.fights))
        return None

    def _route_values(self) -> dict:
        """排路线用的每种格子的分值。商店那一项写的是 "auto"（默认）时按现在手里的金币现算；不买东西时商店不值分。"""
        v = dict(self.route_values)
        if not isinstance(v.get("shop", "auto"), (int, float)):
            v["shop"] = shop_value(self.hud["coins"], self.area) if self.shop_buy else 0.0
        if self._route_budget() is not None:
            v.setdefault("normal", 400)  # 普通战和角色各 200，金币只在实际经过的商店折分。
        return v

    def _say_final_score(self) -> None:
        c, rl = self.hud["chars"], self.hud["relics"]
        n, e = self.moves.count("normal"), self.moves.count("extreme")
        if c is None or rl is None:
            self.r.log.say("      左下角的角色数 / 遗物数没读出来，这一趟算不了分数。")
            return
        self.final_score = score_if_cleared(c, rl, n, e)
        self.r.log.say(f"      现在：角色 {c}、遗物 {rl}，普通战 {n} 场、极难 {e} 场"
                       + (f"，金币还剩 {self.hud['coins']}" if self.hud["coins"] is not None else "")
                       + ("。续打估分下限是 " if self.took_over else "。把最终首领打掉的话，最终分数是 ") + f"{self.final_score:,}。")
        self.r.log.event("final_score", score=self.final_score, chars=c, relics=rl, normal=n, extreme=e, coins=self.hud["coins"])

    def _boss_ok(self) -> bool:
        return (self.boss in ("mid", "all") and self.area == 3) or (self.boss == "all" and self.area == 5)

    def _final_gate(self) -> None:
        """走到最终首领跟前了（final_stop 才会来）。V1.0 的规矩（2026-11-25 用户定的）：
        - 没勾「使用门票」：停在这里，任务结束（不撤退、不打）——这一局交给你；分数那一格不看。
        - 勾了：估分没到你定的分数（定了的话）→ 撤退重打，门票不用、不算一局；到了（或者没定分数）→ 打最终首领，打完游戏自动结算、用 1 张门票。
        打最终首领只有 settle_spend（界面上那个勾，每次都要重新勾）给了才会发生。"""
        r = self.r
        sc, want = self.final_score, self.settle_score
        if not self.settle_spend:
            self.settled = "hold"
            r.log.event("settle", decision="hold", score=sc, want=want)
            raise Hold("走到最终首领跟前了" + (f"（{'至少' if self.took_over else '预计'}能得 {sc:,} 分）" if sc is not None else "") + "。这一次没有勾「使用门票」，所以停在这里、任务结束："
                       "你自己打掉它就结算；不想要这一局就在地图上点「撤退（无报酬）」")
        if want > 0 and sc is None:
            r.pause(self.beat)
            fresh = r.look()
            if fresh.page == "map":
                self._read_hud(fresh.img)
                self._say_final_score()
                sc = self.final_score
            if sc is None:
                self.settled = "hold"
                r.log.event("settle", decision="hold", score=None, want=want, why="score_unreadable")
                raise Hold(f"复读后仍无法估分，无法确认是否达到 {want:,}。保留本局，停在最终首领前")
        if want > 0 and sc < want:
            if self.took_over:
                self.settled = "hold"
                r.log.event("settle", decision="hold", score=sc, want=want, why="incomplete_history")
                raise Hold(f"续打前的战斗数未知，估分下限 {sc:,}，无法确定是否达到 {want:,}。保留本局，停在最终首领前")
            r.pause(self.beat)
            fresh = r.look()
            if fresh.page == "map":
                self._read_hud(fresh.img)
                self._say_final_score()
            if (fresh.page != "map" or not {"chars", "relics"} <= self._map_counts.keys()
                    or self.final_score != sc):
                self.settled = "hold"
                r.log.event("settle", decision="hold", score=self.final_score, want=want, why="score_unstable")
                raise Hold("终局低分复核不一致或读数缺失，保留本局")
            self.settled, self.restart = "redo", True
            self.why_retreat = f"估分 {sc:,} 不到你定的 {want:,}，不结算，撤退重打"
            r.log.event("settle", decision="redo", score=sc, want=want)
            return
        if self.passes is not None and self.passes <= self.keep_passes:
            self.settled = "hold"
            r.log.event("settle", decision="hold", score=sc, want=want, why="keep_passes", passes=self.passes)
            raise Hold(f"走到最终首领跟前了，但门票只剩 {self.passes} 张、设置里说要留 {self.keep_passes} 张：不打最终首领，停在它跟前交给你")
        self.settled, self.boss = "fight", "all"
        r.log.say((f"      估分 {sc:,}" + (f" 达到你定的 {want:,}" if want > 0 else "") if sc is not None else "      分数没算出来（你没定分数线）")
                  + "：打最终首领。打完游戏会自动结算，用掉 1 张门票（这是你这一次勾了「使用门票」）。")
        r.log.event("settle", decision="fight", score=sc, want=want)

    def _boss_stop_reason(self) -> str:
        if self.boss == "mid" and self.area == 5:
            return "下一格是最终首领（打完会自动结算、用掉通行证，所以不打）"
        return "下一格是首领"

    def _boss_teams(self) -> int:
        return min(3, self._boss_teams_base() + self.boss_extra)

    def _boss_teams_base(self) -> int:
        # 五区先独立提名单队。服务临时暂停不能在编队途中改变队数。
        if self.area == 5 and self.combined_policy is not None and self.estimate:
            return 1
        return self.teams_final if self.area == 5 else self.teams_mid

    def _prepare_boss_teams(self, *, first: bool = False) -> None:
        self.first_boss_setup = first
        self._reset_joint_boss()
        self.boss_ready_tabs.clear()
        self.retry_clear_steps = 0
        wanted = self._boss_teams() if first else 3
        # Role mode clears the first team's own members while building it.
        self.retry_clear_tabs = ([] if first and wanted == 1 and self.team_mode == "role"
                                 else [*range(2, wanted + 1), 1])

    def _reset_joint_boss(self) -> None:
        self.joint_boss_scan = None
        self.joint_boss_disabled = False
        self.boss_tab_unread = 0
        self._relay_resume = None

    def _read_boss_tab(self, s: Seen) -> int:
        tab = TM.boss_tab(s.img)
        if tab:
            self.boss_tab_unread = 0
            return tab
        self.boss_tab_unread += 1
        if self.boss_tab_unread >= 6:
            r = self.r
            r.log.shot(s.img, "boss_tab_unread", png=True)
            r.log.event("boss_tab_unread", frames=self.boss_tab_unread, attempt=self.attempt,
                        joint=self.joint_boss_scan is not None, fallback=self.joint_boss_disabled,
                        clearing=list(self.retry_clear_tabs))
            if self.joint_boss_scan is not None:
                self._joint_boss_fallback("boss_tab_unread")
            elif self.batch_restart:
                raise PageStall("连续无法识别首领编队的当前页签")
            else:
                raise Halt("连续无法识别首领编队的当前页签。请确认游戏停在首领编队页并手动选中「队伍1」，再继续。")
        self.r.pause(self.beat)
        return 0

    def _retry_enemy_task(self, s):
        """任务匹配依赖准备页。每次战斗尝试只退回一次，最多读取两轮。"""
        r = self.r
        key = (self.area, len(self.moves), self.battles, self.attempt)
        if (self.want_retreat or self.ended or self.fighting
                or self.rejoin or self.pending is not None or self._moving or self.boss_ready_tabs
                or s.page != "dlg_team" or self.battle_kind not in ("normal", "extreme", "boss")):
            raise Halt("敌方关卡未匹配，无法安全重读，保留本局")
        if self._enemy_retry_key == key:
            if self.batch_restart:
                raise LineupBlocked("重读后仍未匹配敌方关卡", "dlg_team")
            raise Halt("敌方关卡未匹配，无法安全重读，保留本局")
        self._enemy_retry_key = key
        self._log_enemy_problem(0)
        position = self._stall_position()
        self._sync_hands(s.page)
        if position != self._stall_position() or self._tap_wait(
                s, BOX["team.cancel"], "敌方关卡未匹配，取消编队回准备页重读") != "tapped":
            raise Halt("取消编队时画面变化，保留本局")
        self.tb = self.road_preview = self.boss_preview = None
        self.full_tabs = set()
        if self.battle_kind == "boss":
            self._prepare_boss_teams()
        previous = None
        for scan in (1, 2):
            r.pause(0.5 * scan)
            ready = r.observe()
            self._sync_hands(ready.page)
            if (ready.page != "battle_ready" or ready.res.busy or position != self._stall_position()
                    or self.rejoin or self.want_retreat or (self.afk is not None and self.afk.recovering)):
                raise Halt("重读敌方时未确认原战斗准备页，保留本局")
            # 外层已经在取两帧，跳过首次读名的内层等待，确保日志和截图对应同一帧。
            self.enemy_done, self.enemy_tries = False, 2
            self.enemy = self.learning_enemy = self.enemy_stage = self.enemy_max_hp = None
            self.tweak = self.weak = self.road_lineup = self.road_enemy_count = None
            self.enemy_levels = ()
            if not self._read_enemy(ready):
                raise Halt("读取敌方期间页面变化，保留本局")
            self._sync_hands(ready.page)
            if position != self._stall_position():
                raise Halt("重读敌方期间行程变化，保留本局")
            stage = self._combined_stage(self.combined_policy)
            # 只在原读数被拒绝后复核，禁止把两帧互相矛盾的字段拼成一个敌人。
            current = (stage, self._learning_enemy(), tuple(self.enemy_levels), self.enemy_max_hp,
                       self.road_enemy_count, self.arena_event)
            evidence = self._learning_enemy() or self.enemy_levels or self.enemy_max_hp
            confirmed = bool(evidence) and stage is not None and current == previous
            r.log.event("enemy_task_retry", scan=scan, area=self.area, battle=self.battle_kind,
                        enemy=self.enemy, levels=self.enemy_levels, maximum_hp=self.enemy_max_hp,
                        count=self.road_enemy_count, stage=stage, confirmed=confirmed, arena=self.arena_event)
            if confirmed:
                r.log.say("      两次重读敌方关卡一致，重新编队。")
                return
            if stage is None or scan == 2:
                self._log_enemy_problem(scan, unstable=stage is not None and current != previous)
            previous = current
            r.log.shot(ready.img, "enemy_task_missing", png=True)
        raise LineupBlocked("两次重读仍未稳定确认敌方关卡，已保存敌阵截图", "battle_ready")

    def _log_enemy_problem(self, scan, *, unstable=False):
        """只在异常路径对照关卡表。相近项用于排查，绝不作为编队或撤退依据。"""
        policy = self.combined_policy
        name = self._learning_enemy()
        count = self.road_enemy_count
        levels, hp = Counter(self.enemy_levels), self.enemy_max_hp
        arena = self.arena_event and self.battle_kind == "extreme"
        candidates = []
        if self.battle_kind in ("extreme", "boss") and isinstance(policy, journey_combined.CombinedPolicy):
            db = self.advisor.inputs
            waves = {db.stages[k]["wave"] for k in db.enemy_stages.get(name, ())}
            for quest, row, expected, size, maximum in policy._hard_and_boss_tasks:
                if not (policy._task_in_area(row, self.battle_kind, self.area) or arena and row[1] == "hard"):
                    continue
                conflicts = [label for label, mismatch in (
                    ("名称", waves and row[0] not in waves), ("数量", count is not None and size != count),
                    ("等级", not levels <= expected), ("生命", hp is not None and hp != maximum),
                ) if mismatch]
                candidates.append(dict(quest=quest, area=row[2], conflicts=conflicts, count=size,
                                       levels=sorted(expected.elements()), maximum_hp=maximum))
        candidates.sort(key=lambda c: (len(c["conflicts"]), "名称" in c["conflicts"], c["quest"]))
        nearest = candidates[:3]
        if unstable:
            issue = "两帧结果不一致"
        elif self._needs_cross_area_level():
            issue = "缺等级，跨区无法确认"
        elif count and levels and len(self.enemy_levels) != count and self.battle_kind == "boss" and not name:
            issue = "敌方人数与等级条数不一致"
        elif arena and not hp and count == 1:
            issue = "缺最大生命，无法核对跨区敌人"
        elif nearest and nearest[0]["conflicts"]:
            issue = "与首个候选不符：" + "、".join(nearest[0]["conflicts"])
        else:
            issue = "关卡证据不足"
        if arena:
            issue = "斗技场·" + issue
        self.r.log.event("enemy_task_conflict", scan=scan, area=self.area, battle=self.battle_kind,
                         enemy=self.enemy, trusted_name=name, count=count, levels=self.enemy_levels,
                         maximum_hp=hp, arena=arena, issue=issue, candidates=nearest)
        if scan != 1:
            ids = "、".join(str(c["quest"]) for c in nearest)
            self.r.log.say(f"      {issue}" + (f"｜参考关卡 {ids}" if ids else ""))

    def _retry_model_scan(self, reason, *, relay, stalled=False):
        """重建本次编队，不消耗实战重试次数，也不复用失效的队伍占用。"""
        key = (self.battles, self.attempt, self._boss_teams() if relay else 1)
        if getattr(self, "_model_scan_key", None) != key:
            self._model_scan_key, self._model_scans = key, 0
        self._model_scans += 1
        self.r.log.event("model_replan", n=self.battles + 1, attempt=self.attempt,
                         relay=relay, reason=reason, scan=self._model_scans)
        if self._model_scans > 2:
            if self.batch_restart:
                raise LineupBlocked(f"两次重扫仍无法确认阵容。{reason}", "dlg_team")
            if stalled:
                raise PageStall(reason)
            raise Halt(f"L1/L2 两次重扫后仍无法确认阵容，保留本局。{reason}")
        self.r.log.say(f"      {reason}。重新扫描并由 L1/L2 配队（{self._model_scans}/2）。")
        self.team_changed = self.equip_done = self.auto_done = False
        self.road_preview = self.boss_preview = None
        self.full_tabs = set()
        if relay:
            self._prepare_boss_teams()
            self.tb = None
        else:
            self.tb = self._new_tb(self.tb["boss_tab"])
            self.tb.update(phase="rescan", named_rescan=True)
        self.r.pause(self.beat)

    def _joint_boss_fallback(self, reason: str) -> None:
        self.r.log.event("joint_boss_fallback", reason=reason, attempt=self.attempt)
        explanation = {
            "boss_tab_unread": "未识别当前队伍页签",
            "manual_input": "编队期间检测到手动操作",
            "card_missing_or_ambiguous": "候选角色卡缺失或识别有歧义",
            "card_unavailable": "候选角色已被占用或无法上场",
            "tap_unverified": "未确认角色上场操作生效",
            "sort_changed": "名单排序已变化",
            "unexpected_occupied_row": "应为空的队伍仍有成员",
            "scan_or_allocation": "名单未扫齐、有角色占用或无法分配所需队伍",
            "unexpected_full_row": "成员栏已满且与计划不符",
            "member_bar_mismatch": "实际成员栏与接力方案不符",
        }.get(reason, reason)
        self.r.log.say(f"      接力编队中断。{explanation}。")
        if reason == "manual_input":
            scan = self.joint_boss_scan or self._relay_resume or {}
            resume = {field: scan[field] for field in ("combined_job", "combined_judge") if field in scan}
            if self.boss_preview is not None:
                self.boss_preview[2].cancel()
                self.boss_preview = None
            self._prepare_boss_teams()
            self._relay_resume = resume
            self.team_changed = self.equip_done = self.auto_done = False
            return
        if self.combined_policy is not None or self.combined_rewards_required:
            self._retry_model_scan(explanation, relay=True, stalled=reason in {
                "boss_tab_unread", "tap_unverified", "unexpected_occupied_row", "member_bar_mismatch"})
            return
        if ("by_name" in (self.joint_boss_scan or {}) and self.tb and
                reason in ("card_missing_or_ambiguous", "card_unavailable", "tap_unverified")):
            row = self.tb["boss_tab"]
            if set(range(1, row)).issubset(self.boss_ready_tabs):
                # Other rows were emptied before row 1. Keep verified teams;
                # clear and rescan this row, excluding cards locked by them.
                self.joint_boss_scan = None
                self.joint_boss_disabled = row != 1
                self.tb = None
                self.team_changed = self.equip_done = self.auto_done = False
                self.r.log.event("boss_preview_rescan", row=row, kept=sorted(self.boss_ready_tabs))
                return
        if self.mzq_relay_required and not self.attempt:
            raise Halt(f"接力编队中断。{explanation}。请检查当前队伍和名单。")
        self._prepare_boss_teams(first=self.first_boss_setup)
        self.joint_boss_disabled = True
        self.tb = None

    def _extreme_mode(self) -> str:
        """这个区域排路线时对极难的要求（plan.make_plan 的 extreme）。平时就是档位定的。
        区域 4（有两个极难的那一层）：2026-11-27 用户定的“四层没双 ex 重开……不再作为默认选项”——
        勾了（reroll 里的 double_ex4）= 两个都要走到，走不到就撤退重开；没勾 = 能走到几个打几个，不为这个重开。第四档不走极难，不管。
        带着“不走商店”那一条的区域（默认只有区域 2，见 _shop_rule）：第三档也按一列不落来——要有一条不过商店、又经过极难的路才往下走。"""
        mode = self.tier.extreme
        if self.area == 4 and mode != "avoid":
            return "all" if self.reroll["double_ex4"] else "most"
        if mode == "most" and self._shop_rule():
            # 2026-11-28 用户定的：绕商店那个勾要“绕过商店且经过极难才不重开”。第一、二档本来就是极难一列不落；
            # 第三档平时走不到极难不重开，带着这条时在这个区域也按一列不落来（走不到 → _give_up 撤退重开）。第四档不走极难，只看商店。
            return "all"
        return mode

    def _shop_rule(self) -> bool:
        """这个区域带不带“不走商店”这一条（默认只有区域 2）：第一档自带；别的档位勾了「更多选项」里那个勾（reroll 里的 no_shop_always）也带。"""
        return bool((self.tier.reroll or self.reroll["no_shop_always"]) and self.area in self.reroll["no_shop_areas"])

    def _need_marks(self, m: AreaMap, col: int, starts: list[int], plan: Plan) -> Plan | None:
        """勾了「区域 1 凑齐双印记」（reroll 里的 marks_first = 2）：区域 1 的第 2、4 列各有一个印记格（给角色的格子），
        要踩到这么多个才往下走；踩不到 → 安排撤退重开，返回 None。踩得到 → 返回踩印记最多的那条路（别的照旧按分值挑）。
        地图上有没认出来的格子、说不准的时候不重开。接手的一局（前面走过什么没看到）不管。"""
        want = int(self.reroll["marks_first"])
        if want <= 0 or self.area != 1 or not plan.ok or self.took_over:
            return plan
        big = 100000.0
        vals = self._route_values()
        mark = tile_value("mark", vals)
        kinds = lambda pl: [m.rows.get(c, {}).get(ly) for c, ly in pl.path]      # noqa: E731
        best = make_plan(m, col, starts, self.edge_thr, {**vals, "mark": mark + big}, self._extreme_mode())
        done = self.moves.count("mark")
        got = done + kinds(best).count("mark")
        if best.ok and got >= want:
            best.value -= big * kinds(best).count("mark")
            return best
        maybe = make_plan(m, col, starts, self.edge_thr, {**vals, "mark": mark + big, "unknown": tile_value(None, vals) + big}, self._extreme_mode())
        unsure = done + sum(k in ("mark", None) for k in kinds(maybe))
        r = self.r
        if maybe.ok and unsure >= want:              # 有没认出来的格子，可能就是印记格：说不准，不为这个重开
            if not self.marks_said:
                self.marks_said = True
                r.log.say(f"      勾了「区域 1 凑齐双印记」，但这张图上有没认出来的格子，分不清踩不踩得到 {want} 个印记格：不为这个重开。")
            maybe.value -= big * sum(k in ("mark", None) for k in kinds(maybe))
            return maybe
        why = f"区域 1 踩不到 {want} 个印记格（给角色的格子），最多 {got} 个（勾了「区域 1 凑齐双印记」）"
        r.log.say(f"      {why}：撤退重开。")
        r.log.event("marks_restart", area=self.area, col=self.col, got=got, want=want, path=[[c, ly] for c, ly in best.path])
        self.want_retreat, self.why_retreat, self.restart = True, why, True
        return None

    def _visible_tile(self, rc: list[TL.Tile]) -> TL.Tile:
        if self._shop_rule():
            rc = [t for t in rc if t.kind != "shop"] or rc
        return pick_visible_tile(rc, self._route_values(), self._extreme_mode()) or rc[0]

    def _choose_tile(self, rc: list[TL.Tile], cols: list | None = None) -> TL.Tile | None:
        """按路线选下一格，缺少连线时按实际亮格走。返回 None 表示路线规则要求重开。"""
        r, m = self.r, self.area_map
        if not rc:
            return None
        if m is None:
            return self._visible_tile(rc)
        if cols:
            glow_x = sum(t.x for t in rc) / len(rc)
            where = locate(m, cols, glow_x, self.col + 1, self.edge_thr)
            if where is not None:
                r.log.say(f"      地图位置纠偏：人物从记录的第 {self.col} 列校正到第 {where.col} 列"
                          f"（匹配 {where.hits} 格），发光格在第 {where.col + 1} 列。")
                r.log.event("route_relocated", area=self.area, was_col=self.col, col=where.col,
                            ly=where.ly, hits=where.hits, seen_player=where.seen_player)
                self.col = where.col
                if where.ly is not None:
                    self.cur_ly = where.ly
        known = sorted(m.rows.get(self.col + 1, {}))

        def row_of(t: TL.Tile) -> int:
            """这个发光的格子在地图里是哪一行。差几个像素就对到看全图时记下的那一行上（行高在路线里是当键用的）。"""
            near = min(known, key=lambda y: abs(y - t.ly), default=t.ly)
            return near if abs(near - t.ly) <= 12 else t.ly

        by_row = {row_of(t): t for t in rc}
        glow = sorted(by_row)
        if self.col >= 1 and self.cur_ly is not None:
            guess = m.nexts(self.col, self.cur_ly, self.edge_thr)
            if guess != glow:
                r.log.say(f"      注意：看全图时判断从这格能去 {'/'.join(row_name(y) for y in guess) or '（无）'}，"
                          f"实际发光的是 {'/'.join(row_name(y) for y in glow)}，以实际为准。")
                r.log.event("edge_mismatch", area=self.area, col=self.col, ly=self.cur_ly, guess=guess, glow=glow)
                # 实际亮格推翻了缓存连线，旧图不能再证明走不到目标。
                self.area_map = self.plan = None
                self.visible_route_area = self.area
                return self._visible_tile(rc)
        for ly, t in by_row.items():                 # 走到跟前看得更清楚：补上这一列的格子类型
            m.set_tile(self.col + 1, ly, t.kind, True)
        plan = make_plan(m, self.col + 1, glow, self.edge_thr, self._route_values(), self._extreme_mode(),
                         shop_budget=self._route_budget())
        if not m.complete or not plan.path:
            self.plan = None
            tile = self._visible_tile(rc)
            r.log.say(f"      缓存连线不足，按实际亮格走{tile.row_name}边。")
            r.log.event("route_visible_fallback", area=self.area, col=self.col + 1, row=tile.ly, kind=tile.kind,
                        reason="missing_edges" if m.complete else "map_incomplete")
            return tile
        self.plan = plan
        if not plan.ok:
            self._give_up(plan)
            return None
        alt = self._need_marks(m, self.col + 1, glow, plan)
        if alt is None:
            return None
        self.plan = plan = alt
        alt = self._avoid_shop(m, self.col + 1, glow, plan)
        if alt is None:
            return None
        self.plan = plan = alt
        want = plan.row_for(self.col + 1)
        if plan.blocked:
            r.log.event("route_extremes", area=self.area, col=self.col + 1, mode=self._extreme_mode(),
                        extremes=plan.extremes, wanted=plan.wanted,
                        skipped=plan.skipped, unreachable=plan.unreachable)
        return by_row[want] if want in by_row else min(rc, key=lambda t: abs(t.ly - want))

    def _avoid_shop(self, m: AreaMap, col: int, starts: list[int], plan: Plan) -> Plan | None:
        """这个区域不走商店（默认只有区域 2——用户定的“第二层如果必须走商店就重开”）。第一档本来就带；
        别的档位勾了「更多选项」里那个勾（reroll 里的 no_shop_always，2026-11-27）也带。
        2026-11-28 用户定的：这个勾是“必须绕过商店且经过极难才不重开”——要有**同一条路**既不过商店、又经过这个区域的极难。
        极难这一半在 _extreme_mode 里（第一、二、三档在这个区域都按一列不落排路线，走不到 → _give_up）；第四档不走极难，只看商店。
        选好的路不过商店：原样用。过商店：有不过商店、极难又不落的路就改走那条；没有 → 安排撤退重开，返回 None。"""
        if not self._shop_rule() or not plan.ok:
            return plan
        who = self.tier.name if self.tier.reroll else f"勾了「{SHOP_OPT}」"
        if not any(m.rows.get(c, {}).get(ly) == "shop" for c, ly in plan.path):
            return plan
        r = self.r
        mode = self._extreme_mode()
        alt = make_plan(m, col, starts, self.edge_thr, self._route_values(), mode, ban=("shop",))
        if alt.ok and (mode != "most" or alt.extremes == plan.extremes):
            if alt.path != self.shop_free_path[-len(alt.path):]:
                self.shop_free_path = list(alt.path)
                r.log.say(f"      原本的路要过商店；{who}，在区域 {self.area} 不走商店，改走：{self._plan_text(alt)}。")
                r.log.event("shop_avoid", area=self.area, col=self.col, path=[[c, ly] for c, ly in alt.path], was=[[c, ly] for c, ly in plan.path])
            return alt
        if alt.path:                                 # 不过商店的路是有的，但它经过不了极难；经过极难的路又都要过商店
            why = f"区域 {self.area} 没有既不过商店、又经过极难的路（不过商店就走不到极难）（{who}）"
        else:
            why = f"区域 {self.area} 绕不开商店（{who}）"
        r.log.say(f"      {why}：撤退重开。")
        r.log.event("shop_restart", area=self.area, col=self.col, path=[[c, ly] for c, ly in plan.path], no_extreme=bool(alt.path),
                    extremes=plan.extremes, shop_free_extremes=alt.extremes if alt.path else None)
        self.want_retreat, self.why_retreat, self.restart = True, why, True
        return None

    def _give_up(self, plan: Plan) -> None:
        why = f"区域 {self.area} 一条路线走不满极难{self._extreme_gaps(plan)}"
        if self.area == 4 and self.reroll["double_ex4"]:
            why += "（勾了「区域 4 走双极难」）"
        elif self.area != 4 and self.tier.extreme == "most" and self._shop_rule():
            why += f"（勾了「{SHOP_OPT}」）"          # 第三档平时不为极难重开，这一次是那个勾要的
        self.r.log.say(f"      {why}：撤退。")
        self.r.log.event("blocked", area=self.area, col=self.col, blocked=plan.blocked, extremes=plan.extremes,
                         wanted=plan.wanted, skipped=plan.skipped, unreachable=plan.unreachable)
        self.want_retreat, self.why_retreat, self.restart = True, why, True

    def _plan_text(self, plan: Plan) -> str:
        m = self.area_map
        assert m is not None
        parts = []
        for c, ly in plan.path:
            kind = m.rows.get(c, {}).get(ly)
            parts.append(row_name(ly) + (f"({KIND_NAMES.get(kind, '？')})" if kind else ""))
        return " → ".join(parts)

    @staticmethod
    def _extreme_gaps(plan: Plan) -> str:
        parts = []
        if plan.unreachable:
            parts.append("、".join(f"第 {c} 列" for c in plan.unreachable) + "在可走到尽头的路线中到不了")
        if plan.skipped:
            parts.append("、".join(f"第 {c} 列" for c in plan.skipped) + "在其他路线可达")
        return "；" + "，".join(parts) if parts else ""

    def _do_survey(self, s: Seen, rc: list[TL.Tile], sv=None) -> None:
        r = self.r
        mid = self.took_over and self.mid_area      # 接手的一局、第一次看图：是从这个区域的中途开始看的
        if sv is None:
            sv = Survey(r, self.area, self.edge_thr, mid=True) if mid else Survey(r, self.area, self.edge_thr)
        m = sv.run(s)
        if m is None:
            if sv.final is not None and not self.opening_map:
                self.visible_route_area = self.area
                self.mid_area = False
            return
        self.area_map = m
        self.mid_area = False
        if mid:
            r.log.say(f"      区域 {self.area} 从现在站的地方往后还有 {m.last} 列（下面的“第 1 列”是你现在这格的下一列）：")
        else:
            r.log.say(f"      区域 {self.area} 一共 {m.last} 列：")
        for line in m.describe(self.edge_thr):
            r.log.say("        " + line)
        crossed = m.crossed(self.edge_thr)
        if crossed:
            edges = "、".join(f"第 {c} 列{row_name(la)}→第 {c + 1} 列{row_name(lb)}（{score:.2f}）"
                             for c, la, lb, score in crossed)
            r.log.say(f"      已过滤交叉假连线：{edges}")
            r.log.event("crossed_edges", area=self.area, edges=[list(e) for e in crossed])
        plan = make_plan(m, 1, sorted(t.ly for t in rc), self.edge_thr, self._route_values(), self._extreme_mode(),
                         shop_budget=self._route_budget())
        self.plan = plan if m.complete and plan.path else None
        if m.complete and plan.ok:
            alt = self._need_marks(m, 1, sorted(t.ly for t in rc), plan)
            if alt is None:                          # 勾了「区域 1 凑齐双印记」、踩不到两个印记格：已经安排撤退重开
                self.surveys.append({"area": self.area, "cols": m.last, "extreme_cols": m.extreme_cols(), "ok": False, "blocked": [],
                                     "path": [[c, ly] for c, ly in plan.path], "value": plan.value, "ties": plan.ties,
                                     "kinds": [m.rows.get(c, {}).get(ly) for c, ly in plan.path], "marks_short": True})
                return
            self.plan = plan = alt
            alt = self._avoid_shop(m, 1, sorted(t.ly for t in rc), plan)
            if alt is None:                          # 这个区域绕不开商店，已经安排撤退重开
                self.surveys.append({"area": self.area, "cols": m.last, "extreme_cols": m.extreme_cols(), "ok": False, "blocked": [],
                                     "path": [[c, ly] for c, ly in plan.path], "value": plan.value, "ties": plan.ties,
                                     "kinds": [m.rows.get(c, {}).get(ly) for c, ly in plan.path], "shop_forced": True})
                return
            self.plan = plan = alt
        ex = m.extreme_cols()
        self.surveys.append({"area": self.area, "cols": m.last, "extreme_cols": ex, "ok": m.complete and plan.ok, "blocked": plan.blocked,
                             "skipped": plan.skipped, "unreachable": plan.unreachable,
                             "path": [[c, ly] for c, ly in plan.path], "value": plan.value, "ties": plan.ties,
                             "kinds": [m.rows.get(c, {}).get(ly) for c, ly in plan.path]})
        if m.complete and plan.ok:
            if not ex:
                note = "　（这个区域没有极难）"
            elif self.tier.extreme == "avoid":
                note = f"　（{self.tier.name}：能不走极难就不走，这条路上有 {plan.extremes} 个）"
            elif plan.blocked:
                who = "没勾「区域 4 走双极难」，" if self.area == 4 and self.tier.extreme == "all" else self.tier.name
                note = (f"　（路线打 {plan.extremes}/{plan.wanted} 个极难{self._extreme_gaps(plan)}；"
                        f"{who}不为这个重开）")
            else:
                note = f"　（极难在{'、'.join(f'第 {c} 列' for c in ex)}，都能走到）"
            r.log.say(f"      路线：{self._plan_text(plan)}" + note)
            if plan.ties > 1:
                r.log.say(f"      极难数一样的走法有 {plan.ties} 条，挑了路上格子最值分的这条（极难以外约 {plan.value:.0f} 分）。")
            r.log.event("plan", area=self.area, path=[[c, ly] for c, ly in plan.path], extremes=plan.extremes,
                        value=plan.value, ties=plan.ties, wanted=plan.wanted,
                        skipped=plan.skipped, unreachable=plan.unreachable)
        elif m.complete and plan.path:
            self._give_up(plan)

    def _after_event(self) -> None:
        """一个事件处理完、回到地图：算它给了多少（角色 200、遗物 400、5 金币 1 分）。第一档在前几个区域里给得少就撤退重开。"""
        r = self.r
        before, area = self.ev_before or {}, self.ev_area
        self.ev_before = None
        gain = TR.event_gain(before, self._map_counts)
        self.event_gains.append(gain)
        r.log.event("event_gain", area=area, gain=gain, before=before, after=dict(self._map_counts))
        if gain is None:
            return
        r.log.say(f"      刚才那个事件拿到的东西折成分数约 {gain:.0f}。")
        low, areas = self.reroll["event_min"], self.reroll["areas"]
        if self.tier.reroll and low > 0 and area <= areas and gain < low and not self.want_retreat:
            r.pause(self.beat)
            fresh = r.look()
            if fresh.page == "map":
                self._read_hud(fresh.img)
            if fresh.page != "map" or TR.event_gain(before, self._map_counts) != gain:
                r.log.event("event_restart_skipped", area=area, why="unstable_hud")
                return
            self.want_retreat, self.restart = True, True
            self.why_retreat = f"区域 {area} 的事件只拿到约 {gain:.0f} 分（{self.tier.name}：前 {areas} 个区域的事件低于 {low:.0f} 分就重开）"
            r.log.say(f"      {self.why_retreat}：撤退重开。")
            r.log.event("event_restart", area=area, gain=gain, low=low)

    def _matching_retreat(self):
        return (self.want_retreat and not self.ended and self._retreat_request ==
                (self.why_retreat, self.area, len(self.moves), self.attempt))

    def _sync_goal(self, last=""):
        if self.rejoin or (self.afk is not None and self.afk.recovering):
            goal = TaskGoal(GoalKind.REJOIN_RUN if self.seen_pick3 else GoalKind.RECOVER_TO_LAB)
        elif self._matching_retreat():
            goal = TaskGoal(GoalKind.RETREAT_REFUND, self.why_retreat, True,
                            "confirm" if self._refund_pending else "choose_or_confirm")
        else:
            phase = None
            if self.seen_pick3 or self.resume:
                phase = "result" if self.fighting or last in (
                    "battle", "defeat", "defeat_next", "win_crown", "win", "win_next"
                ) else "prepare"
                if last == "defeat" and not self.fighting:
                    phase = "retry"
            goal = TaskGoal(GoalKind.PROGRESS_RUN, battle_phase=phase)
        if hasattr(self.r, "set_goal"):
            self.r.set_goal(goal)
        else:
            self.r.goal = goal

    def _begin_rejoin(self):
        # 换日也会让最终确认框消失，需重新出发核实服务端是否已撤退。
        refund_unverified = self.ended and not self.cleared
        if refund_unverified or self.want_retreat or self._retreat_request or self._refund_pending or self._stall_retreat is not None:
            self.r.log.event("daychange_interrupt", pending=self._refund_pending, reason=self.why_retreat,
                             refund_unverified=refund_unverified)
            if refund_unverified:
                self.ended = False
            self._daychange_reverify_retreat = bool(refund_unverified or (self.want_retreat and not self.ended))
            self._refund_pending = False
            self._retreat_request = self._stall_retreat = None
            self._lineup_retreat = None
            self.want_retreat = self.restart = False
        self._moving = None
        self.rejoin, self.pass_unsure = True, True
        if not self.seen_pick3 and not self.ended:
            self.departed = self.seen_confirm = False
        self._sync_goal()

    def _on_daychange(self, s: Seen) -> None:
        """「日期变更」：国服每天 5 点换日，之后第一次和服务器说话就弹它，点「确认」游戏退回标题画面。"""
        r = self.r
        r.log.event("daychange", departed=self.departed, in_run=self.seen_pick3, moves=len(self.moves))
        if self.afk is None or not self.afk.on:
            r.log.shot(s.img, "daychange", png=True)
            raise Halt("游戏换日了（每天 5 点）：点「确认」以后会回到标题画面。现在没开“自己走回迷宫”（设置里的 walk.recover），所以停在这里")
        if not self.afk.can_see():
            r.log.shot(s.img, "daychange", png=True)
            raise Halt("游戏换日了（每天 5 点）：点「确认」以后会回到标题画面。" + AFK_BLIND)
        box = ui_goal.daychange_box(s, BOX["daychange.ok"])
        self.afk.begin("游戏换日了（每天 5 点）")
        self._begin_rejoin()
        self._tap_wait(s, box, "确认（日期变更：游戏会回到标题画面）")

    def _rejoined(self, s: Seen) -> None:
        """走回一局里面了：把“正在点 / 正在打”这些半截状态清掉，按现在看到的页面接着走。"""
        if self.afk is not None:
            self.afk.done(s.res.name)
        self.r.log.event("rejoined", page=s.page, moves=len(self.moves), was_fighting=self.fighting)
        self._map_counts = {}
        self.ev_before = None
        self._retreat_request = None
        if self.want_retreat and not self.ended:
            self.want_retreat = self.restart = False
            raise Halt("重连后无法确认原撤退条件，保留本局")
        if self._daychange_reverify_retreat:
            self.r.log.say("换日重连后回到原局，将按当前最新画面重新核实是否继续撤退")
            self._daychange_reverify_retreat = False
        self.rejoin, self.rejoin_taps, self.pass_unsure = False, 0, True
        self._sync_goal()
        self.departed = self.seen_confirm = True
        self.fighting = self.arriving = False
        self.tag_attempts.clear()
        self.tag_result = None
        self.pending, self.tb = None, None
        self.road_preview = self.boss_preview = None
        if self.battle_kind == "boss" and self.combined_policy is not None:
            self._prepare_boss_teams()
        self.map_idle = self.arrive_wait = 0

    BATTLE_TICK = 60.0                               # 计时器这么久没动过，才算“这场仗卡住了”（放 UB 动画时它会停几秒，不会停这么久）

    def _battle_cap(self) -> tuple[float, int]:
        """这场战斗最多等多久（秒），和它是几队的仗。battle_timeout 是**一队**的时间：首领战派了几队就乘几——
        几队是一队打完（或者倒了）下一队接着上，画面一直是战斗中，中间不会出 WIN!。
        （2026-11-26 玩家反馈：最终首领派了 3 队，300 秒不够，被当成“打了超过 300 秒还没结束”停了。）"""
        teams = max(1, self._boss_teams()) if self.battle_kind == "boss" else 1
        return float(self.battle_timeout) * teams, teams

    def _watch_battle(self) -> None:
        """战斗中：不点任何东西，等到出现 WIN!。打太久或者画面一直不认识（可能是打输了）就停。

        “太久”：过了 _battle_cap 的时间、而且计时器已经 BATTLE_TICK 秒没动过。计时器还在走就说明仗是真的还在打
        （游戏开的不是 4 倍速、UB 动画多的时候会比平常久），那就接着等，最多等到两倍。"""
        r = self.r
        r.log.say("      …战斗中（SET），等它打完")
        r.log.event("battle_start", n=self.battles + 1)
        t0 = last_battle = time.time()
        cap, teams = self._battle_cap()
        last_tm: int | None = None                   # 计时器上一次读到的数，和它最后一次变化是什么时候
        last_tick = t0
        said_long = False
        grace_until = None
        sample_second = None
        kind = self.battle_kind
        capture_hud = self.capture_battle_hud
        hud_enemy = None
        if capture_hud:
            hud_enemy = self._learning_enemy() if kind == "extreme" else self.enemy if kind == "boss" else None
        party_anchor = None
        previous_members = {}
        clock_segment = 1
        last_shield = None
        other = 0
        self.hp_log = []
        self.timed_hp = []
        self._hp_anchor = None
        left: int | None = None                      # 计时器上最后一次读到还剩多少秒
        lost_since: float | None = None              # 从什么时候开始一直是不认识的画面
        while True:
            r.check()
            s = r.look()
            self._poll_combined_review()
            now = time.time()
            if s.page == "dlg_daychange":
                self._on_daychange(s)
                return
            if s.res.known:
                lost_since = None
            elif lost_since is None:
                lost_since = now
            if (lost_since is not None and now - lost_since >= 2 and s.page == "unknown"
                    and getattr(s.res, "bar_y", None) is not None and self.afk is not None and self.afk.on):
                peeled = self.afk.try_fix(s, now - lost_since)
                if self.afk.recovering:
                    self._begin_rejoin()
                    return
                if peeled:
                    lost_since = None
                    last_battle = now
                    grace_until = None
                    continue
            if lost_since is not None and now - lost_since > 25.0 and self.afk is not None and self.afk.on:
                # 放 UB 动画时画面也会不认识几秒，但不会连着 25 秒：多半是连接出错之类的系统弹窗，交回主流程让挂机恢复看一眼
                r.log.say("      …战斗画面换成了一个不认识的画面，已经 25 秒了：交回去看是不是系统弹窗")
                r.log.event("battle_end", seconds=round(now - t0, 1), result="unknown")
                return
            game = VB.LIMIT - left if left is not None else None
            took = f"现实 {now - t0:.0f} 秒" + (f"、游戏里约 {game} 秒（计时器最后读到还剩 {left} 秒）" if game is not None else "")
            if s.page in ("win_crown", "win", "win_next"):
                self.last_secs, self.last_game = round(now - t0, 1), game
                r.log.say(f"      …打赢了，用时{took}")
                r.log.event("battle_end", n=self.battles + 1, seconds=round(now - t0, 1), game=game, result="win", battle=self.battle_kind,
                            attempt=self.attempt, team=[] if self._multi_boss() else list(self.last_team), enemy=self.enemy, est=self.last_est)
                self._remember(True)
                self.battle_logged = True
                return
            if s.page in ("defeat", "defeat_next"):
                self.last_secs, self.last_game = round(now - t0, 1), game
                r.log.say(f"      …打输了，用时{took}")
                r.log.event("battle_end", n=self.battles + 1, seconds=round(now - t0, 1), game=game, result="lose", battle=self.battle_kind,
                            attempt=self.attempt, team=[] if self._multi_boss() else list(self.last_team), enemy=self.enemy, est=self.last_est)
                self._remember(False)
                self.battle_logged = True
                return
            if s.page == "battle":
                last_battle, other = now, 0
                tm = VB.read_timer(r.book, s.img)    # 游戏是 4 倍速、放 UB 动画时计时器会停，现实秒数说明不了打了多久；计时器才是真的
                fresh_clock = tm is not None and tm != last_tm
                if capture_hud and fresh_clock:
                    if last_tm is not None and tm > last_tm:
                        self._hp_anchor = None
                        clock_segment += 1
                        sample_second = last_shield = None
                        party_anchor = None
                        previous_members = {}
                    elapsed = VB.LIMIT - tm
                    if (kind in ("normal", "extreme", "boss") and 0 <= elapsed <= VB.LIMIT
                            and (sample_second is None or elapsed - sample_second >= 3)):
                        status = {"shield": None}
                        if kind == "boss" or hud_enemy:
                            guide = self.counters.get(hud_enemy) or {}
                            stats = (guide.get("cn_area_stats") or {}).get(str(self.area)) or guide.get("stats") or {}
                            status = boss_status.read(s.img, hud_enemy, self.enemy_max_hp or stats.get("hp"))
                        shield = status["shield"]
                        change = None
                        if shield is not None:
                            if last_shield is not None and shield != last_shield:
                                change = "appeared" if shield else "disappeared"
                            last_shield = shield
                        party_hp = CD.battle_hp(s.img, CD.SLOTS)
                        row, members, party_anchor = self._boss_hud_members(s.img, party_hp, party_anchor,
                                                                          previous_members)
                        previous_members = {m["name"]: m["state"] for m in members if m["name"]}
                        boss_status.party_tp(s.img, members)
                        event = "boss_hud_sample" if kind == "boss" else "battle_hud_sample"
                        r.log.event(event, n=self.battles + 1, battle=kind, enemy=hud_enemy, area=self.area,
                                    road_lineup=getattr(self, "road_lineup", None) if kind == "normal" else None,
                                    attempt=self.attempt, segment=clock_segment, game_second=elapsed,
                                    party_hp=party_hp, team_no=row, members=members, shield_change=change, **status)
                        sample_second = elapsed
                if fresh_clock:
                    last_tm, last_tick = tm, now
                if tm is not None and (left is None or tm <= left):
                    left = tm
                if capture_hud and self.team_mode == "role":  # 失败时用血量变化区分前排先倒和全队一起崩
                    hp = CD.battle_hp(s.img, len(self.last_team) or CD.SLOTS)
                    if not self.hp_log or hp != self.hp_log[-1][1]:
                        self.hp_log.append((round(now - t0, 1), hp))
                        del self.hp_log[:-600]
                    if not self._multi_boss() and tm is not None and 0 <= tm <= VB.LIMIT:
                        elapsed = VB.LIMIT - tm
                        if not self.timed_hp or elapsed > self.timed_hp[-1][0]:
                            self.timed_hp.append((elapsed, hp))
                    if fresh_clock and 0 <= tm <= VB.LIMIT:
                        elapsed = VB.LIMIT - tm
                        if elapsed <= 15 or self._needs_hp_followup():
                            self._observe_team_hp(s.img, elapsed)
            elif s.res.known and not s.res.wait:
                other += 1
                if other >= 3:                       # 出现了别的认识的页面：交回主流程处理
                    r.log.event("battle_end", seconds=round(now - t0, 1), result=s.page)
                    return
            over = now - t0 > cap
            if over and now - last_tick <= self.BATTLE_TICK and now - t0 <= 2 * cap:
                over = False                         # 计时器还在走：仗是真的还在打，接着等（最多等到两倍）
                if not said_long:
                    said_long = True
                    r.log.say(f"      …这场已经打了 {now - t0:.0f} 秒，比平常久；计时器还在走，接着等（最多等到 {2 * cap:.0f} 秒）")
                    r.log.event("battle_long", seconds=round(now - t0, 1), cap=cap, teams=teams, timer=last_tm)
            if over or now - last_battle > 60.0:
                # 截图或结算动画偶尔会跨过超时线。只追加一次被动观察，不发战斗操作。
                if grace_until is None:
                    grace_until = now + 15.0
                    r.log.say("      战斗画面延迟，额外等 15 秒确认结果。")
                    r.log.event("battle_grace", seconds=round(now - t0, 1), timer=last_tm)
                if now < grace_until:
                    r.pause(0.5)
                    continue
                files = r.log.dump_recent("battle")
                r.log.event("halt", why="battle", shots=files, seconds=round(now - t0, 1), cap=cap, teams=teams)
                if now - last_battle > 60.0:
                    raise Halt("战斗画面消失后仍未确认胜负，无法安全回图，保留本局")
                how = f"首领战派了 {teams} 队，每队按 {self.battle_timeout:.0f} 秒算" if teams > 1 else f"一场按 {self.battle_timeout:.0f} 秒算"
                still = "计时器还在走，但已经等到两倍了" if now - last_tick <= self.BATTLE_TICK else f"计时器也有 {now - last_tick:.0f} 秒没动过了"
                frozen = ""
                if now - last_tick > 0.8 * (now - t0) and last_tm is not None:
                    # 几乎从开打起计时器就停在同一个数上：不是打得慢，是游戏卡住了。2026-11-27 一位玩家连着两次卡在优衣（公主）的大招动画上
                    # （计时器停在 1:25，画面是她的特写，背景还在动）——这是游戏 / 模拟器那边的事，工具战斗中什么都不点
                    frozen = (f"。计时器停在 {last_tm} 秒，可能卡在大招动画。最近编排的队伍：{'、'.join(self.last_team)}。"
                              "可以手动点击画面尝试跳过；反复出现时可在游戏设置里关闭大招动画。")
                    r.log.event("battle_frozen", timer=last_tm, team=list(self.last_team), seconds=round(now - t0, 1))
                raise Halt(f"这场战斗打了超过 {now - t0:.0f} 秒还没结束（{how}；{still}）{frozen}")
            r.pause(0.5)

    # ---- 各页面 ----

    def _report_inputs(self, reason, names):
        """同一局内，每个角色的同一种输入问题只显示一次。"""
        fresh = sorted({n for n in names if n and (reason, n) not in self._reported_inputs})
        if not fresh:
            return
        self._reported_inputs.update((reason, n) for n in fresh)
        label = "、".join(fresh[:6]) + (f"等 {len(fresh)} 人" if len(fresh) > 6 else "")
        self.r.log.say(f"      {reason}：{label}。")

    def _report_lineup_inputs(self, names, opening):
        excluded = sorted(set(names) - set(opening.names.values()))
        panels = opening.state.get("l1_state", {}).get("panel_sources", {})
        missing = panels.get("unavailable", [])
        versions = opening.state.get("l1_state", {}).get("unit_versions", {})
        if versions:
            self._report_inputs("国服预载按扫描和版本选档，使用模拟估算",
                                [opening.names[u] for u in versions if u in opening.names])
        if reason := opening.state.get("l1_unavailable"):
            self.r.log.say(f"      L1/L2 无法配队。{reason}。")
        if details := opening.state.get("l1_state", {}).get("panel_sources", {}).get("incompatible"):
            self.r.log.event("combined_incompatible", n=self.battles + 1, reasons=details)
        if excluded or missing:
            self.r.log.event("combined_roster_excluded", n=self.battles + 1,
                             unmapped=excluded, missing_panels=missing)
        self._report_inputs("角色版本未能匹配可用的模型角色，未参与配队提名", excluded)
        self._report_inputs("缺少可用的练度数据，未参与 L1 配队", missing)
        self._report_inputs("L1 配队含参考字段（如技能、EX）", panels.get("reference", []))

    def _combined_reward(self, decision, options, *, submit_only=False, **kwargs):
        policy = getattr(self, "combined_policy", None)
        if policy is None or self.advisor is None:
            return False, None
        key = journey_combined.fingerprint((decision, self.area, self.col, self.battles, options, kwargs,
                                           getattr(self, "alpha_snapshot", None),
                                           self.run_units, self.run_unnamed, self.unknown_joins, self.bosses,
                                           journey_inputs.reward_hud(self), self.series, self.teams_mid, self.teams_final,
                                           self._verified_relics(), policy.evidence_key(self.advisor, ())))
        saved = getattr(self, "_combined_reward_job", None)
        if saved is None or saved[0] != key:
            if saved is not None and saved[1] is not None:
                saved[1].cancel()
            snapshot_started = time.perf_counter()
            try:
                state = journey_inputs.reward(self, decision, options, **kwargs)
            except journey_combined.Unavailable as exc:
                self.r.log.event("combined_reward_skip", decision=decision, reason=str(exc))
                self.r.log.say(f"      跳过本次奖励估值。{exc}。")
                state = None
            else:
                if state is None:
                    hud = journey_inputs.reward_hud(self)
                    verified = self._verified_relics() is not None
                    missing = []
                    if decision != "opening":
                        if self.unknown_joins or self.run_unnamed or len(self.run_units) != hud.get("chars"):
                            missing.append("本局名单未核齐")
                        if not verified:
                            missing.append("遗物未核实")
                    if not self.chars.owned():
                        missing.append("账号角色未读取")
                    reason = "、".join(missing) or "无可评估的奖励候选或后续战斗"
                    self.r.log.event("combined_reward_skip", decision=decision, reason=reason,
                                     named=len(self.run_units), members=hud.get("chars"), relics_verified=verified)
                    self.r.log.say(f"      L1/L2 奖励估值跳过。{reason}。")
                elif state.get("excluded_characters") or state.get("excluded_options"):
                    excluded = state.get("excluded_characters", {})
                    skipped = state.get("excluded_options", [])
                    self.r.log.event("combined_reward_excluded", decision=decision,
                                     characters=excluded, options=skipped)
                    for reason in sorted(set(excluded.values())):
                        self._report_inputs(f"奖励估值未计入以下角色（{reason}）",
                                            [name for name, why in excluded.items() if why == reason])
                    if decision == "recruit" and skipped:
                        slots = "、".join(str(i + 1) for i in skipped)
                        self.r.log.say(f"      招募第 {slots} 格未核实或已在队，不参与模型比较。")
            if decision in ("mark", "role_mark") and state is not None:
                self.r.log.event("mark_snapshot", decision=decision, opening=key, area=self.area,
                                 elapsed_ms=round((time.perf_counter() - snapshot_started) * 1000, 2),
                                 options=len(options), encounters=len(state.get("encounters", ())),
                                 model_sha256=journey_combined.RELEASE_SHA256, frozen_state=state)
                # Leave room for an in-flight inference batch and the worker callback.
                state = dict(state, _mark_deadline=time.monotonic() + REWARD_DECISION_TIMEOUT
                             - journey_combined.journey_mark.MARK_RESERVE)
            future = policy.nominate_reward(state) if state is not None else None
            saved = self._combined_reward_job = key, future, time.monotonic() + REWARD_DECISION_TIMEOUT
            self._recruit_snapshot = (key, state, saved[2]) if decision == "recruit" else None
            self._reviewed_recruit = None
        _, future, deadline = saved
        if future is None:
            return False, None
        if submit_only:
            return True, None
        expired = time.monotonic() >= deadline
        if not future.done() and not expired:
            self._waiting_combined_reward = True
            self.r.pause(0.15)
            return True, None
        try:
            if isinstance(future, journey_combined.RewardNominations):
                picked, details = future.result_by(deadline)
            elif future.done():
                picked, details = future.result()
            else:
                future.cancel()
                raise journey_combined.RewardTimeout()
            if details.get("mark_budget_limited"):
                self.r.log.say(f"      印记估值保留完整轮次，每项最多 {details['mark_rounds'][-1]['draws']} 组，"
                               f"已覆盖 {details['mark_encounters']} 个战斗场景。")
            return False, (picked, dict(details, opening=key, pending_proposals=False))
        except journey_combined.RewardTimeout as exc:
            self._combined_reward_job = key, None, deadline
            self.r.log.event("combined_reward_skip", decision=decision, reason=str(exc))
            self.r.log.say("      L1/L2 开局估值超时，沿用静态初选。" if decision == "opening"
                           else "      L1/L2 奖励估值超时，使用行程估值或规则。")
            return False, None
        except Exception as exc:
            self._combined_reward_job = key, None, deadline
            self.r.log.event("combined_reward_skip", decision=decision, reason=str(exc))
            self.r.log.say(f"      L1/L2 奖励提名不可用。{exc}。")
            return False, None

    def _resolve_recruit(self, names, offers, preferred, proposal):
        # 同一画面重试点击时沿用已锁定的选择，不重复扩池或因超时换人。
        snapshot = getattr(self, "_recruit_snapshot", None)
        if snapshot is None or snapshot[0] != proposal[1].get("opening"):
            return journey_inputs.resolve_recruit(self, names, offers, preferred, proposal)
        key, state, deadline = snapshot
        cached = getattr(self, "_reviewed_recruit", None)
        if cached is not None and cached[0] == key:
            return cached[1]
        result = journey_inputs.resolve_recruit(self, names, offers, preferred, proposal)
        result = recruit_horizon.refine(self, names, state, result, deadline=deadline)
        self._reviewed_recruit = key, result
        return result

    def _say_reward_pick(self, decision, options, pick, details=None, *, model_pick=None):
        details = details or {}
        labels = {"opening": "开局选人", "recruit": "招募", "mark": "属性印记",
                  "role_mark": "职能印记", "relic": "遗物"}

        def shown(index):
            if isinstance(index, (list, tuple)):
                return "、".join(f"{options[i]}（第 {i + 1} 格）" for i in index)
            if index is None:
                return "无提案"
            name = options[index]
            if decision == "relic":
                name = RL.catalog()["items"].get(name, {}).get("name")
            elif decision == "role_mark":
                name = ROLE_NAMES.get(name, name)
            elif decision == "mark":
                name = CD.ATTR_CN.get(name, name)
            return f"第 {index + 1} 项" + (f" {name}" if name else "")

        line = f"      {labels[decision]}。L1/L2 提名 {shown(details.get('l1l2'))}。"
        same = tuple(pick) == tuple(model_pick) if decision == "opening" and model_pick is not None else pick == model_pick
        if model_pick is not None and not same:
            source = "结合首领对策加权微调" if decision == "opening" else "行程复评改选"
        elif model_pick is not None:
            source = TEAM_SOURCE_CN.get(details.get("source"), "离线模型")
        elif decision == "opening":
            source = "静态初选"
        else:
            source = "行程估值" if details else "规则回退"
        if decision == "opening" and (future := details.get("opening_future")):
            if future["status"] == "complete":
                changed = tuple(future["baseline"]) != tuple(pick)
                source = "后续扩池复评改选" if changed else source
                line += f"复评 {len(future['probes'])} 个后续场景，用时 {future['ms']/1000:.1f} 秒。"
            elif future["status"] == "budget":
                line += "后续扩池估值已到时，保留开局与首领复评。"
        if decision == "recruit" and (horizon := details.get("recruit_horizon_review")):
            if horizon.get("skip") == "timeout":
                line += "长期复评到时，沿用已有判断。"
            elif horizon.get("skip") == "unavailable":
                line += "长期复评不可用，沿用已有判断。"
            elif details.get("recruit_review", {}).get("reason") == "long_term":
                source = "长期复评改选" if not same else "长期复评保留模型提名"
                line += f"比较未来队友和首领接力，用时 {horizon['ms']/1000:.1f} 秒。"
        self.r.log.say(line + f"最终选择 {shown(pick)}（{source}）。")
        return source

    def _clear_opening(self):
        self._opening_preview = None
        if getattr(self, "_pending_opening_rule", None):
            self._cancel_opening_job()

    def _cancel_opening_job(self):
        job = getattr(self, "_combined_reward_job", None)
        if job and job[1] is not None:
            job[1].cancel()
        self._combined_reward_job = None
        self._pending_opening_rule = None

    def _observe_pool(self, img, cards, source):
        book = self.chars
        if not isinstance(book, CH.CharBook) or not cards or not isinstance(img, np.ndarray):
            return
        norm = to_norm(img)
        added = []
        for card in cards:
            if not isinstance(card, CD.Card) or card.fp is None:
                continue
            if CD.pool_five(norm, card, source == "招募") and (name := book.record_five(card)):
                added.append(name)
        if not added:
            return
        self.road_preview = self.boss_preview = None
        self._clear_opening()
        saved = book.save()
        self.r.log.event("pool_five_owned", names=added, source=source, saved=saved)
        self.r.log.say(f"      {source}识别到五星自有角色：{'、'.join(added)}。练度暂估，重新扫描后覆盖。")
        if not saved:
            self.r.log.say(f"      本次持有记录未保存：{book.error}")

    def _read_opening_cards(self, img):
        cards = CD.pick_cards(self.r.book, img)
        self._observe_pool(img, cards, "开局")
        return cards, [self.chars.identify(c.fp, c.role, c.attr)[0] for c in cards]

    def _precompute_opening(self):
        if self.want_retreat:
            self._clear_opening()
        elif self.scout_step >= 2 and self._opening_preview and self.combined_policy and self.advisor is not None:
            guild, cards, names = self._opening_preview
            self._opening_choice(guild, 0, cards, names, submit_only=True)

    def _opening_choice(self, guild, n, cards, names, *, submit_only=False):
        weights = self._tag_weights("normal", None, 1)
        positions = [(c.role, c.attr) for c in cards]
        inputs = dict(names=names, tags=[self.chars.tags(x) for x in names],
                              atks=[self.chars.atk(x) for x in names],
                              funcs=[self.chars.role_as(x) for x in names], aids=[self.chars.aid(x) for x in names],
                              unlisted=[self.chars.owns(x) is False for x in names],
                              positions=[self.chars.pos(x) for x in names],
                              abilities=[self._tag_profile(x, weights) for x in names],
                              road_learned=True,
                              boss_guides=[self._tag_guide(self.counters[b]) for b in self.bosses if b in self.counters])
        # Reuse only the deterministic rule result while waiting on this
        # opening. Read the cards and recheck the job state on every poll.
        pending = getattr(self, "_pending_opening_rule", None)
        context = None
        if all(names) and getattr(self, "combined_policy", None) and self.advisor is not None:
            visible = set(getattr(self.chars, "attrs", ())) | self.chars.owned()
            observer = getattr(self, "relics", None)
            ledger = getattr(observer, "book", None)
            route = (self.area_map.complete, self.area_map.rows) if self.plan and self.area_map else None
            context = (guild, n, self.plan, route,
                       tuple(c.index for c in cards), positions, inputs,
                       tuple(map(type, inputs["abilities"])), self.chars.owned(),
                       getattr(self.chars, "mark_excluded", None), visible, getattr(self, "shop_buy", None),
                       getattr(ledger, "entries", None), getattr(observer, "used", None),
                       getattr(ledger, "points", None), getattr(ledger, "exact", None),
                       self.combined_policy.evidence_key(self.advisor, visible))
        if pending and context is not None and pending[0] == context:
            idx = list(pending[1])
        else:
            if pending:
                self._cancel_opening_job()
            idx = ST.choose_start(positions, **inputs)
        if submit_only:
            waiting, result = self._combined_reward("opening", names, fallback=idx, submit_only=True)
        else:
            waiting, result = self._combined_reward("opening", names, fallback=idx) if all(names) else (False, None)
        if waiting:
            if context is not None and not getattr(self, "_pending_opening_rule", None):
                self._pending_opening_rule = (deepcopy(context), tuple(idx))
            return idx, True, None
        self._pending_opening_rule = None
        self._combined_reward_job = None
        return idx, False, result

    def _on_pick3(self, s: Seen) -> None:
        r = self.r
        key, score, sure = r.book.opening_count(s.img)
        if key is None or sure < 0.3:
            for delay in (0.4, 0.8, 1.2):
                r.pause(delay)
                s = r.look()
                if s.page != "dlg_pick3" or s.res.busy:
                    return
                key, score, sure = r.book.opening_count(s.img)
                if key is not None and sure >= 0.3:
                    break
            else:
                r.log.shot(s.img, "pick3_count_unreadable", png=True)
                raise Halt(f"角色选择页连续四次未能确认已选人数（相似度 {score:.2f}），保留本局")
        n = int(key[-1])
        if n and isinstance(self.chars, CH.CharBook) and self.chars.ids:
            self._observe_pool(s.img, CD.pick_cards(r.book, s.img), "开局")
        if n >= 3:
            self._clear_opening()
            if r.tap(s, BOX["pick3.invite"], "去邀请") != "changed":
                self.seen_pick3 = True
                r.book.opening_dialog_expected = False
                r.wait_leave(s.page)
            return
        guild = GD.canon(self.guild_name)
        root = paths.PROJECT_ROOT
        settings = openings.read(root / "config/settings.json")
        guild_pick = settings.get("guild_picks", {}).get(guild)
        auto = openings.mode(settings) == "auto"
        if (not n and (not auto or isinstance(guild_pick, list))
                and isinstance(self.chars, CH.CharBook) and self.chars.ids):
            self._observe_pool(s.img, CD.pick_cards(r.book, s.img), "开局")
        if (auto or self.scout) and n == 0 and self.pick_auto is None and not self.opening_checked:
            if auto and not isinstance(guild_pick, list) and not self.want_retreat:
                try:
                    cards, names = self._read_opening_cards(s.img)
                    if len(names) >= 3 and all(names) and len(set(names)) == len(names):
                        self._opening_preview = guild, cards, names
                except Exception as exc:
                    r.log.event("opening_preview_skip", reason=str(exc))
            self.opening_map = r.book.opening_preview = True
            self._tap_wait(s, (68, 625, 34, 28), "地图（开局先查看两位首领）")
            return
        self.opening_map = r.book.opening_preview = False
        selection = "auto" if auto or settings.get("opening_mode") == "select" else self.pick
        if not auto and isinstance(guild_pick, list):
            selection = guild_pick
        recommended = not auto and selection == "auto" and bool(guild)
        by_name = selection != "auto" and any(isinstance(x, str) for x in selection)
        if selection == "auto" or by_name:
            if self.pick_auto is None:
                cards, names = self._read_opening_cards(s.img)
                if guild and self.chars.path and all(names) and len(set(names)) == len(names):
                    openings.observe(root, guild, names)
                if recommended:
                    pool = openings.pools(root).get(guild)
                    if pool:
                        selection = openings.defaults(root, {guild: pool}, settings.get("mastery", {})).get(guild, "auto")
                        by_name = selection != "auto"
                shown = lambda i: f"第 {cards[i].index + 1} 格 " + (f"{names[i]}[{cards[i].text}]" if names[i] else cards[i].text)      # noqa: E731
                pick_by = "name" if by_name else "rule"
                if by_name:                          # 设置里写的是名字：在名单上找这几个人
                    idx = [names.index(x) for x in selection if x in names]
                    lost = [x for x in selection if x not in names]
                    if lost or len(set(idx)) < 3:
                        r.log.shot(s.img, "pick3_name_not_found", png=True)
                        raise Halt(f"设置里写的开局人选在名单上没找到：{'、'.join(str(x) for x in lost) or '不够 3 个'}。"
                                   f"名单上认出来的是：{'、'.join(n for n in names if n) or '（一个都没认出来）'}。请检查公会开局设置。")
                    r.log.say("      开局 3 人按" + ("公会推荐" if recommended else "手动设置") + "选：" + "、".join(shown(i) for i in idx))
                else:
                    idx, waiting, result = self._opening_choice(guild, n, cards, names)
                    if waiting:
                        return
                    model_pick = result[0] if result else None
                    details = {}
                    if result is not None:
                        idx, details = journey_inputs.resolve_route_reward(self, "opening", names, result=result)
                        pick_by = "combined"
                    boss_names = list(self.bosses) + [None, None]
                    r.log.say(f"      开局侦察。三区首领 {boss_names[0] or '未确认'}，五区首领 {boss_names[1] or '未确认'}。")
                    decision_source = self._say_reward_pick("opening", names, idx, details, model_pick=model_pick)
                    if result:
                        r.log.event("journey_decision", decision="opening", options=names, pick=idx, method=pick_by,
                                    decision_source=decision_source, bosses=self.bosses, **details)
                if len(idx) < 3:
                    raise Halt("开局名单未认出三个不同的角色，请检查候选卡")
                self.pick_auto = [cards[i].index for i in idx]
                r.log.event("start_pick", cards=[[c.index, c.role, c.attr] for c in cards], names=names, pick=self.pick_auto, by=pick_by, mode="auto" if auto else "select", bosses=list(self.bosses))
                for i in idx:
                    if cards[i].role:
                        self.roster[cards[i].role] = self.roster.get(cards[i].role, 0) + 1
            pick: tuple[int, ...] = tuple(self.pick_auto)
        else:
            pick = self.pick
        self._clear_opening()
        if n >= len(pick):
            raise Halt(f"设置里的开局人选只有 {len(pick)} 个，不够 3 个")
        cells = {c.index: c for c in TM.pick_cells(s.img)}
        want = pick[n]
        if want not in cells:
            raise Halt(f"开局人选里的第 {want + 1} 格在名单上是空的（这个公会的名单只有 {len(cells)} 人）。"
                       f"请改 config/settings.json 里 walk.pick")
        r.tap(s, cells[want].tap_box, f"开局第 {n + 1} 人：名单第 {want + 1} 格", think=True)
        r.pause(self.beat)

    def _take_over(self, s: Seen) -> None:
        """从地图接手进行中的一局（开始前勾了「接着打进行中的一局」才会来）。之后和工具自己开的局一样走：
        区域按地图上的数字、路线从现在站的地方往后排，并补读本局角色和遗物。
        最终首领还是只有勾了「使用门票」才打。"""
        r = self.r
        how = "点了「出发」直接回到了一局的地图" if self.departed else "游戏已经停在一局的地图上"
        self.departed = self.seen_confirm = self.seen_pick3 = True
        self.took_over, self.pass_unsure, self.pass_block = True, True, None
        self.mid_area = True
        if self.passes is not None:                  # 迷宫首页上读到的是这一局扣过以后的数：按出发前的算（留几张门票的规矩才对得上）
            self.passes += 1
        self.fighting = self.arriving = False
        self.pending, self.tb = None, None
        self.road_preview = self.boss_preview = None
        if self.battle_kind == "boss" and self.combined_policy is not None:
            self._prepare_boss_teams()
        self.map_idle = self.arrive_wait = 0
        r.log.shot(s.img, "takeover", png=True)
        r.log.say(f"      {how}：有一局正在进行中。这一次勾了「接着打进行中的一局」，从这里接手——")
        r.log.say("      · 后面和工具自己开的局一样走，凹度档位的规矩也一样：该撤退重开的时候会撤退，这一局就没了；")
        r.log.say("      · 先核对本局角色和遗物，再按当前地图排路线。续打前的分数只按可确认数字估算。")
        r.log.event("takeover", how=how, passes=self.passes)
        self.resume_roster_due = self.team_mode == "role"
        self.relics.note("续打")

    @staticmethod
    def _status_tab_blue(norm, x, y):
        tab = norm[y:y + 15, x:x + 24]
        return tab[:, :, 0].mean() - tab[:, :, 2].mean() > 45

    def _status_roster_units(self, norm):
        found = {}
        for card in CD.status_cards(self.r.book, norm):
            if card.fp is None:
                continue
            name, score = self.chars.identify(card.fp, card.role, card.attr)
            if name is None or score < .94:
                name = self.chars.reference_portrait_name(card.fp, card.attr)
            if name:
                found[name] = (card.attr or self.chars.attrs.get(name),
                               card.role or self.chars.role_as(name) or AB.official_role(name))
        return found

    def _inspect_resume_roster(self, seen, expected):
        r = self.r
        if self._tap_wait(seen, BOX["map.characters"], "打开地图左下角「角色」", timeout=3) == "changed":
            return
        panel = r.observe()
        if panel.page != "dlg_status":
            r.log.event("resume_roster_unread", reason="地图角色入口未打开", page=panel.page)
            return
        panel = self._complete_resume_roster(panel, expected)
        if panel is not None and panel.page == "dlg_status":
            self._tap_wait(panel, RL.STATUS_CLOSE, "返回地图（角色核对完毕）")

    def _complete_resume_roster(self, panel, expected):
        r = self.r
        counts = HUD.read_status_counts(r.book, to_norm(panel.img))
        self._merge_hud({k: v for k, v in counts.items() if self.hud.get(k) is None})
        # 角色与全部属性两项都应高亮，否则会漏掉当前属性筛选之外的人。
        for x, y, box, label in ((108, 108, (170, 102, 120, 29), "角色"),
                                 (81, 169, (102, 167, 73, 28), "全部属性")):
            if self._status_tab_blue(to_norm(panel.img), x, y):
                continue
            if r.tap(panel, box, f"查看{label}") == "changed":
                return None
            for _ in range(3):
                r.pause(.35)
                panel = r.observe()
                if panel.page != "dlg_status":
                    return panel
                if self._status_tab_blue(to_norm(panel.img), x, y):
                    break
            else:
                r.log.event("resume_roster_unread", reason=f"{label}未打开")
                return panel
        found, previous, unchanged = {}, None, 0
        for page_no in range(12):
            r.log.shot(panel.img, "resume_roster", png=True)
            norm = to_norm(panel.img)
            viewport = norm[210:570:4, 76:1190:4]
            unchanged = (unchanged + 1 if previous is not None
                         and cv2.absdiff(viewport, previous).mean() < 1.0 else 0)
            previous = viewport
            found.update(self._status_roster_units(norm))
            if (expected is not None and len(found) >= expected) or unchanged >= 2 or page_no == 11:
                break
            if r.swipe(panel, (770, 491), (770, 264), "向下核对本局角色", duration=.45) == "changed":
                return None
            r.pause(.55)
            panel = r.observe()
            if panel.page != "dlg_status":
                return panel
        if expected is None or len(found.keys() | self.run_units.keys()) <= expected:
            self.run_units.update(found)
        complete = expected is not None and len(found) == len(self.run_units) == expected
        self.unknown_joins = 0 if complete else max(1, (expected or 0) - len(self.run_units))
        count = f"{len(self.run_units)}/{expected} 人" if expected is not None else f"{len(self.run_units)} 人，地图人数待确认"
        r.log.event("resume_roster", names=sorted(found), expected=expected, complete=complete)
        r.log.say(f"      续打角色池：确认 {count}。" + ("" if complete else "进编队后继续核对。"))
        return panel

    def _recover_map_glow(self, s: Seen) -> None:
        """有限次往返找亮格，找到后让主循环按当前画面继续。"""
        r = self.r
        r.log.say("      地图上暂时没看到能走的格子，拖动地图找回人物所在的位置。")
        for delta, direction in ((500, "右"), (-500, "左")):
            for _ in range(6):
                result = r.swipe(s, (640, 400), (640 + delta, 400), f"向{direction}拖地图，找发光格子",
                                 duration=0.8, hold_end=0.3)
                if result != "tapped":               # 页面变化或手动操作：重新观察
                    return
                r.pause(0.4)
                s = r.look()
                if s.page != "map":
                    return
                if TL.reachable(TL.find_tiles(r.book, s.img)):
                    r.log.say("      找回发光格子，继续走。")
                    return
        r.log.shot(s.img, "map_no_glow", png=True)
        raise PageStall("地图往返找过以后，仍然没看到发光（能走）的格子")

    def _request_retreat(self, s, box, label):
        if self._refund_pending:
            raise Halt("仍在等待退票确认，不重复申请撤退")
        self._retreat_request = None
        if not self.want_retreat or not self.why_retreat or self.ended:
            raise Halt("撤退条件不完整，保留本局")
        if self._tap_wait(s, box, label) == "tapped":
            self._retreat_request = (self.why_retreat, self.area, len(self.moves), self.attempt)

    def _confirm_retreat(self, s):
        r = self.r
        if self.ended:
            r.wait_leave(s.page)
            return
        self._sync_hands(s.page)
        self._sync_goal()
        # 败退时先选无报酬撤退，下一层才是退票确认。两层页面名相同，不能等页面名改变。
        polls = iter((0.3,) * 20 if self._refund_pending else (0.5, 1.0))
        waited = 0.0
        # 顶层系统提示单独计时，最多额外等 9 秒，剥离后仍要有机会看见底层。
        delay, overlay_polls = 0, 0
        while delay is not None:
            if delay:
                r.pause(delay)
                waited += delay
                s = r.look()
                self._sync_hands(s.page)
            if not self._matching_retreat():
                r.log.event("retreat_blocked", reason="no_matching_request")
                raise Halt("撤退弹窗与当前行程的撤退请求不匹配，未确认，保留本局")
            if s.page == "dlg_daychange":
                self._on_daychange(s)
                return
            bar = getattr(s.res, "bar_y", None)
            unknown = s.page == "unknown" and bar is not None
            if not unknown and s.page != "dlg_end":
                raise Halt("退票确认期间页面变化，停止点击")
            if s.res.busy:
                delay = next(polls, None)
                continue
            box = None
            layout = None if unknown else refund_layout(r.book, s.img)
            if layout and not ui_goal.template_safe(s, layout):
                r.log.shot(s.img, "end_refund_conflict", png=True)
                raise Halt("撤退模板与当前弹窗文字冲突，未确认，保留本局")
            if not layout:
                semantic = ui_goal.semantic_refund_layout(s.img, bar)
                if semantic:
                    layout, box = semantic
                elif unknown and self.afk is not None and self.afk.on:
                    peeled = self.afk.try_fix(s, round(waited, 2))
                    if self.afk.recovering:
                        self._begin_rejoin()
                        return
                    if peeled:
                        waited = 0
                    overlay_polls += 1
                    delay = 0.3 if overlay_polls <= 30 else None
                    continue
            if layout == "confirm" or (layout == "choose" and not self._refund_pending):
                break
            delay = next(polls, None)
        else:
            r.log.shot(s.img, "end_without_refund", png=True)
            raise Halt("撤退按钮或退票提示不完整，未确认，保留本局")
        if self._stall_retreat is not None:
            self._check_stall_restart(self._stall_retreat)
        if self._lineup_retreat is not None:
            self._check_lineup_restart(self._lineup_retreat)
        s.refund_action = layout, box
        if layout == "choose":
            result = r.tap(s, box or BOX["end3.retreat"], "撤退（无报酬，退回通行证）")
            if result == "changed":
                return  # Runner 已取消触摸，回主循环识别新顶层
            if result != "tapped":
                raise Halt("撤退选择未完成，停止点击")
            self._refund_pending = True
            self._sync_goal()
            return
        result = r.tap(s, box or BOX["end.ok"], "确认（撤退，退回通行证）")
        if result == "changed":
            return
        if result != "tapped":
            raise Halt("退票确认未完成，停止点击")
        self._retreat_request = None
        self._refund_pending = False
        if not r.wait_leave(s.page):
            raise Halt("已点退票确认但弹窗未消失，不重复点击，请核实当前进度")
        self.ended = True

    def _on_map(self, s: Seen) -> None:
        r = self.r
        if not self.seen_confirm:
            if not self.resume:
                raise Halt("点了出发就直接到了地图，说明有一局正在进行中。这一次没有勾「接着打进行中的一局」，所以不动它，停下"
                           "（想让工具从这里接着打：开始前勾上那一项；命令行是加 --resume）")
            self._take_over(s)
            return                                   # 回主循环重新看一眼地图，照常往下走
        if self.ended:
            r.wait_leave(s.page, 20.0 * self.patience)
            return
        if self.opening_map:
            if not self.want_retreat and self.scout_step < 2 and self._scout_bosses(s):
                return
            survey_opening = self.survey and not self.opening_route_checked and not self.want_retreat
            if survey_opening:
                self.area = 1
            self._precompute_opening()
            if survey_opening:
                self.opening_route_checked = True
                survey = Survey(r, self.area, self.edge_thr)
                rc = survey.opening_starts(s.img)
                if rc:
                    self._do_survey(s, rc, survey)
                    self._precompute_opening()
                    return
                r.log.say("      选人地图上的路线尚未点亮，邀请后再确认路线。")
            if self.want_retreat:
                self._request_retreat(s, BOX["map.retreat"], f"撤退（无报酬）——{self.why_retreat}")
            else:
                self.opening_checked = True
                self._tap_wait(s, (622, 387, 30, 22), "点击当前起点，返回角色选择")
            return
        if not self.seen_pick3:
            r.wait_leave(s.page, 4.0 * self.patience)
            return
        if self.resume_roster_due and not self.arriving and not self.fighting:
            self.resume_roster_due = False
            self._inspect_resume_roster(s, self._read_hud(s.img))
            return
        if self.relics.sync_due and not self.arriving and not self.fighting:
            self.relics.sync_due = False
            if self.relics.inspect_inventory(r, s):
                return
        if self.arriving:
            # 确认移动后，人物走过去的那一两秒里地图还露着，目的地那格也还亮着：这时候什么都不点，等这一格的内容弹出来
            self.arrive_wait += 1
            if self.arrive_wait <= 4:
                r.wait_leave(s.page, 3.0 * self.patience)
                return
            r.log.say("      走到格子上以后一直没弹出内容，按“这一格已经处理完”继续。")
            r.log.event("arrive_timeout", moves=len(self.moves))
            self.arriving = False
        tiles = TL.find_tiles(r.book, s.img)
        rc = TL.reachable(tiles)
        area = TL.area_number(r.book, s.img)
        r.log.event("tiles", area=area, reachable=[[t.x, t.ly, t.label, t.color] for t in rc], total=len(tiles))
        if area and area != self.area and rc:        # 进了新的区域：路线要重新排
            self.area, self.col, self.cur_ly, self.area_map, self.plan = area, 0, None, None, None
        if rc:                                       # 有发光的格子 = 这一格的内容处理完了，数字是稳定的
            self.map_idle = 0
            chars_now = self._read_hud(s.img)
            if self.ev_before is not None:
                self._after_event()
        if self.scout and self.scout_step < 2 and rc and area and not self.want_retreat and self.team_mode == "role":
            if self.took_over or (area == 1 and not self.moves):
                if area > 3 and self.scout_step == 0:
                    self.scout_step = 1  # 区域 3 已经过了，只补最终首领
                if self._scout_bosses(s):
                    return
        if rc and any(t.label == "boss" for t in rc) and not self.want_retreat and self.area not in (3, 5):
            r.log.event("boss_area_unconfirmed", area=self.area, read=area)
            r.pause(self.beat)
            return
        if rc and any(t.label == "boss" for t in rc) and not self.want_retreat and not self._boss_ok():
            if self.area == 5 and self.final_stop:           # 最终首领跟前：没勾门票就停下；勾了看分数——够了打，不够撤退重打
                self.at_final = True
                r.log.shot(s.img, "before_final_boss", png=True)
                if self.final_score is None:
                    self._say_final_score()
                self._final_gate()
            if not self._boss_ok():
                self.want_retreat, self.why_retreat = True, self.why_retreat if self.settled == "redo" else self._boss_stop_reason()
                self.at_final = self.area == 5
                r.log.say(f"      {self.why_retreat}，到这里撤退。")
                if self.at_final and not self.settled:
                    r.log.shot(s.img, "before_final_boss", png=True)
                    self._say_final_score()
        if not self.want_retreat and self.steps > 0 and len(self.moves) >= self.steps:
            self.want_retreat, self.why_retreat = True, f"已经走满 {self.steps} 格"
        if self.survey and self.area_map is None and rc and area and area != self.visible_route_area and not self.want_retreat:
            self._do_survey(s, rc)
            if self.steps == 0 and self.area_map is not None and not self.want_retreat:
                self.want_retreat, self.why_retreat = True, "只看全图，不走"
            return                                   # 地图拖回来了，回主循环重新看一眼再走
        if not self.want_retreat and self.steps == 0:
            self.want_retreat, self.why_retreat = True, "只看全图，不走"
        if self.want_retreat:
            if rc or self.map_idle >= 2:             # 有发光的格子 = 这一格的内容已经处理完了
                self._request_retreat(s, BOX["map.retreat"], f"撤退（无报酬）——{self.why_retreat}")
                self.map_idle = 0
            else:
                self.map_idle += 1
                r.wait_leave(s.page, 3.0 * self.patience)
            return
        if not rc:                                   # 格子内容还没弹出来 / 镜头还在动：等一等
            self.map_idle += 1
            if self.map_idle > 2:
                self.map_idle = 0
                self._recover_map_glow(s)
            elif r.wait_leave(s.page, 3.0 * self.patience):
                self.map_idle = 0
            return
        t = self._choose_tile(rc, TL.columns(tiles))
        if t is None:
            return
        names = "、".join(f"{x.row_name}:{LABEL_NAMES[x.label]}" for x in rc)
        r.log.say(f"      能走的格子有 {len(rc)} 个（{names}）"
                  + (f"；按路线走{t.row_name}边，后面是 {self._plan_text(self.plan)}" if self.plan and self.plan.path else ""))
        self.pending = t
        if t.label == "normal" and self.team_mode == "role":
            self._start_road_preview(chars_now)
        self._tap_wait(s, t.tap_box, f"第 {len(self.moves) + 1} 格：{t.row_name}边那格（{LABEL_NAMES[t.label]}）", think=True, timeout=6.0)

    def _scout_bosses(self, s: Seen) -> bool:
        """从地图点进度条查看首领；返回 True 时，回主循环重新观察页面。"""
        r = self.r
        key, box = f"map_boss{self.scout_step + 1}", BOX[f"map.boss{self.scout_step + 1}"]
        which = "区域 3 首领" if self.scout_step == 0 else "最终首领"
        if self.scout_wait:                          # 上一下点了图标，结果还在地图上：没点开
            self.scout_miss += 1
            self.scout_wait = False
        if key not in r.book.marks or not r.book.has_mark(s.img, key) or self.scout_miss >= 2:
            if (self.took_over or self.opening_map) and self.scout_step == 0:
                r.log.say("      没能查看区域 3 首领，继续看最终首领。")
                r.log.event("scout_skip", step=0, miss=self.scout_miss)
                self.scout_step, self.scout_miss = 1, 0
                return True
            r.log.say(f"      进度条上没找到{which}的图标（或者点了两次都没打开）：这一局不看首领了，照常走。")
            r.log.event("scout_skip", step=self.scout_step, miss=self.scout_miss)
            self.scout_step = 2
            self._after_scout()
            return False
        self.scout_wait = True
        self._tap_wait(s, box, f"进度条上的 BOSS 图标（看这一局的{which}是谁）", timeout=4.0)
        return True

    def _on_monster(self, s: Seen) -> None:
        """「魔物详情」：开局看首领时读一下名字，然后关掉。"""
        r = self.r
        if self.scout_wait and self.scout_step < 2:
            got = EN.read_monster(r.book, s.img, self.counters)
            which = "区域 3 首领" if self.scout_step == 0 else "最终首领"
            self.bosses[self.scout_step] = got["name"]
            if not hasattr(self, "scout_learning"):
                self.scout_learning = {}
            self.scout_learning[self.scout_step] = EN.learning_name(got)
            if got["name"]:
                r.log.say(f"      这一局的{which}：{got['name']}。对策参考：{(self.counters.get(got['name']) or {}).get('guide', '')}")
            else:
                r.log.shot(s.img, "boss_unknown", png=True)
                r.log.say(f"      这一局的{which}没认出来（读到的字：{got['text'] or '没读出来'}），画面已存下来。")
            r.log.event("scout", which="mid" if self.scout_step == 0 else "final", name=got["name"], how=got["how"], text=got["text"])
            self.scout_wait, self.scout_miss = False, 0
            self.scout_step += 1
            if self.scout_step >= 2:
                self._after_scout()
        self._tap_wait(s, BOX["monster.close"], "关闭（魔物详情）")

    def _after_scout(self) -> None:
        """两个首领看完了：要重开的重开；不重开就记下它们要什么，招募时对应着拿。"""
        r = self.r
        why = TR.boss_verdict(self.bosses, self.reroll["boss_want"] if self.tier.reroll else [], self.boss_avoid)
        if why and not self.took_over:  # 中途补情报用于后续编队，不用开局筛选条件重开
            self.want_retreat, self.restart = True, True
            self._clear_opening()
            self.why_retreat = why
            r.log.say(f"      {self.why_retreat}：撤退重开。")
            r.log.event("scout_restart", bosses=list(self.bosses))
            return
        roles: list[str] = []
        tags: list[str] = []
        for b in self.bosses:
            tw = self.counters.get(b or "") or {}
            for x in list(tw.get("always") or []) + list(tw.get("need") or []):
                if x in ST.GUARD and x not in roles:
                    roles.append(x)
            for x in tw.get("want") or []:
                if x not in tags:
                    tags.append(x)
        self.boss_wants = {"roles": roles, "tags": tags}
        if roles or tags:
            r.log.say("      首领对策资料建议补充："
                      + "、".join([("有奶的人（不一定是纯治疗）" if x == "heal" else ST.ROLE_CN_S.get(x, x)) for x in roles]
                                  + [ST.TAG_CN.get(x, x) for x in tags]) + "。")
        r.log.event("scout_done", bosses=list(self.bosses), wants=self.boss_wants)

    def _on_move(self, s: Seen) -> None:
        r = self.r
        key, score, sure = r.book.classify(s.img, MOVE_KEYS)
        if key is None or sure < 0.25:
            for delay in (0.4, 0.8, 1.2):
                r.pause(delay)
                s = r.look()
                if s.page != "dlg_move" or s.res.busy:
                    return
                key, score, sure = r.book.classify(s.img, MOVE_KEYS)
                if key is not None and sure >= 0.25:
                    break
            else:
                r.log.shot(s.img, "move_type_unreadable", png=True)
                raise PageStall(f"移动目标连续四次未读清（相似度 {score:.2f}，把握 {sure:.2f}）")
        kind = key[5:]
        r.log.say(f"      这一格是：{MOVE_NAMES[kind]}")
        r.log.event("move_type", kind=kind, score=round(score, 3), sure=round(sure, 3))
        if kind == "boss" and self.area not in (3, 5):
            self._tap_wait(s, BOX["move.cancel"], "取消移动，回地图核对首领区域")
            return
        if kind == "boss" and not self._boss_ok() and self.area == 5 and self.final_stop and not self.settled:
            self.at_final = True                     # 地图上没认出下一格是首领、到了确认框才知道：在这里按分数定
            if self.final_score is None:
                self._say_final_score()
            if self.settle_spend and self.settle_score > 0 and (self.final_score is None or self.final_score < self.settle_score):
                self._tap_wait(s, BOX["move.cancel"], "取消移动，回地图复读终局分数")
                self._final_gate()
                if self.settled == "redo":
                    self.want_retreat = True
                return
            self._final_gate()
        if kind == "boss" and not self._boss_ok():
            self.want_retreat, self.why_retreat = True, self.why_retreat if self.settled == "redo" else self._boss_stop_reason()
            if self.area == 5 and not self.at_final:
                r.log.shot(s.img, "before_final_boss", png=True)
            self.at_final = self.area == 5
            if self.at_final and self.final_score is None:
                self._say_final_score()
            self._tap_wait(s, BOX["move.cancel"], "取消（这个首领不打）")
            return
        if r.tap(s, BOX["move.ok"], f"确认（移动到{MOVE_NAMES[kind]}）") != "changed":
            # 等主循环确认已离开弹窗。wait_leave 可能只看到了过渡帧。
            self._moving = kind, self.hands_seen
            # Keep both map and confirmation touches clear of the CPU-heavy planner.
            if kind == "boss" and self.team_mode == "role":
                self._start_boss_preview(self._map_counts.get("chars"))
            r.wait_leave(s.page)

    def _enter_tile(self, kind: str) -> None:
        # 斗技场选择后可能短暂闪回地图，只有实际进入下一格才清除事件来源。
        self.arena_event = False
        self._resume_battle = False
        self.moves.append(kind)
        if kind != "normal":
            self.road_preview = None
        if kind == "event":                      # 事件完了以后回到地图，拿前后的数字算这个事件给了多少
            self.ev_before, self.ev_area = dict(self._map_counts), self.area
            self.slot_bets, self.bet_watch = 0, 0
        self._map_counts = {}
        self.attempt, self.boss_extra = 0, 0
        self._mzq_paused = False
        self.mzq_relay_required = False
        self.enemy, self.tweak, self.enemy_done, self.enemy_tries = None, None, False, 0
        self.enemy_stage, self.enemy_levels, self.enemy_max_hp = None, (), None
        self.learning_enemy = None
        self.road_lineup = None
        self.road_enemy_count = None
        self.team_guard_tweak = None
        self.weak = None
        self.eff_tank = False
        self.lost_how = None
        self.tries, self.hp_log = [], []
        self.tag_attempts.clear()
        self.tag_result = None
        if kind == "boss":
            self._prepare_boss_teams(first=self.area == 3 and not self.took_over and "boss" not in self.moves[:-1])
        else:
            self.first_boss_setup = False
            self.boss_preview = None
            self._reset_joint_boss()
            self.boss_ready_tabs.clear()
            self.retry_clear_tabs = []
            self.retry_clear_steps = 0
        self.targets = None
        self.recruit_team = []
        self.recruit_win = False
        self.battle_kind = kind if kind in ("normal", "extreme", "boss") else "extreme"   # 事件里的战斗按极难对待
        self.col += 1
        self.cur_ly = self.pending.ly if self.pending is not None else None
        if self.area_map is not None and self.cur_ly is not None and kind in ("normal", "extreme"):
            self.area_map.set_tile(self.col, self.cur_ly, kind, True)
        self.pending = None

    def _team_settling(self, tv: TM.TeamView) -> bool:
        """刚点了名单里的一格：成员栏要多一个人、那一格要盖上对勾，画面才算跟上。没跟上就再等等，免得把人点下场。

        只盯刚点的那一格，不要求整张名单的对勾数等于成员数——角色多了以后名单一屏放不下，上场的人不一定都看得见。
        """
        if self.team_expect is None:
            return False
        want, cx, cy = self.team_expect
        ok = tv.members >= want and any(c.selected and abs(c.cx - cx) <= 12 and abs(c.cy - cy) <= 12 for c in tv.cells)
        if not ok and self.team_retry < 6:
            self.team_retry += 1
            self.r.pause(0.4 * self.patience)
            return True
        self.team_expect, self.team_retry = None, 0
        return False

    def _on_boss_team(self, s: Seen, tv: TM.TeamView) -> None:
        """首领战的队伍编组：三个页签，右下角的按钮依次是「队伍2」「队伍3」「战斗开始」。要编几队由 _boss_teams 定，其余留空。"""
        r = self.r
        want = self._boss_teams()
        r.log.event("team_boss", tab=tv.tab, want=want, members=tv.members, empty=tv.empty_slots, listed=len(tv.cells),
                    free=[c.index for c in tv.free])
        fill = tv.tab <= want
        if fill:
            if self._team_settling(tv):
                return
            if tv.empty_slots > 0 and tv.free:
                c = tv.free[0]
                if r.tap(s, c.tap_box, f"队伍 {tv.tab} 上场：名单第 {c.index + 1} 格（成员栏还空 {tv.empty_slots} 个）") != "changed":
                    self.team_changed = True
                    self.team_expect = (tv.members + 1, c.cx, c.cy)
                r.pause(self.beat)
                return
            if tv.tab == 1 and tv.members == 0:
                raise Halt("首领战的队伍编组里一个能上场的角色都没有" + self._no_cards_why(s))
            if tv.members > 0 and self.team_changed and not self.equip_done and self.auto_equip:
                self._tap_wait(s, BOX["team.equip"], f"特别装备（队伍 {tv.tab} 换过人，自动装备一次）")
                return
        self.team_expect, self.team_retry = None, 0
        note = f"{tv.members} 人" if fill and tv.members else "留空"
        self._faces(s, boss_tab=tv.tab)
        self._advance_boss_team(s, tv.tab, note)

    def _advance_boss_team(self, s: Seen, tab: int, note: str) -> None:
        """Use the lower-right button sequence confirmed in the live BOSS run."""
        r = self.r
        if self.combined_policy is not None and not set(range(1, min(tab, self._boss_teams() + 1))) <= self.boss_ready_tabs:
            self._retry_model_scan("首领前序队伍未核对", relay=True)
            return
        if (self.first_boss_setup or self.joint_boss_scan is not None or self.combined_policy is not None) and tab <= self._boss_teams():
            self.boss_ready_tabs.add(tab)
        if tab < 3:
            if r.tap(s, BOX["team.start"], f"队伍{tab + 1}（队伍 {tab}：{note}）") != "changed":
                self.team_changed = self.equip_done = self.auto_done = False
            r.pause(self.beat + 0.3 * self.patience)
        elif r.tap(s, BOX["team.start"], f"战斗开始（首领战，队伍 3：{note}）") != "changed":
            self.fighting = True
            r.wait_leave(s.page)

    def _route_first_boss_tab(self, s: Seen) -> bool:
        """Visit unused tabs only to reach Start, after all required teams are ready."""
        if (not self.first_boss_setup and self.joint_boss_scan is None) or self.retry_clear_tabs:
            return False
        tab = self._read_boss_tab(s)
        if not tab:
            return True
        wanted = self._boss_teams()
        missing = next((row for row in range(1, wanted + 1) if row not in self.boss_ready_tabs), None)
        if missing is not None and tab != missing:
            self._select_boss_tab(s, missing, f"切到待编队伍 {missing}")
            self.r.pause(self.beat)
            return True
        if tab > wanted or missing is None:
            self._advance_boss_team(s, tab, "经过空队页签" if tab > wanted else "已编组")
            return True
        return False

    def _find_guild(self, s: Seen) -> NBox | None:
        """公会选择页上要选的那个公会的「选择」按钮在哪。先用名字的模板（只有慈乐之音有），没有模板或者没对上就让文字识别在那一排名字里找
        （名字在卡片下半截、按钮上面；王宫骑士团的名字是两行；按公会的关键字认，见 guilds.py）。按钮整个露在画面里才算找到。"""
        r = self.r
        if self.guild_mark and self.guild_mark in r.book.marks:
            score, mbox = r.book.find_mark(s.img, self.guild_mark)
            if score >= float(r.book.marks[self.guild_mark].get("thr", 0.8)):
                return guild_button(mbox)
        if ocr.available():
            for text, box, sc in ocr.read_items(to_norm(s.img)):
                cx, cy = box[0] + box[2] / 2.0, box[1] + box[3] / 2.0
                if sc >= 0.5 and 425 <= cy <= 520 and 110 <= cx <= 1170 and GD.matches(self.guild_name, text):
                    return (cx - 70.0, 550.0, 140.0, 42.0)      # 「选择」在名字正下方，高度是固定的（真机截图上按钮中心 y≈845 → 563）
        return None

    def _sync_hands(self, page: str = "") -> None:
        """你动过模拟器（我停手让过）以后：我记着的“这一页做到哪一步了”不一定还对得上画面——清掉，照现在的画面重新来。

        2026-11-25 有用户：切窗口时点到了模拟器，我让了 12 秒，接着还按原来排到一半的编队计划走，
        一看成员栏是空的，就报“队伍编组里一个能上场的角色都没有”停了。现在让过手以后编队从头来（重新看名单、重新排）。"""
        h = getattr(self.r, "hands", None)
        # 两种都算“画面被你动过”：你自己点了模拟器、我让过手；有个画面我认不出来、请你手动点过去的（runner.hand_asks）
        n = len(getattr(h, "waits", None) or ()) + len(getattr(self.r, "hand_asks", None) or ())
        if n == self.hands_seen:
            return
        self.hands_seen = n
        if self.want_retreat and not self.ended:
            self._retreat_request = None
            self.want_retreat = self.restart = False
            raise Halt("手动操作后撤退条件可能已改变，取消自动撤退，保留本局")
        redo = []
        if page in ("dlg_team", "battle_ready") and (
                self.joint_boss_scan is not None or self.mzq_relay_required and self.battle_kind == "boss"):
            self._joint_boss_fallback("manual_input")
            if page == "battle_ready":
                self.enemy_done = False
            redo.append("重新确认首领队伍占用")
        elif page in ("dlg_team", "battle_ready") and self.battle_kind == "boss" and self.combined_policy is not None:
            self.boss_preview = None
            self._prepare_boss_teams()
            redo.append("重新核对首领编队")
        elif page == "dlg_team" and self.first_boss_setup:
            self._prepare_boss_teams()
            redo.append("重新确认首领队伍占用")
        if self.tb is not None:
            if (offline := self.tb.get("combined")) and offline[2] is not None:
                offline[2].cancel()
            self.tb = None
            redo.append("队伍从头排")
        self.team_expect, self.team_retry, self.team_empty = None, 0, 0
        if self.shop is not None:                            # 商店本来就是每一步都重新看货架；只把“拖到哪了”这些忘掉
            self.shop.update(bottom=False, drag_from=None, said=False, blur=0)
            redo.append("商店的货架重新看")
        self.guild_view = None
        self.r.log.say("      你动过画面，我记着的进度不一定还对得上——" + ("、".join(redo) if redo else "照现在的画面接着来") + "。")
        self.r.log.event("hands_resync", redo=redo)

    def _fix_sort(self, s: Seen) -> bool:
        """队伍编组右上角的排序不是「等级」：点开「分类」把它换回来。动了手返回 True（外面重新看画面）。

        工具找名单里的卡片，靠的是每张卡左上角的“等级”两个字。排序选了别的（战力、★数、攻击力……十几种），那里写的可能就不是这两个字了，
        一张卡都找不到（2026-11-26 玩家排查包：排序是「战力」，报“队伍编组里一个能上场的角色都没有”停了）。
        用户定的：不去认别的写法，**只要不是等级就一律换回「等级」**（21:30；有的排序——比如「编组顺序」——卡片上还是“等级”，也一样换，不分情况）。"""
        r = self.r
        state, box, lv = TM.sort_state(r.book, s.img)
        if state != "other" or box is None:
            return False
        if self.sort_tries >= 2:
            r.log.shot(s.img, "sort_stuck", png=True)
            raise Halt("队伍编组右上角的排序不是「等级」，我点开改了 2 次都没改过来——请手动把它改成「等级」再开始")
        self.sort_tries += 1
        r.log.shot(s.img, "sort_not_level", png=True)
        r.log.say("      队伍编组右上角的排序不是「等级」（我认卡片靠的是卡片左上角的“等级”两个字）：点开排序，改回「等级」。")
        r.log.event("sort_fix", what="open", n=self.sort_tries, lv=round(lv, 3))
        if r.tap(s, box, "排序（点开「分类」，把显示顺序改回「等级」）") != "changed":
            r.wait_leave(s.page, 4.0 * self.patience + 2.0)
        return True

    def _on_sort(self, s: Seen) -> None:
        """「分类」对话框（队伍编组右上角的排序按钮点开的）：选“显示顺序”里的「等级」，点「确认」。
        「等级」不在老地方（列表被拖过、版面变了）就不乱点：点「取消」，停下交给你。上面“排序方式”那两个选项不碰。"""
        r = self.r
        if not r.book.has_mark(s.img, "sort_opt_lv") or self.sort_taps >= 3:
            r.log.shot(s.img, "sort_unsure", png=True)
            why = "点了 3 次「等级」都没选上" if self.sort_taps >= 3 else "没在老地方看到“等级”这个选项"
            r.log.event("sort_fix", what="give_up", why=why)
            self._tap_wait(s, BOX["sort.cancel"], f"取消（「分类」里{why}，不乱点）")
            raise Halt(f"想把队伍编组的排序改回「等级」，可是「分类」里{why}——请手动把排序改成「等级」再开始")
        if not TM.sort_lv_selected(s.img):
            self.sort_taps += 1
            r.tap(s, BOX["sort.lv"], "等级（显示顺序）")
            r.pause(0.4 * self.patience + self.beat)
            return
        self.sort_taps = 0
        if self._tap_wait(s, BOX["sort.ok"], "确认（按等级排序）") != "changed":
            if self.joint_boss_scan is not None:
                self._joint_boss_fallback("sort_changed")
            self.tb = None                           # 名单的顺序变了：编队从头看、从头排
            self.team_expect, self.team_retry, self.team_empty = None, 0, 0
            r.log.event("sort_fix", what="done")

    def _no_cards_why(self, s: Seen) -> str:
        """名单里一张卡都没认出来，可画面上明明有头像：多半是卡片左上角写的不是“等级”（右上角的排序选了别的）。停下时把这句带上。"""
        try:
            if TM.list_has_faces(s.img) and not TM.card_labels(self.r.book, s.img):
                return "（名单里有头像，可是卡片左上角写的不是“等级”——请把队伍编组右上角的排序改成「等级」再开始）"
        except Exception:  # noqa: BLE001 —— 说不出原因不影响停下
            pass
        return ""

    def _team_empty_again(self, s: Seen) -> bool:
        """队伍里一个人都没有、名单里也没挑出人来。可能只是这一眼没看清（名单还在动、刚有东西盖着）：先重新看两遍，一直这样才停。
        返回 True = 这一次先不停，重新看。"""
        self.team_empty += 1
        if self.team_empty > 2:
            self.r.log.shot(s.img, "team_empty", png=True)
            return False
        self.r.log.say(f"      队伍里还没有人，名单里也没挑出能上场的，等一下重新看名单（第 {self.team_empty} 次）。")
        self.tb = None
        self.team_expect, self.team_retry = None, 0
        self.r.pause(0.8 * self.patience + self.beat)
        return True

    def _on_relic_effect(self, s: Seen) -> None:
        """「迷宫遗物效果」：手里某件遗物生效、送了东西。只是告诉一声——记一笔，点「关闭」。

        2026-11-26 真机（用拉比林斯开局）：开局三人加入以后弹“凭借拉比林斯之主的效果，获得了以下道具。 噬魂手斧 × 1”。
        以前不认识这个对话框，等 20 秒就停，所以拉比林斯一直用不了。版面和「出发奖励」是同一个大对话框，「关闭」在同一个位置。
        送的遗物是哪个系列这里不读（和出发奖励里送的遗物一样，不算进自己记的系列等级）；别的遗物生效时弹的也是这个标题，一样处理。"""
        r = self.r
        if time.time() - self.effect_said > 8.0:             # 同一个对话框只记一次（点了没反应再来一遍时不重复记）
            self.effect_said = time.time()
            what = ""
            if ocr.available():
                rows = [(b[1], b[0], t) for t, b, sc in ocr.read_items(to_norm(s.img))
                        if sc >= 0.5 and 330 <= b[0] + b[2] / 2 <= 950 and 90 <= b[1] + b[3] / 2 <= 560]
                what = " ".join(t for _y, _x, t in sorted(rows))
            r.log.say("      迷宫遗物效果" + (f"：{what}" if what else "（有遗物生效，送了东西）"))
            r.log.event("relic_effect", text=what)
            self.relics.note("遗物效果", text=what)
        self._tap_wait(s, BOX["depart_reward.close"], "关闭（迷宫遗物效果）")

    def _guild_names_seen(self, s: Seen) -> dict[str, float]:
        """公会选择页上这一屏读得到哪几个公会的名字、各在哪（名字中心的 x，1280 宽的坐标）。"""
        out: dict[str, float] = {}
        for text, box, sc in ocr.read_items(to_norm(s.img)):
            if sc < 0.5 or not 425 <= box[1] + box[3] / 2.0 <= 520:
                continue
            name = self.guild_name if GD.matches(self.guild_name, text) else next((n for n in GD.NAMES if GD.matches(n, text)), None)
            if name:
                out.setdefault(name, box[0] + box[2] / 2.0)
        return out

    @staticmethod
    def _same_guild_view(a: dict[str, float], b: dict[str, float]) -> bool:
        """两次读到的是不是同一屏：公会一样、位置也没挪（差 30 像素以内都算没挪——读字给的位置每次会差一两个像素）。"""
        return set(a) == set(b) and all(abs(a[k] - b[k]) <= 30.0 for k in a)

    def _on_guild_select(self, s: Seen) -> None:
        r = self.r
        btn = self._find_guild(s)
        if btn is not None:
            self.guild_swipes = self.guild_nudges = self.guild_turns = self.guild_blank = 0
            self.guild_dir, self.guild_view = -1, None
            self._tap_wait(s, btn, f"{self.guild_name} 的「选择」")
            return
        if not ocr.available():
            r.log.shot(s.img, "guild_not_found", png=True)
            raise Halt(f"公会选择页上这一屏没看到「{self.guild_name}」，这台机器又没有读字的组件，没法拖着找。请先把它滑到看得见的位置（慈乐之音以外的公会都要靠读字来认）")
        view = self._guild_names_seen(s)
        if not view:
            # 一个公会的名字都没读出来：可能是刚拖完画面还在动，多看两眼；一直读不出来就别瞎拖了，说清楚
            self.guild_blank += 1
            if self.guild_blank <= 3:
                r.pause(0.6 * self.patience + self.beat)
                return
            r.log.shot(s.img, "guild_not_found", png=True)
            why = ocr.items_problem()
            raise Halt(f"公会选择页上一个公会的名字都没读出来，没法找「{self.guild_name}」" + (f"（{why}）" if why else "")
                       + "。请把这次的记录发给我；也可以先自己把它滑到看得见的位置再开始")
        self.guild_blank = 0
        # 名字露出来了、但卡片只露出半张（在画面最左边或最右边）：朝那边拖一小段，把它拖进来
        edge = view.get(self.guild_name)
        if edge is not None and self.guild_nudges < 4:
            self.guild_nudges += 1
            self.guild_view = None
            a, b = ((440.0, 330.0), (760.0, 330.0)) if edge < 640 else ((840.0, 330.0), (520.0, 330.0))
            r.swipe(s, a, b, f"「{self.guild_name}」只露出半张，往{'右' if edge < 640 else '左'}拖一点把它拖进来", duration=0.4)
            r.pause(0.8 * self.patience + self.beat)
            return
        # 这一屏没有：公会是横着排的一长条（一屏三个）。先朝一边拖着找；拖完这一屏和拖之前一模一样 = 这边到头了，掉头朝另一边找；
        # 两头都到过还没有才算找不到。（2026-11-25 用户真机：要选的公会在左边，以前只会先朝右边找，而且在这个页面上动了 3 次就被当成“卡住”停下了）
        at_end = self.guild_view is not None and self._same_guild_view(view, self.guild_view)
        if at_end or self.guild_swipes >= GUILD_ONE_WAY:
            self.guild_turns += 1
            side = "右" if self.guild_dir < 0 else "左"
            if self.guild_turns >= 2:
                r.log.shot(s.img, "guild_not_found", png=True)
                raise Halt(f"公会选择页上左右两头都拖到了，没找到「{self.guild_name}」。请确认这个公会在国服已经开了、名字和游戏里写的一样")
            r.log.say(f"      {side}边{'到头了' if at_end else '拖了 ' + str(self.guild_swipes) + ' 次还没到头'}，没有「{self.guild_name}」，掉头去另一边找。")
            self.guild_dir, self.guild_swipes = -self.guild_dir, 0
        self.guild_swipes += 1
        self.guild_view = view
        left = self.guild_dir < 0
        a, b = ((1000.0, 330.0), (520.0, 330.0)) if left else ((440.0, 330.0), (920.0, 330.0))
        r.swipe(s, a, b, f"这一屏没有「{self.guild_name}」，往{'左' if left else '右'}拖，看{'右' if left else '左'}边的公会（第 {self.guild_swipes} 次）",
                duration=0.5, hold_end=0.25)
        r.pause(0.8 * self.patience + self.beat)

    def _read_loot(self, s: Seen) -> None:
        """打通结算后的「获得道具」：把清单从头读到尾（一屏三行半，往上拖着读），记进战利品账本。
        只在清单上拖，别的不点；读完交回主流程，照旧点对话框外面关掉。"""
        r = self.r
        self.loot_done = True
        shot = r.log.shot(s.img, "loot_list", png=True)
        found: dict[str, int] = {}
        how: dict[str, str] = {}                     # 每件饰品是怎么认出来的（名字 / 图标 / 两边都对上）

        def take(img: np.ndarray) -> list[str]:
            rows, texts = VL.read_rows(img, self.guild_name)
            VL.merge(found, rows)
            for row in rows:
                if row.acc is not None and ("都对上" in row.how or row.name not in how):
                    how[row.name] = row.how
            return texts

        texts = take(s.img)
        screens, still, cur = 1, 0, s
        if not VL.can_read():
            r.log.say("      （这台机器没有读字的组件，也没有饰品图标的模板，战利品清单读不了：只存了截图 loot_list，饰品数不会变。）")
        elif not ocr.available():
            r.log.say("      （这台机器没有读字的组件：清单上只认得出饰品的图标，别的东西和数量读不了，每件饰品按 1 件算。）")
        while VL.can_read() and screens <= VL.MAX_SCROLLS and still < 2:
            if r.swipe(cur, VL.SCROLL[0], VL.SCROLL[1], "把战利品清单往上拖一截（看下面还有什么）", duration=0.5) == "changed":
                break
            r.pause(0.6 * self.patience + self.beat)
            before, cur = cur, r.look()
            if cur.page != "dlg_items":
                break
            if not VL.moved(before.img, cur.img):    # 拖了没动：到底了。再拖一次确认（万一刚才那一下没拖上）
                still += 1
                continue
            still = 0
            r.log.shot(cur.img, "loot_list", png=True)
            texts += take(cur.img)
            screens += 1
        self.loot_items = found
        book = self.loot if self.loot is not None else LT.LootBook()
        # read = 整张清单读全了没有（没有读字的组件时只认得出饰品，别的东西没读到，不算读全）
        info = book.record(found, guild=self.guild_name, tier=self.tier.n, score=self.result_score, read=bool(found) and ocr.available(), shot=shot)
        book.save()
        self.loot_info = info
        r.log.event("loot", guild=self.guild_name, **VL.as_event(found, screens, texts), **info, how=how)
        if not found:
            if ocr.available():
                r.log.say("      战利品清单上一样东西都没读出来（截图存了 loot_list），这一局不计数。")
            elif VL.can_read():
                r.log.say("      战利品清单上没有认出饰品的图标（截图存了 loot_list）。")
            return
        r.log.say("      战利品：" + "、".join(f"{n} ×{c:,}" for n, c in found.items()) + "。")
        acc = info["accessories"]
        r.log.say("      其中饰品：" + ("、".join(f"{n} ×{c}" + (f"（{how[n]}）" if how.get(n) else "") for n, c in acc.items()) if acc else "这一局没有") + "。")
        odd = [n for n in acc if n in AC.BY_NAME and AC.BY_NAME[n].guild != self.guild_name and self.guild_name in [x.guild for x in AC.SERIES]]
        if odd:
            r.log.say(f"      ! {'、'.join(odd)} 按目录不是「{self.guild_name}」的宝箱出的。照认出来的记了，但请看一眼截图 loot_list：是认错了，还是目录要改。")
            r.log.event("loot_odd", guild=self.guild_name, names=odd)
        if info["unknown"]:
            r.log.say("      没见过的东西：" + "、".join(info["unknown"]) + "（要是其中有饰品，把名字告诉我，或者写进设置里的 farm.accessory_words）。")

    def _on_result(self, s: Seen) -> None:
        """最终首领打完后的 RESULT：先是「下一步」，分数数完以后是「关闭」。按钮没出来的时候不点。"""
        r = self.r
        self.cleared = True
        for key, name in (("result_next", "下一步"), ("result_close", "关闭")):
            if r.book.has_mark(s.img, key):
                if key == "result_close":
                    self.relics.note("结算")
                    norm = to_norm(s.img)
                    values = []
                    # 总分与下方“获得迷宫令牌”是同一数值，用两个独立位置互验。
                    for crop in (norm[133:200, 505:775], norm[229:257, 383:459]):
                        text = ocr.read_line(crop).strip().replace(",", "").replace("，", "")
                        if re.fullmatch(r"[1-9][0-9]{3,5}", text):
                            values.append(int(text))
                    if len(values) == 2 and values[0] == values[1]:
                        self.result_score = values[0]
                    r.log.event("result_score", actual=self.result_score, estimate=self.final_score, reads=values)
                    r.log.say(f"      结算实得 {self.result_score:,} 分。" if self.result_score is not None else "      结算分未能核实，实得分留空。")
                    r.log.shot(s.img, "result_final", png=True)      # 最后的分数页留一张原图
                self._tap_wait(s, BOX["result.btn"], f"{name}（结算）")
                return
        r.wait_leave(s.page, 3.0 * self.patience)

    def _on_chest(self, s: Seen) -> None:
        """宝箱开封结果：宝箱一开始是盖着的，点一下翻开，翻开以后才有「确认」。"""
        r = self.r
        self.cleared = True
        if r.book.has_mark(s.img, "chest_ok"):
            r.log.shot(s.img, "chest_result", png=True)
            self._tap_wait(s, BOX["chest.ok"], "确认（宝箱开封结果）")
            return
        self.chest_taps += 1
        if self.chest_taps > 4:
            raise Halt("宝箱开封结果点了 4 次还没出现「确认」，停下")
        r.tap(s, BOX["chest.open"], "点一下翻开宝箱")
        r.pause(1.2 * self.patience + self.beat)

    # ---- 阶段 3：按职能和属性编队 ----
    def _new_tb(self, boss: int) -> dict[str, Any]:
        # pool 里每一项是（页签, 在这个页签里排第几张, 卡片）——名单是一行 8 张从上往下排的，往下翻着看时新看到的卡就是接着往后排的；
        # scroll = 这个页签已经往下翻了几次；seek = 为了找某张卡已经翻了几次
        return {"phase": "clear" if boss else "scan", "tabs": None, "ti": 0, "pool": [], "queue": [], "pending": None, "tries": 0,
                "boss_tab": boss, "plan": None, "tab_taps": 0, "clears": 0, "eff": None, "scroll": 0, "scrolls": 0, "seek": 0, "screens": 1}

    def _wait_team_scan(self, s, tb, cards, tab, boss):
        unlabeled = (tb["scroll"] == 0
                     and CD.list_has_unread_portraits(s.img, cards, boss=boss))
        if cards and not unlabeled:
            return False
        if unlabeled or boss:
            tb.setdefault("scan_suspect", set()).add(tab)
        waits = tb.setdefault("scan_waits", {})
        key = tab, tb["scroll"]
        count = waits.get(key, 0)
        if count >= (6 if unlabeled else 1):
            if unlabeled:
                tb["unread_portraits"] = True
            return False
        waits[key] = count + 1
        self.r.pause(0.30)
        return True

    def _rescan_team_roster(self, s, tb, units, cur, boss):
        expected = self.hud.get("chars")
        scanned = len(units)
        if self.full_tabs or not expected or scanned >= expected:
            return False
        tabs = tb["tabs"]
        if "rescan_tabs" in tb:
            if tb["rescan_tabs"] == tabs:
                return False
            retry = tabs
        else:
            retry = [tab for tab in tabs if tab in tb.get("scan_suspect", ())] or tabs
        tb.update(rescan_tabs=retry, ti=0, scan_waits={}, rescan_seen={}, eff=None)
        self.r.log.event("boss_roster_rescan" if boss else "extreme_roster_rescan",
                         scanned=scanned, expected=expected, tabs=retry)
        # Switch away first when the current tab may still be scrolled down.
        self._tap_tab(s, tb, retry[0] if cur != retry[0] else ("fire" if cur == "all" else "all"), boss)
        return True

    def _tap_tab(self, s: Seen, tb: dict[str, Any], name: str, boss: bool) -> None:
        tb["tab_taps"] += 1
        if tb["tab_taps"] > 30:
            if tb.get("named_direct"):
                self._named_rescan("tab_unverified")
                return
            self.r.log.shot(s.img, "team_tab_stuck", png=True)
            raise PageStall("编队页签反复点击未切换")
        if self.r.tap(s, CD.tab_box(name, boss), f"名单页签「{TAB_CN[name]}」") != "changed":
            tb["scroll"], tb["seek"] = 0, 0          # 换了页签，名单回到最上面
        self._settle_list(name, boss)

    def _settle_list(self, name: str, boss: bool) -> None:
        """换了页签以后等名单换好。以前是死等 beat（0.7 秒，那是给“对勾盖上去”留的）；换页签用不了那么久——
        盯着看：这个页签亮起来了、名单连续两眼一样，就接着往下做。最多还是等 beat 那么久。"""
        r = self.r
        end = time.time() + self.beat
        prev = None
        r.pause(min(0.12, self.beat))
        while time.time() < end:
            s = r.look()
            if s.page != "dlg_team":                 # 弹出了别的东西：交回主流程照常看
                return
            thumb = cv2.resize(cv2.cvtColor(to_norm(s.img)[140:500, 40:1240], cv2.COLOR_BGR2GRAY), (96, 30), interpolation=cv2.INTER_AREA).astype(np.int16)
            if CD.active_tab(s.img, boss) == name and prev is not None and float(np.abs(thumb - prev).mean()) < 1.5:
                r.settled = "dlg_team"               # 已经等稳了：主循环下一眼不用再多看一次
                return
            prev = thumb
            r.pause(0.08)
        r.settled = "dlg_team"

    def _scroll_list(self, s: Seen, tb: dict[str, Any], down: bool, boss: bool, dist: float | None = None) -> None:
        """把名单往下翻（down=True）或者往上翻回去，dist = 翻多少（1280×720 的像素；不给就是看名单时的一步）。
        拖完按住一下再抬手，名单就不会被甩出去继续滑。起手、落手都不高过 LIST_TOP（平时 y=232：再往上是「用角色名搜索」的输入框可能露出来的地方；
        首领战 y=335：名单低一截，一次只拖一行）。要翻的比这一下拖得动的多时，拖完再看、接着拖（_seek_card 每次都重新算）。"""
        tb["scrolls"] += 1
        if tb["scrolls"] > MAX_TEAM_SCROLLS:
            self.r.log.shot(s.img, "team_scroll_stuck", png=True)
            raise Halt("队伍编组的名单翻了很多次还没弄完，停下")
        x, y = LIST_DRAG
        step = min(float(dist if dist is not None else LIST_STEP[bool(boss)]), y - LIST_TOP[bool(boss)])
        a, b = ((x, y), (x, y - step)) if down else ((x, y - step), (x, y))
        rows = f"{step / ROW_STEP[bool(boss)]:.1f}".rstrip("0").rstrip(".")
        if self.r.swipe(s, a, b, f"名单往{'下' if down else '上'}翻{'一屏' if dist is None else f' {rows} 行'}",
                        duration=0.55, hold_end=0.25) != "changed":
            tb["scroll"] += 1 if down else -1
        self.r.pause(self.beat + 0.3 * self.patience)

    def _find_card(self, s: Seen, tb: dict[str, Any], u: ST.Unit) -> Any:
        """名单上现在看得见的卡里，哪一张是 u（按头像认，翻过页、位置差几个像素都不怕）。看不见返回 None。"""
        cards = CD.list_cards(self.r.book, s.img, True)
        if "by_name" in tb:
            fp = tb["by_name"].get(u.name)
            matches = [c for c in cards if CD.same_card(c.fp, fp) >= CD.FP_SAME] if fp is not None else []
            if not matches:
                matches = [c for c in cards if self.chars.identify(c.fp, c.role, c.attr)[0] == u.name]
            if len(matches) == 1:
                if fp is None:
                    tb["by_name"][u.name] = matches[0].fp
                return matches[0]
            return None
        fp = tb["pool"][u.key[4]][2].fp
        if tb.get("joint"):
            matches = [c for c in cards
                       if CD.same_card(c.fp, fp) >= CD.FP_SAME]
            return matches[0] if len(matches) == 1 else None
        best, score = None, 0.0
        for c in cards:
            v = CD.same_card(c.fp, fp)
            if v > score:
                best, score = c, v
        return best if score >= CD.FP_SAME else None

    def _visible_seqs(self, s: Seen, tb: dict[str, Any], tab: str) -> list[int]:
        """名单上现在看得见的卡，在这个页签里各排第几张（按头像对回看名单时记下的那些卡）。"""
        known = [(k, c.fp) for t, k, c in tb["pool"] if t == tab]
        out = []
        for c in CD.list_cards(self.r.book, s.img, True):
            best = max(known, key=lambda e: CD.same_card(c.fp, e[1]), default=None)
            if best is not None and CD.same_card(c.fp, best[1]) >= CD.FP_SAME:
                out.append(best[0])
        return out

    def _seek_card(self, s: Seen, tb: dict[str, Any], u: ST.Unit, boss: bool) -> bool:
        """u 那张卡现在看不见：看现在看得见的是第几行，往它那一行翻（差几行翻几行，不多拉）。
        返回 False = 翻了好多次还是找不到，放弃这张卡。"""
        tb["seek"] += 1
        if "by_name" in tb:
            visible = tuple(c.fp for c in CD.list_cards(self.r.book, s.img, True))
            previous = tb.get("seek_at")
            stalled = previous is not None and len(previous) == len(visible) and all(
                CD.same_card(a, b) >= CD.FP_SAME for a, b in zip(previous, visible))
            if (not visible or tb["seek"] > 2 * MAX_LIST_SCROLL + 2
                    or (tb.get("named_direct") and tb["scrolls"] >= MAX_TEAM_SCROLLS)):
                return False
            if tb["seek"] == 1:
                tb["seek_back"] = tb["scroll"] > 0
            if stalled and not tb["seek_back"]:
                return False
            if stalled or tb["scroll"] <= 0:
                tb["seek_back"] = False
            tb["seek_at"] = visible
            self._scroll_list(s, tb, not tb["seek_back"], boss)
            return True
        if tb["seek"] > 14:
            return False
        tab, seq = u.key[0], u.key[1]
        vis = self._visible_seqs(s, tb, tab)
        if vis:
            lo, hi = min(vis) // CD.COLS, max(vis) // CD.COLS
            row = seq // CD.COLS
            down = row > hi
            rows = (row - hi) if down else max(1, lo - row)
            if not down and lo == 0:                 # 第一行已经看得见了还没找到：不再往上拉（会拉出搜索框），当成这张卡认不出来了
                return False
            at = (tab, down, lo, hi)
            if tb.get("seek_at") == at:              # 上一下拖完，看得见的还是那几行：那一下没拖动。换成只拖一行（起手点在名单正中间），不照原样再来
                rows = 1
            tb["seek_at"] = at
            self._scroll_list(s, tb, down, boss, dist=max(1, rows) * ROW_STEP[bool(boss)])
        else:                                        # 一张认识的卡都没看见（不该发生）：往下翻一行试试，再不行放弃
            if tb["seek"] > 3:
                return False
            self._scroll_list(s, tb, True, boss, dist=ROW_STEP[bool(boss)])
        return True

    def _ime_open(self, img: np.ndarray) -> bool:
        """是不是把游戏的输入法弹出来了（按到了名单顶上的「用角色名搜索」）：画面最下面一整条是白的。"""
        x, y, w, h = IME_ROI
        p = to_norm(img)[y:y + h, x:x + w]
        return float((p.min(axis=2) > 235).mean()) > 0.92

    def _roster_units(self, tb, eff, weights) -> list[ST.Unit]:
        units = []
        for i, (tab, k, c) in enumerate(tb["pool"]):
            if c.busy:
                continue
            name, sc = self.chars.identify(c.fp, c.role, c.attr)
            if name:
                self.chars.refine(name, c.fp, sc)
            units.append(ST.Unit((tab, k, c.cx, c.cy, i), c.role, c.attr, c.selected, order=i, name=name,
                                 unlisted=self.chars.owns(name) is False,
                                 tags=self.chars.tags(name), atk=self.chars.atk(name),
                                 hit=self.chars.hit(name), pos=self.chars.pos(name),
                                 func=self.chars.role_as(name), aid=self.chars.aid(name),
                                 pvp=self.chars.is_pvp(name),
                                 effective=any(CD.same_card(c.fp, e) >= CD.FP_SAME for e in eff),
                                 abilities=self._tag_profile(name, weights)))
        units = ST.distinct_units(units)
        return units

    def _team_row_context(self, units, boss, weights):
        is_boss = boss > 0
        tweak = TR.with_guards(self.tier, self._team_tweak(), self.battle_kind)      # 第四档：极难 / 首领第一次就带坦克、治疗
        sides = (tweak or {}).get("sides") or []
        side = sides[boss - 1] if is_boss and 0 < boss <= len(sides) else None        # 对策表里写了这一队该是物理队还是法队
        # 这一次怎么打看前面是怎么输的：一个个倒 → 加坦克；一起崩 → 加治疗；时间到 → 保命的留着、输出换一批（加过的不再拿掉）
        tries = self.tries
        if is_boss:
            tries = [{**t, **entry} for t in self.tries
                     if (entry := t.get("by_team", {}).get(boss)) and
                     (entry.get("result") == "lose" or entry.get("how"))]
        retry_context = [{k: v for k, v in entry.items() if k not in ("weak", "strong")
                          and (k != "front_tough" or is_boss or (tweak or {}).get("retry_front_guard"))}
                         for entry in tries]
        by_name = {u.name: u for u in units if u.name}
        for entry in retry_context:
            names = entry.get("team") or []
            if is_boss and entry.get("how") == "front" and names and all(n in by_name for n in names):
                entry["protection"] = ST.team_protection([by_name[n] for n in names],
                                                        ((tweak or {}).get("hits") or {}).get("type"))
        profile, tweak2, _, why_retry = ST.plan_retry(self.battle_kind, retry_context, self._tag_guide(tweak))
        targets = "multi" if self.battle_kind == "normal" and profile == "fast" else self.targets
        tweak2 = self._with_learned_guard(units, boss or 1, tweak2)
        tweak2 = self._tag_tweak(tweak2, weights, side, targets)
        if self.battle_kind == "extreme" and self.tweak:      # 2026-11-27 用户定的：极难关按攻略来（和攻略点名的要求每差一个都重扣；名单里做不到的不算）
            tweak2["strict"] = True
            if (self.tweak.get("stats") or {}).get("wave"):
                tweak2["enemy_support"] = True
        lost = [t.get("team") or [] for t in tries]
        return profile, tweak2, side, targets, tries, lost, why_retry

    def _named_units(self, weights):
        units = []
        for name, (attr, role) in self.run_units.items():
            attr = self.chars.attrs.get(name) or attr
            role = AB.official_role(name) or role or self.chars.role_as(name)
            if attr not in CD.ATTRS or role not in CD.ROLE_CN:
                return []
            u = RC.unit(self.chars, True, {}, name, role, attr, abilities=self._tag_profile(name, weights))
            units.append(replace(u, key=(attr, len(units)), order=len(units)))
        return units

    def _named_boss_rows(self, count):
        rows = {}
        for number in range(1, count + 1):
            weights = self._tag_weights("boss", self._learning_enemy(), number)
            units = self._named_units(weights)
            if not units:
                return {}
            rows[number] = units, self._team_row_context(units, number, weights), weights
        return rows

    def _road_key(self, move):
        return (self.area, move, self.hands_seen, tuple(self.run_units.items()),
                tuple(sorted(self.series.items())), tuple(sorted(self._relic_mods().items())))

    def _start_road_preview(self, count):
        if not count or count != len(self.run_units) or self.unknown_joins or self.run_unnamed:
            self.road_preview = None
            return
        key = self._road_key(len(self.moves) + 1)
        if self.road_preview and self.road_preview["key"] == key:
            return
        upcoming = copy(self)
        upcoming.battle_kind, upcoming.targets = "normal", "multi"
        upcoming.enemy = upcoming.learning_enemy = upcoming.tweak = upcoming.weak = upcoming.road_lineup = None
        upcoming.attempt, upcoming.eff_tank, upcoming.tries = 0, False, []
        weights = upcoming._tag_weights("normal", None, 1)
        units = upcoming._named_units(weights)
        if not units:
            self.road_preview = None
            return
        self.road_preview = {"key": key, "units": units, "weights": weights}
        self._queue_road_team(upcoming)
        self.r.log.event("road_preview_start", named=count, area=self.area)

    def _queue_road_team(self, battle):
        preview = self.road_preview
        units = preview["units"]
        context = battle._team_row_context(units, 0, preview["weights"])
        if preview.get("context") == context and preview["weak"] == battle.weak:
            return
        if "future" in preview:
            preview["future"].cancel()
        profile, tweak, side, targets, _, lost, _ = context
        worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="road-lineup")
        preview.update(context=context, weak=battle.weak, future=worker.submit(
            ST.choose_new_team, units, "normal", battle.weak, 0, lost=lost, tweak=tweak,
            side=side, targets=targets, profile=profile))
        worker.shutdown(wait=False)

    def _check_road_preview(self):
        preview = self.road_preview
        if preview is None:
            return
        if (self.battle_kind != "normal" or self.attempt or preview["key"] != self._road_key(len(self.moves))
                or self.unknown_joins or self.run_unnamed):
            self.road_preview = None
            return
        weights = self._tag_weights("normal", self._learning_enemy(), 1)
        if weights != preview["weights"]:
            preview.update(weights=weights, units=self._named_units(weights), context=None)
        if preview["units"]:
            self._queue_road_team(self)
            preview["checked"] = True
        else:
            self.road_preview = None

    def _road_members(self, members, fps):
        by_name = {}
        for card in members:
            if card is None:
                continue
            matches = [n for n, fp in fps.items() if CD.same_card(card.fp, fp) >= CD.FP_SAME]
            if len(matches) > 1:
                return None
            name = matches[0] if matches else self.chars.identify(card.fp, card.role, card.attr)[0]
            if not name or name not in self.run_units or name in by_name:
                return None
            by_name[name] = card
        return by_name

    def _named_rescan(self, reason):
        boss = self.tb["boss_tab"]
        event = "road_preview_rescan" if self.tb.get("named_direct") == "road-preview" else "named_roster_rescan"
        self.r.log.event(event, reason=reason, battle=self.battle_kind, attempt=self.attempt, team_no=boss or 1)
        reasons = {
            "unread_members": "未能唯一识别成员栏头像", "tap_unverified": "未能确认角色上下场",
            "member_changed": "待下场角色已不在成员栏", "unexpected_full_row": "成员栏意外满员",
            "card_missing_or_ambiguous": "找不到唯一的目标卡", "card_unavailable": "目标卡已占用或已上场",
            "member_bar_mismatch": "成员栏与目标阵容不符", "tab_unverified": "无法确认切到目标页签",
        }
        self.r.log.say(f"      {reasons[reason]}，切回「全部」重新扫描名单。")
        self.road_preview = None
        self.tb = self._new_tb(boss)
        self.tb.update(phase="rescan", named_rescan=True)

    def _model_team_rescan(self, reason, members):
        tb = self.tb
        wanted = [unit.name for unit in tb["plan"].team]
        actual = [self.chars.identify(card.fp, card.role, card.attr)[0] for card in members if card is not None]
        self.r.log.event("model_team_rescan", reason=reason, team_no=tb["boss_tab"] or 1,
                         expected=wanted, actual=actual)
        if tb.get("model_rescanned"):
            raise PageStall("重新扫描后成员栏仍无法核对")
        self.r.log.say("      实际成员栏无法与目标阵容核对，切回「全部」重新扫描名单。")
        self.tb = self._new_tb(tb["boss_tab"])
        self.tb.update(phase="rescan", tabs=list(CD.ATTRS), named_rescan=True, model_rescanned=True, verify_members=True)
        self.equip_done = self.auto_done = False

    @staticmethod
    def _named_team_units(units, present, tab, boss):
        all_tab = tab == "all" and len(units) < CD.page_size(bool(boss))
        return [replace(u, selected=u.name in present, key=("all" if all_tab else u.attr, u.order)) for u in units]

    def _take_road_plan(self, members, tab):
        preview, self.road_preview = self.road_preview, None
        if (not preview or not preview.get("checked") or self.battle_kind != "normal" or self.attempt
                or self.unknown_joins or self.run_unnamed
                or preview["key"] != self._road_key(len(self.moves))):
            return None
        present = self._road_members(members, {})
        if present is None:
            self.r.log.event("road_preview_rescan", reason="unread_members")
            return None
        try:
            picked, _ = preview["future"].result()
        except Exception as exc:
            self.r.log.event("road_preview_rescan", reason="planner_error", error=str(exc))
            return None
        units = self._named_team_units(preview["units"], present, tab, 0)
        lookup = {u.name: u for u in units}
        team = [lookup[u.name] for u in picked.team]
        plan = replace(picked, team=team, add=[u for u in team if not u.selected],
                       drop=[u for u in units if u.selected and u not in team])
        self.r.log.event("road_preview_apply", named=len(units), kept=len(team)-len(plan.add),
                         add=len(plan.add), drop=len(plan.drop))
        return units, preview["context"], preview["weights"], plan, {n: c.fp for n, c in present.items()}

    def _plan_named_rows(self, rows, weak):
        specs = []
        for number, (units, context, _) in rows.items():
            profile, tweak, side, targets, _, lost, _ = context
            if len(rows) == 1:
                plan, _ = ST.choose_new_team(units, "boss", weak, 0, lost=lost, tweak=tweak,
                                             side=side, targets=targets, profile=profile)
                plans = {number: plan}
                break
            specs.append(joint_boss.Row(number, units, profile, tweak, side, targets, weak, 0, lost))
        else:
            plans = joint_boss.allocate(specs)
        return plans

    def _start_boss_preview(self, chars_now):
        index = int(self.area == 5)
        enemy = self.bosses[index]
        if (not enemy or not self.chars or not chars_now or chars_now != len(self.run_units)
                or self.unknown_joins or self.run_unnamed):
            self.boss_preview = None
            self.r.log.event("boss_preview_skip", enemy=enemy, hud=chars_now, named=len(self.run_units))
            return
        key = (self.area, enemy, self._boss_teams_base(), frozenset(self.run_units.items()), self.hands_seen,
               tuple(sorted(self._relic_mods().items())))
        if self.boss_preview and self.boss_preview[0] == key:
            return
        preparing = time.monotonic()
        # Resolve learned weights on the game thread (SQLite connection owner).
        # The worker receives detached units and tactics only; it cannot tap or log.
        context = copy(self)
        context.enemy, context.battle_kind, context.area = enemy, "boss", self.area
        context.enemy_stage = None
        context.learning_enemy = getattr(self, "scout_learning", {}).get(index, enemy)
        context.eff_tank, context.attempt, context.tries, context.road_lineup = False, 0, [], None
        context.weak = None
        context.tweak = self._enemy_guide(enemy)
        context.targets = (context.tweak or {}).get("targets") or "single"
        rows = context._named_boss_rows(key[2])
        if not rows:
            self.boss_preview = None
            return
        worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="boss-lineup")
        started = time.monotonic()
        future = worker.submit(context._plan_named_rows, rows, None)
        worker.shutdown(wait=False)
        self.boss_preview = key, rows, future, started
        self.r.log.event("boss_preview_start", enemy=enemy, count=chars_now, teams=key[2],
                         prepare_ms=round((started-preparing)*1000, 2),
                         submit_ms=round((time.monotonic()-started)*1000, 2))

    def _use_boss_preview(self):
        key, rows, future, started = self.boss_preview
        self.boss_preview = None
        expected = (self.area, self.enemy, self._boss_teams(), frozenset(self.run_units.items()), self.hands_seen,
                    tuple(sorted(self._relic_mods().items())))
        if (key != expected or self.attempt or self.joint_boss_disabled
                or len(self.run_units) < 5 * self._boss_teams()):
            future.cancel()
            return
        guide = self.tweak or {}
        wanted = set(guide.get("want") or ())
        if guide.get("effect", 0) > sum(bool(u.tags & wanted) for u in rows[1][0]):
            return  # Need the game's effective-effect tab for anonymous matches.
        actual = self._named_boss_rows(key[2])
        if not actual:
            return
        using_at = time.monotonic()
        changed = bool(self.weak) or any(actual[n][1:] != rows[n][1:] for n in rows)
        try:
            if changed:
                future.cancel()
                plans = self._plan_named_rows(actual, self.weak)
            else:
                plans = future.result()
        except Exception as exc:
            self.r.log.event("boss_preview_error", error=str(exc))
            return
        if not plans or any(not plan.team for plan in plans.values()):
            if key[2] == 1 or not self._independent_relay():
                return
            plans = {}
        self.joint_boss_scan = dict(pool=[], tabs=list(CD.ATTRS), eff=[], screens=0, rows=actual,
                                    plans=plans, by_name={})
        self.r.log.event("boss_preview_apply", enemy=self.enemy, lead_seconds=round(using_at - started, 3),
                         wait_seconds=round(time.monotonic() - using_at, 3), recalculated=changed,
                         teams={n: [u.name for u in plan.team] for n, plan in plans.items()})

    def _allocate_joint_boss(self, tb, units, context, weights) -> bool:
        pool = tb["pool"]
        if (tb["boss_tab"] != 1 or self.full_tabs or not pool
                or any(c.busy or c.selected or c.fp is None for _, _, c in pool)):
            return False
        rows = {1: (units, context, weights)}
        for number in range(2, self._boss_teams() + 1):
            weights = self._tag_weights(self.battle_kind, self._learning_enemy(), number)
            roster = [replace(unit, abilities=self._tag_profile(unit.name, weights, unlisted=unit.unlisted))
                      for unit in units]
            rows[number] = roster, self._team_row_context(roster, number, weights), weights
        started = time.monotonic()
        plans = self._rule_relay_plans(rows)
        if not plans and not self._independent_relay():
            return False
        if plans and self.attempt:
            baseline = [[u.name for u in plans[n].team] for n in sorted(plans)]
            failed = self._failed_signatures(relay=True)
            if all(all(team) for team in baseline) and self._proposal_signature(baseline, True) in failed:
                eligible = {u.name for u in units if u.name}
                ordered = next((teams for teams in self._relay_candidates(rows, eligible)
                                if self._proposal_signature(teams, True) not in failed), None)
                if ordered is None and not self._independent_relay():
                    raise Halt("接力重打没有可确认的未试阵容组合，请手动检查编队。")
                plans = self._relay_plans(rows, ordered) if ordered is not None else {}
        self.joint_boss_scan = {"pool": pool, "tabs": tb["tabs"], "eff": tb["eff"] or [],
                                "screens": tb["screens"], "rows": rows, "plans": plans}
        self.r.log.event("joint_boss_plan", attempt=self.attempt, scanned=len(pool),
                         seconds=round(time.monotonic() - started, 3),
                         teams={number: [u.name for u in plan.team] for number, plan in plans.items()})
        return True

    def _independent_relay(self):
        policy = getattr(self, "combined_policy", None)
        return policy is not None and self.area in (3, 5)

    def _rule_relay_plans(self, rows, eligible=None):
        try:
            return joint_boss.allocate(self._joint_boss_specs(rows, eligible)) or {}
        except Exception as exc:
            if not self._independent_relay():
                raise
            self.r.log.event("joint_boss_plan_error", reason=str(exc), attempt=self.attempt)
            return {}

    def _joint_boss_specs(self, rows, eligible=None):
        specs = []
        for number, (roster, decision, _weights) in rows.items():
            profile, tweak, side, targets, _tries, lost, _why = decision
            if eligible is not None:
                roster = [unit for unit in roster if unit.name in eligible]
            specs.append(joint_boss.Row(number, roster, profile, tweak, side, targets, self.weak, self.attempt, lost))
        return specs

    def _verified_relay_proposals(self, joint, opening, eligible):
        actors = {opening.names[uid]: (uid, label) for uid, label in opening.state["roster"]}
        for teams in self._relay_candidates(joint["rows"], eligible):
            yield teams, [[actors[name] for name in team] for team in teams]

    def _relay_candidates(self, rows, eligible):
        count = self._boss_teams()
        if len(eligible) < 5 * count:
            return

        def allocate(available):
            plans = self._rule_relay_plans(rows, available)
            if set(plans) == set(rows) and all(len(plan.team) == 5 for plan in plans.values()):
                return tuple(tuple(unit.name for unit in plans[n].team) for n in range(1, count + 1))
            return None

        teams = allocate(eligible)
        if teams is None:
            pool = [unit.name for unit in rows[1][0] if unit.name in eligible]
            teams = tuple(tuple(pool[start:start + 5]) for start in range(0, 5 * count, 5))
        yield teams
        if len(eligible) > 5 * count:
            for team in teams:
                if alternative := allocate(eligible - {team[0]}):
                    yield alternative
        roles = {unit.name: unit.kind for unit in rows[1][0]}
        swaps = [(first, second, left, right) for first, second in combinations(range(count), 2)
                 for left in teams[first] for right in teams[second]]
        for first, second, left, right in sorted(swaps, key=lambda row: roles[row[2]] != roles[row[3]]):
            changed = list(teams)
            changed[first] = tuple(right if name == left else name for name in teams[first])
            changed[second] = tuple(left if name == right else name for name in teams[second])
            yield tuple(changed)
        yield from permutations(teams)

    def _relay_plans(self, rows, ordered):
        plans = {}
        for n, team in enumerate(ordered, 1):
            roster, context, _ = rows[n]
            profile, tweak, _, targets, *_ = context
            lookup = {u.name: u for u in roster}
            plans[n] = ST.plan_of(roster, [lookup[name] for name in team], profile, self.weak, tweak, targets)
        return plans

    def _rule_pair_proposals(self, joint, opening, eligible):
        if len(eligible) < 10:
            return
        first, second = self._joint_boss_specs(joint["rows"], eligible)
        actors = {opening.names[uid]: (uid, label) for uid, label in opening.state["roster"]}
        first_units = {unit.name: unit for unit in first.units}
        starters, used = [], set()

        def add(source, names):
            signature = frozenset(names)
            if len(signature) == 5 and signature <= first_units.keys() and signature not in used:
                used.add(signature)
                starters.append((source, names))

        def pick(spec, units, side, excluded):
            return [unit.name for unit in ST.choose_team(
                units, "boss", spec.weak, spec.attempt, tweak=spec.tweak, side=side, targets=spec.targets,
                profile=spec.profile, exclude_teams=excluded,
            ).team]

        sides = (first.side, *ST.SIDES)
        for side in dict.fromkeys(sides):
            if len(starters) >= 3:
                break
            add("rules", pick(first, first.units, side, used))

        # Each reserve is trialled on the HP left by its own opener.
        for source, lead in starters:
            pool = [unit for unit in second.units if unit.name not in lead]
            lead_side = ST.team_side([first_units[name] for name in lead])
            opposite = next((side for side in ST.SIDES if side != lead_side), None)
            tested = set()
            for side in dict.fromkeys((second.side, opposite, None, *ST.SIDES)):
                reserve = pick(second, pool, side, tested)
                signature = frozenset(reserve)
                if len(signature) != 5 or signature in tested:
                    continue
                tested.add(signature)
                teams = (lead, reserve)
                yield source, (teams, [[actors[name] for name in team] for team in teams])
                if len(tested) >= 2:
                    break

    def _combined_relay(self, joint, row):
        policy = getattr(self, "combined_policy", None)
        count = self._boss_teams()
        if policy is None or self.area not in (3, 5) or count not in (2, 3) or not joint:
            return RelayStatus.INACTIVE
        judge = self._mzq_enabled()
        if joint.get("combined_relay"):
            return RelayStatus.READY
        if row != 1 or self.boss_ready_tabs or self.advisor is None:
            if row == 1:
                self._relay_skip(joint, "已有队伍锁定或缺少账号战斗顾问")
            return RelayStatus.INPUTS
        units, _, _ = joint["rows"][1]
        names, mods = self._combined_inputs(units, minimum=5 * count)
        stage = self._combined_stage(policy)
        joint["task_missing"] = stage is None
        missing = [label for label, valid in (("接力名单", bool(names)), ("首领任务", stage is not None),
                                               ("遗物账本", mods is not None or not names)) if not valid]
        if missing:
            self._relay_skip(joint, "缺少已核对的" + "、".join(missing))
            return RelayStatus.INPUTS
        rule_plans = joint.get("plans") or {}
        baseline = [[u.name for u in rule_plans[n].team] for n in range(1, count + 1) if n in rule_plans]
        members = {name for team in baseline for name in team}
        if (len(baseline) != count or any(len(team) != 5 for team in baseline)
                or len(members) != 5 * count or not members <= set(names)):
            baseline = []
        borrowed = frozenset(u.name for u in units if u.unlisted and u.name in names)
        evidence = policy.evidence_key(self.advisor, names)
        key = journey_combined.fingerprint((self.battles, self.attempt, self.area, stage, count, names, sorted(borrowed), baseline, mods, evidence))
        if resume := self._relay_resume:
            self._relay_resume = None
            if resume.get("combined_job", (None,))[0] == key:
                joint.update(resume)
                self.r.log.event("combined_relay_resumed", opening=key, teams=count)
            elif (old := resume.get("combined_job")) and old[2] is not None:
                old[2].cancel()
        saved = joint.get("combined_job")
        if saved is None or saved[0] != key:
            if saved is not None and saved[2] is not None:
                saved[2].cancel()
            try:
                opening = policy.capture_relay(self.advisor, names, borrowed, stage, mods,
                                               area=self.area, team_count=count)
                opening = self._allow_unnamed_bench_review(opening, names, mods)
            except journey_combined.Unavailable as exc:
                joint["combined_job"] = key, None, None
                self._relay_skip(joint, str(exc), stage=stage)
                return RelayStatus.INPUTS
            self._report_lineup_inputs(names, opening)
            can_judge = opening.stage is not None and not opening.state.get("partial_inputs")
            if not can_judge and (judge or self.mzq_relay_required):
                reason = "任务未唯一确认" if opening.stage is None else self._partial_review_reason(mods, opening)
                self._relay_skip(joint, reason)
            failed = self._failed_signatures(relay=True)
            try:
                future = policy.nominate_relay(opening, team_count=count, **({"failed": failed} if failed else {}))
            except (RuntimeError, OSError) as exc:
                self._relay_skip(joint, f"接力提名提交失败：{exc}")
                return RelayStatus.INPUTS
            saved = joint["combined_job"] = key, opening, future
        _, opening, result = saved
        if result is None:
            return RelayStatus.INPUTS
        judge = judge and opening.stage is not None and not opening.state.get("partial_inputs")
        if not result.done():
            return RelayStatus.PENDING
        if judge and self.attempt:
            try:
                caps = self._relay_hp_caps(opening)
                hp = getattr(self, "_retry_enemy_hp", None)
                if len(caps) != 1:
                    raise AD.Incomparable(f"重打前未确认全部敌方槽位血量。敌阵有 {len(caps)} 个槽位")
                if hp is None:
                    raise AD.Incomparable("重打前未读到可核对的首领当前血量")
                if hp != (caps[0][1], caps[0][1]):
                    raise AD.Incomparable(f"重打前首领血量 {hp[0]}/{hp[1]}，MZQ 开战要求满血 {caps[0][1]}")
            except AD.Incomparable as exc:
                judge = False
                self._relay_skip(joint, str(exc), stage=stage)
        if result.cancelled() or result.exception() is not None:
            self._relay_skip(joint, "L1/L2 提名取消" if result.cancelled() else str(result.exception()))
            return RelayStatus.INPUTS
        answer = result.result()
        if not answer or not answer.get("teams") or answer.get("source") != "l1l2":
            self._relay_skip(joint, "L1/L2 无可用接力方案")
            return RelayStatus.INPUTS
        selected = answer
        if judge:
            def alternatives(eligible, _proposed):
                actors = {opening.names[uid]: (uid, label) for uid, label in opening.state["roster"]}
                if baseline and members <= eligible:
                    yield "rules", (baseline, [[actors[name] for name in team] for team in baseline])
                if count == 2:
                    yield from self._rule_pair_proposals(joint, opening, eligible)
                if count == 3:
                    for proposal in self._verified_relay_proposals(joint, opening, eligible):
                        yield "rules", proposal

            try:
                waiting, selected = self._combined_mzq_choice(
                    joint, key, opening, answer, relay_teams=count, alternatives=alternatives,
                )
            except NoMZQWin as exc:
                if not self.attempt:
                    self._recover_mzq_relay(str(exc), roster_size=len(set(opening.names.values())))
                    return RelayStatus.RECOVERING
                self._relay_skip(joint, str(exc), stage=stage)
                waiting, selected = False, answer
            if waiting:
                return RelayStatus.PENDING
        try:
            if self.attempt and selected.get("judge") != "mzq":
                proposals = self._retry_proposals(opening, selected, relay=True)
                if not proposals:
                    raise journey_combined.Unavailable("L1/L2 接力方案均已实战失败")
                selected = dict(selected, teams=next(iter(proposals.values()))[1])
            if selected.get("teams") is None:
                raise journey_combined.Unavailable("L1/L2 无可用接力方案")
            ordered = [[opening.names[str(uid)] for uid, _ in team] for team in selected["teams"]]
            if (len(ordered) != count or any(len(team) != 5 for team in ordered)
                    or len({n for team in ordered for n in team}) != 5 * count or selected.get("simulations", 0)):
                raise ValueError("组合接力队伍人数、占用或推断方式有误")
            used = selected.get("verified_rows", count) if selected.get("judge") == "mzq" else count
            if self.area == 5 and not self.attempt and 1 <= used < count:
                ordered = ordered[:used]
            plans = self._relay_plans(joint["rows"], ordered)
        except Exception as exc:
            joint["combined_job"] = key, None, None
            self._relay_skip(joint, str(exc), stage=stage)
            return RelayStatus.INPUTS
        if len(ordered) < count:
            count = len(ordered)
            self.boss_extra = count - self._boss_teams_base()
            self.mzq_relay_required = count > 1
            self.r.log.say(f"      五区首领 MZQ 已验证前 {count} 队通关，后续队伍留空。")
        joint.update(plans=plans, combined_relay=True, team_count=count,
                     team_source=selected.get("source") or "offline", team_judge=selected.get("judge"))
        quest = opening.state.get("quest_id")
        self.r.log.event("combined_relay_plan", n=self.battles + 1, quest=quest, teams=ordered, original=baseline,
                          alpha_snapshot_id=opening.state.get("alpha_snapshot_id"),
                         opening=key, attempt=self.attempt,
                         source=selected.get("source"), judge=selected.get("judge"),
                         proposal_errors=selected.get("errors"),
                          candidates=selected.get("candidates"), model_mzq_requests=0,
                          possible_tasks=opening.state.get("road_quests"),
                          partial_inputs=opening.state.get("partial_inputs", False),
                          team_sources=[joint["team_source"]] * count)
        return RelayStatus.READY

    def _relay_skip(self, joint, reason, **context):
        if joint.get("combined_skip_reason") != reason:
            joint["combined_skip_reason"] = reason
            self.r.log.say(f"      接力未采用 MZQ 裁决。{reason}。")
            self.r.log.event("combined_relay_skip", n=self.battles + 1, area=self.area, attempt=self.attempt,
                             reason=reason, **context)

    @staticmethod
    def _joint_members_match(tb, members) -> bool:
        actual = [member.fp for member in members if member is not None]
        expected = ([tb["by_name"].get(u.name) for u in tb["plan"].team] if "by_name" in tb else
                    [tb["pool"][unit.key[4]][2].fp for unit in tb["plan"].team])
        if len(actual) != len(expected) or not actual:
            return False
        matches = [[i for i, fp in enumerate(expected) if CD.same_card(card, fp) >= CD.FP_SAME]
                   for card in actual]
        return all(len(indices) == 1 for indices in matches) and len({indices[0] for indices in matches}) == len(expected)

    @staticmethod
    def _formation_count(size, count):
        # 队内顺序不影响站位，接力队之间的顺序有意义。只计数，不枚举大名单。
        if size < 5 * count:
            return 0
        total = 1
        for row in range(count):
            total *= comb(size - 5 * row, 5)
        return total

    def _all_formations_lost(self, roster, count):
        total = self._formation_count(len(roster), count)
        if not total or total > min(self.attempt, len(self.tries)):
            return False
        lost = set()
        for attempt in self.tries:
            if attempt.get("team_count", count) != count:
                continue
            rows = {n: row["team"] for n, row in attempt.get("by_team", {}).items() if row.get("team")}
            if count == 1 and attempt.get("team"):
                if rows and set(rows.get(1, ())) != set(attempt["team"]):
                    continue
                rows.setdefault(1, attempt["team"])
            if set(rows) != set(range(1, count + 1)):
                continue
            teams = [rows[i] for i in range(1, count + 1)]
            names = {name for team in teams for name in team}
            if all(len(team) == 5 for team in teams) and len(names) == 5 * count and names.issubset(roster):
                lost.add(self._proposal_signature(teams, True))
        return len(lost) == total

    def _check_roster_exhaustion(self, tb, units):
        # 只有现场完整名单能证明无队可编。模型候选为空、模拟输掉都不算实战败队。
        boss = self.battle_kind == "boss"
        if (tb.get("unread_portraits") or len(units) != len(tb["pool"])
                or any(c.busy or (boss and c.selected) for _, _, c in tb["pool"])):
            return False
        roster = self._complete_roster(units)
        if not roster or not set(self.run_units).issubset(roster):
            return False
        size = len(roster)
        label = "首领战" if boss else "极难战"
        if size < 5:
            self._restart_after_mzq(f"{label}需要 5 人，已核实本局只有 {size} 人")
            return True
        wanted = self._boss_teams() if boss else 1
        count = min(wanted, size // 5)
        if self._all_formations_lost(roster, count):
            if boss and self._can_escalate_relay(roster) and count < min(3, size // 5):
                self._switch_mzq_relay(count + 1, "当前队数的阵容均已实战失败")
            else:
                self._restart_after_mzq(f"{label}已核实 {size} 人，{count} 队的全部阵容均已实战失败")
            return True
        if count < wanted:
            self.boss_extra = count - self._boss_teams_base()
            self.mzq_relay_required = False
            self.boss_preview = self.tb = None
            self._prepare_boss_teams()
            self.r.log.say(f"      已核实首领战只有 {size} 人，改用 {count} 队重新编组。")
            return True
        return False

    def _on_team_role(self, s: Seen) -> None:
        """认名单里每张卡的职能和属性，按 strategy.choose_team 挑 5 个人，把队伍换成那 5 个，再自动装备、开打。

        名单一屏放得下（不到 16 张）就只看「全部」；放不下就把 火 / 水 / 风 / 光 / 暗 五个页签各看一遍。
        首领战先把成员栏清空再挑（已经上场的卡上盖着“队伍N”，职能图标被挡住，读不出来）。
        """
        r = self.r
        if self._ime_open(s.img):                    # 输入法被弹出来了：什么都没打，点「确定」收起来（搜索框是空的，名单不会变）
            self.ime_taps += 1
            r.log.shot(s.img, "team_ime_open", png=True)
            if self.ime_taps > 2:
                raise Halt("队伍编组里弹出了输入法，点「确定」也收不起来，停下")
            r.log.say("      注意：名单顶上的搜索框被按到了、弹出了输入法。什么都没输入，点「确定」把它收起来。")
            r.log.event("team_ime", n=self.ime_taps)
            r.tap(s, IME_OK, "确定（收起输入法，搜索框是空的）")
            r.pause(self.beat + 0.5 * self.patience)
            return
        if self.battle_kind == "boss" and self._boss_teams() > 1:
            boss = self._read_boss_tab(s)
            if not boss:
                return
        else:
            boss = TM.boss_tab(s.img)
        is_boss = boss > 0
        tb = self.tb
        if tb is None or tb["boss_tab"] != boss:
            tb = self.tb = self._new_tb(boss)
            self.full_tabs = set()
            if is_boss and boss > 1:
                self.team_changed = self.equip_done = self.auto_done = False
            if is_boss and "eff_tank" in r.book.marks and r.book.has_mark(s.img, "eff_tank") and not self.eff_tank:
                self.eff_tank = True
                r.log.say("      游戏在「对首领的有效效果」中标记了坦克型。")
                r.log.event("boss_effect", tank=True)
        visible_pool = None
        if (isinstance(self.chars, CH.CharBook) and tb["phase"] in ("clear", "scan")
                and tb["tabs"] is None and self.chars.new_units
                and any(name in self.chars.new_units and self.chars.owns(name) is not True
                        for name in self.run_units)):
            visible_pool = CD.list_cards(r.book, s.img)
            self._observe_pool(s.img, visible_pool, "编队")
        members = CD.member_cards(r.book, s.img)
        n_mem = sum(1 for m in members if m is not None)
        fill = (not is_boss) or boss <= self._boss_teams()

        if boss == 1 and not n_mem and tb["phase"] == "clear" and self.boss_preview is not None:
            self._use_boss_preview()
        if self.joint_boss_scan is not None and is_boss and fill and tb["phase"] == "clear":
            if n_mem:
                self._joint_boss_fallback("unexpected_occupied_row")
                return
            scan = self.joint_boss_scan
            tb.update(phase="scan", ti=len(scan["tabs"]), **{k: scan[k] for k in ("pool", "tabs", "eff", "screens")})
            if "by_name" in scan:
                tb["by_name"] = scan["by_name"]

        if tb["phase"] == "rescan":
            if CD.active_tab(s.img, is_boss) != "all":
                self._tap_tab(s, tb, "all", is_boss)
                return
            tb["phase"] = "clear" if is_boss else "scan"

        if tb["phase"] == "clear":                   # 首领战，或者这一队要留空：把成员栏里的人都点下去
            if n_mem > 0:
                tb["clears"] += 1
                if tb["clears"] > 8:
                    r.log.shot(s.img, "team_clear_stuck", png=True)
                    raise PageStall("编队成员反复点击未下场")
                last = max(i for i, m in enumerate(members) if m is not None)
                r.tap(s, members[last].tap_box, f"成员栏第 {last + 1} 个先下场（{'这一队重新编' if fill else '这一队留空'}）")
                self.team_changed = True
                r.pause(self.beat)
                return
            if boss == 1 and fill and self.boss_preview is not None:
                return
            tb["phase"] = "scan" if fill else "done"

        if tb["phase"] == "scan":
            cur = CD.active_tab(s.img, is_boss)
            road = tb.get("road_plan")
            if (road is None and not is_boss and not tb.get("named_rescan")
                    and self.battle_kind == "normal" and not self.attempt and self.road_preview is not None):
                road = self._take_road_plan(members, cur)
            if road:
                tabs = list(dict.fromkeys(u.key[0] for u in road[0]))
                tb.update(tabs=tabs, ti=len(tabs), screens=0, eff=[], named_direct="road-preview",
                          road_plan=road, by_name=road[4])
            kind = self.battle_kind
            # 人数不足可能触发撤退，不能仅用缓存名单佐证地图读数。
            expected = self.hud.get("chars")
            count = self._boss_teams() if is_boss else 1
            verify_roster = (self.combined_policy is not None and not self.arena_event
                             and ((kind == "extreme" and not is_boss and self.moves[-1:] == ["extreme"])
                                  or (kind == "boss" and boss == 1 and self.area in (3, 5)))
                             and type(expected) is int and expected > 0
                             and (expected < 5 * count or self._formation_count(expected, count)
                                  <= min(self.attempt, len(self.tries))))
            named_battle = ((not is_boss and (kind == "extreme" or kind == "normal" and self.attempt > 0))
                            or (boss == 1 and kind == "boss" and self.attempt > 0 and self._boss_teams() == 1))
            if (tb["tabs"] is None and cur is not None and not tb.get("named_rescan")
                    and self.joint_boss_scan is None and named_battle and not verify_roster
                    and self.run_units and not (self.unknown_joins or self.run_unnamed)
                    and self.hud.get("chars") == len(self.run_units) and not (self.took_over and not self.moves)):
                weights = self._tag_weights(self.battle_kind, self._learning_enemy(), boss or 1)
                units = self._named_units(weights)
                if len(units) == len(self.run_units):
                    present = self._road_members(members, {})
                    if present is None:
                        self._named_rescan("unread_members")
                        return
                    units = self._named_team_units(units, present, cur, boss)
                    tabs = list(dict.fromkeys(u.key[0] for u in units))
                    tb.update(tabs=tabs, ti=len(tabs), screens=0, eff=[], named_direct="named-roster",
                              named_roster=(units, weights), by_name={name: card.fp for name, card in present.items()})
            named = tb.get("named_direct")
            cards = []
            if not named and not (is_boss and self.joint_boss_scan is not None):
                if visible_pool is None:
                    visible_pool = CD.list_cards(r.book, s.img)
                    self._observe_pool(s.img, visible_pool, "编队")
                cards = visible_pool
            if tb["tabs"] is None:
                if cur is None:
                    self._tap_tab(s, tb, "all", is_boss)
                    return
                short_page = len(cards) < CD.page_size(is_boss) and (
                    kind != "extreme" or len(cards) >= (self.hud.get("chars") or 0))
                tb["tabs"] = ["all"] if cur == "all" and short_page else ["fire", "water", "wind", "light", "dark"]
            tabs = tb.get("rescan_tabs", tb["tabs"])
            if tb["ti"] < len(tabs):
                want = tabs[tb["ti"]]
                if cur != want:
                    self._tap_tab(s, tb, want, is_boss)
                    return
                if self._wait_team_scan(s, tb, cards, want, is_boss):
                    return
                known = [e[2] for e in tb["pool"] if e[0] == want]
                fresh = [c for c in cards if not any(CD.same_card(c.fp, k.fp) >= CD.FP_SAME for k in known)]
                tb["pool"] += [(want, len(known) + j, c) for j, c in enumerate(fresh)]
                tb["screens"] = max(tb["screens"], tb["scroll"] + 1)
                has_new = bool(fresh or not known)
                if "rescan_seen" in tb:
                    seen = tb["rescan_seen"].setdefault(want, [])
                    has_new = any(not any(CD.same_card(c.fp, k.fp) >= CD.FP_SAME for k in seen) for c in cards)
                    seen.extend(cards)
                # 一个页签里的人要全部看到（2026-11-19 用户定的）：只要看得见的最下面一行是满的（8 张），后面就可能还有，往下翻了再看；
                # 翻了以后一张新面孔都没有，才算到底了。（以前按“这一屏满 16 张”算，名单被挤下来只露出一行时会漏）
                last_y = max((c.cy for c in cards), default=0)
                row_full = sum(1 for c in cards if abs(c.cy - last_y) <= 6) >= CD.COLS
                if row_full and has_new:
                    if tb["scroll"] < MAX_LIST_SCROLL:
                        self._scroll_list(s, tb, True, is_boss)
                        return
                    self.full_tabs.add(want)                               # 翻到上限了还是满的
                tb["ti"] += 1
                if tb["ti"] < len(tabs):
                    self._tap_tab(s, tb, tabs[tb["ti"]], is_boss)
                    return
            # 攻略点名要某种特定效果（持续伤害、降魔攻、降物攻）的敌人：再看一眼「有效效果」页签，名单里对得上的人优先带
            eff_n = int((self.tweak or {}).get("effect", 0) or 0)
            want = frozenset((self.tweak or {}).get("want") or [])
            if eff_n > 0 and want and tb["eff"] is None:        # 认得出名字、角色表里写着有这种效果的人已经够数：不用再翻页签
                have = sum(1 for _t, _k, c in tb["pool"] if not c.busy and want & self.chars.tags(self.chars.identify(c.fp)[0]))
                if have >= eff_n:
                    tb["eff"] = []
            if eff_n > 0 and tb["eff"] is None:
                if cur != "effect":
                    self._tap_tab(s, tb, "effect", is_boss)
                    return
                tb["eff"] = [c.fp for c in cards if c.fp is not None]
            eff = tb["eff"] or []
            joint = self.joint_boss_scan if is_boss else None
            if road:
                units, context, weights, plan, _ = road
            elif named:
                units, weights = tb["named_roster"]
                context = self._team_row_context(units, boss, weights)
            elif joint is None:
                weights = self._tag_weights(self.battle_kind, self._learning_enemy(), boss or 1)
                units = self._roster_units(tb, eff, weights)
                if (boss == 1 or not is_boss and kind == "extreme") and self._rescan_team_roster(
                        s, tb, units, cur, is_boss):
                    return
                if verify_roster and self._check_roster_exhaustion(tb, units):
                    return
                context = self._team_row_context(units, boss, weights)
                if s.page == "dlg_team" and is_boss and self._boss_teams() > 1 and not self.joint_boss_disabled:
                    if not self._allocate_joint_boss(tb, units, context, weights):
                        self._joint_boss_fallback("scan_or_allocation")
                        return
                    joint = self.joint_boss_scan
            if joint is not None:
                units, context, weights = joint["rows"][boss]
            if self.attempt and (not is_boss or boss == 1) and not tb.get("retry_logged"):
                failed = sorted(self._failed_signatures(relay=self._multi_boss()))
                excluded = [" → ".join("、".join(team) for team in formation) for formation in failed]
                r.log.say(f"      第 {self.attempt} 次重打。排除已败阵容"
                          + ("：" + "；".join(excluded) if excluded else "：没有可完整确认的同队数败阵") + "。")
                r.log.event("retry_exclusions", n=self.battles + 1, attempt=self.attempt, formations=failed)
                tb["retry_logged"] = True
            try:
                relay = self._combined_relay(joint, boss) if is_boss else RelayStatus.INACTIVE
            except (journey_combined.Unavailable, AD.Incomparable, MZQInputError) as exc:
                self._retry_model_scan(str(exc), relay=True)
                return
            if relay is RelayStatus.INPUTS and joint and joint.get("task_missing"):
                # 接力名单也漏人时先重建一次队伍占用，不能一直用名单重扫代替敌方重读。
                if (len(units) < (self.hud.get("chars") or 0)
                        and getattr(self, "_model_scan_key", None) != (self.battles, self.attempt, self._boss_teams())):
                    self._retry_model_scan("接力名单与地图人数不一致", relay=True)
                else:
                    self._retry_enemy_task(s)
                return
            if relay is RelayStatus.PENDING:
                r.pause(0.25 if getattr(self, "_waiting_combined_review", False) else 0.06)
                return
            if relay is RelayStatus.RECOVERING:
                return
            combined_relay = relay is RelayStatus.READY
            if self._multi_boss() and self.combined_policy is not None and not combined_relay:
                reason = (joint or {}).get("combined_skip_reason", "未获得完整的 L1/L2 接力方案")
                self._retry_model_scan(reason, relay=True)
                return
            if self.mzq_relay_required and not self.attempt and not combined_relay:
                reason = (joint or {}).get("combined_skip_reason", "未能建立完整的接力编队输入")
                r.log.event("combined_relay_inputs_missing", n=self.battles + 1, teams=self._boss_teams(),
                            scanned=len(units), expected=self.hud.get("chars"))
                raise Halt("接力" + reason + "，请检查编队画面。")
            if joint is not None and boss not in joint["plans"]:
                self._joint_boss_fallback("scan_or_allocation")
                return
            profile, tweak2, side, targets, tries, lost, why_retry = context
            if not is_boss:
                self.roster = ST.roster_counts(units)
                self.recruit_side = ST.roster_side(units)
            self.roster_tags = set().union(*[u.tags for u in units]) if units else set()
            self.unknown_joins = 0
            self.roster_heal = any(ST.can_heal(u) for u in units)
            if not named and (not is_boss or boss == 1):  # 编队页实际扫描到的人
                seen_units = {u.name: (u.attr, u.kind) for u in units if u.name}
                if (joint is None and not self.full_tabs and len(seen_units) == len(units)
                        and len(seen_units) == self.hud.get("chars")):
                    self.run_units = seen_units
                else:
                    self.run_units.update(seen_units)
                self.run_unnamed = [(u.attr, u.kind) for u in units if not u.name]
            if road:
                swapped = False
            elif joint is None:
                plan, swapped = ST.choose_new_team(units, self.battle_kind, self.weak, self.attempt, lost=lost,
                                                   tweak=tweak2, side=side, targets=targets, profile=profile)
            else:
                plan = joint["plans"][boss]
                swapped = False
                tb["joint"] = True
            rule_team = tuple(u.name for u in plan.team)
            if swapped:
                why_retry = (why_retry + "；" if why_retry else "") + "排出来的队和输过的那一队一模一样，换了人再排"
            protection_retry = bool(tries and tries[-1].get("how") == "protection")
            limits = ST.lineup_violations(plan.team, side, tweak2)
            requires_heal = ("heal" in set(tweak2.get("need") or ()) | set(tweak2.get("always") or ()))
            healer_count = min(sum(ST.can_heal(u) for u in plan.team), tweak2.get("heal_min") or tweak2.get("heals") or 1)
            reserved = ({joint_boss.card_key(u) for number, other in joint["plans"].items() if number != boss
                         for u in other.team} if joint is not None else set())

            def accept(team):
                if is_boss:
                    return not any(joint_boss.card_key(u) in reserved for u in team)
                gaps = ST.lineup_violations(team, side, tweak2)
                return (not any(joint_boss.card_key(u) in reserved for u in team)
                        and all(gap <= cap for gap, cap in zip(gaps, limits))
                        and (not requires_heal or sum(ST.can_heal(u) for u in team) >= healer_count))

            if self.battle_kind == "normal":
                tb["road_previous"] = self._road_prior_names(units, members)
            try:
                waiting, combined = ((False, plan) if combined_relay else
                                     self._combined_lineup(tb, units, plan, tweak2, targets, side=side))
            except (journey_combined.Unavailable, AD.Incomparable, MZQInputError) as exc:
                self._retry_model_scan(str(exc), relay=combined_relay)
                return
            if waiting:
                r.pause(0.25 if getattr(self, "_waiting_combined_review", False) else 0.06)
                return
            if self.combined_policy is not None:
                decision = joint if combined_relay else tb
                if decision.get("task_missing"):
                    self._retry_enemy_task(s)
                    return
                if combined is None or (decision.get("team_source") != "l1l2"
                                        and decision.get("team_judge") != "mzq"):
                    self._retry_model_scan(decision.get("lineup_error") or "没有经模型核对的可用阵容", relay=combined_relay)
                    return
            est = None
            team_source, team_judge = "rules", None
            if combined is not None:
                plan = combined
                selection = joint if combined_relay else tb
                team_source = selection.get("team_source", "offline")
                team_judge = selection.get("team_judge")
            elif self._mzq_enabled() and (not protection_retry or is_boss):
                est = self._estimate(units, plan, tweak2, side, lost=lost, targets=targets, accept=accept)
            if self.attempt and not self._multi_boss():
                failed = self._failed_signatures(relay=False)
                if all(u.name for u in plan.team) and self._proposal_signature([u.name for u in plan.team], False) in failed:
                    if self.combined_policy is not None:
                        self._retry_model_scan("阵容与实战败队重复", relay=False)
                        return
                    old = {frozenset(row[0]) for row in failed}
                    alternative = ST.choose_team(units, self.battle_kind, self.weak, self.attempt, exclude_teams=old,
                                                 tweak=tweak2, side=side, targets=targets, profile=profile)
                    if len(alternative.team) != len(plan.team):
                        team = next((team for team in combinations(ST.distinct_units(units), len(plan.team))
                                     if not ST.has_dup(team) and frozenset(u.name for u in team) not in old), None)
                        if team is not None:
                            alternative = ST.plan_of(units, team, profile, self.weak, tweak2, targets)
                    if len(alternative.team) != len(plan.team):
                        raise Halt("重打没有可确认的未试阵容，请手动检查编队。")
                    plan, swapped = alternative, True
                    why_retry = "规则按败队名单另选阵容"
                    team_source, team_judge = "rules", None
            self.last_est = None
            if est is not None:
                rule_names = [u.name for u in plan.team]
                if est["pick"] is not None and not accept(est["pick"]):
                    est["lines"].append("        估算队未达到原队的前排保护、治疗或物魔要求，沿用规则队。")
                    est["event"]["kept_rule"] = True
                elif est["pick"] is not None:
                    plan = ST.plan_of(units, est["pick"], plan.profile, self.weak, tweak2, targets)
                    team_judge = "mzq"
                    if joint is not None:
                        joint["plans"][boss] = plan
                    why_retry = (why_retry + "；" if why_retry else "") + "MZQ 比较通关、减员和耗时后换队"
                self.last_est = est["event"]
                for line in est["lines"]:
                    r.log.say(line)
                r.log.event("estimate", n=self.battles + 1, battle=self.battle_kind, enemy=self.enemy, attempt=self.attempt,
                            team_no=boss or 1, rule=rule_names, **est["event"])
            tb["plan"] = plan
            tb["model_checked"] = combined is not None and (team_source == "l1l2" or team_judge == "mzq")
            if not tb.get("named_direct") and joint is None and (combined is not None or team_judge == "mzq"):
                tb["verify_members"] = True
            if named == "named-roster":
                r.log.event("named_roster_apply", named=len(units), battle=self.battle_kind, attempt=self.attempt,
                            team_no=boss or 1, add=len(plan.add), drop=len(plan.drop))
                r.log.say(f"      已核实全部 {len(units)} 名角色，跳过 5 页签全扫，直接按目标页签编队。")
            rule_based = team_source in {"rules", "replacement"}
            if rule_based:
                outside = [unit.name for unit in units if unit.unlisted]
                if outside:
                    r.log.say("      使用借用能力档：" + "、".join(outside) + "；上场：" + ("、".join(unit.name for unit in plan.team if unit.unlisted) or "无"))
            tabs_order = {t: i for i, t in enumerate(tb["tabs"])}
            by_tab = lambda u: (tabs_order.get(u.key[0], 0), u.key[1])           # noqa: E731  同一个页签、同一屏里的放一起点，少翻
            tb["queue"] = [("drop", u) for u in sorted(plan.drop, key=by_tab)] + [("add", u) for u in sorted(plan.add, key=by_tab)]
            def show(u: ST.Unit) -> str:
                base = f"{CD.ROLE_CN[u.role]}/{CD.ATTR_CN[u.attr]}"
                lanes = ST.damage_sides(u, tweak2)
                if lanes:
                    base += "/" + "或".join("物理" if lane == "phys" else "魔法" for lane in lanes)
                mark = "、".join([ST.TAG_CN.get(t, t) for t in sorted(u.tags)]
                                + ([HIT_CN[u.hit]] if u.hit in HIT_CN and u.kind in ST.DAMAGE else [])
                                + (["有奶"] if ST.can_heal(u) and u.kind != "heal" else [])
                                + ([f"按{ROLE_NAMES[u.func]}用"] if u.func and u.func != u.role else []))
                mark = mark or ("有效效果" if u.effective else "")
                return (f"{u.name}[{base}]" if u.name else base) + (f"（{mark}）" if mark else "")

            self.recruit_team = [(u.name, u.role, u.attr) for u in plan.team]
            self.recruit_win = False
            self.last_team = [u.name or f"{CD.ROLE_CN[u.role]}/{CD.ATTR_CN[u.attr]}" for u in plan.team]
            self.last_roles = {u.name: u.kind for u in plan.team if u.name}
            self.team_guard_tweak = tweak2
            front = ST.front_guard(plan.team, tweak2)
            self.last_front = (front.name, ST.tank_score(front, (tweak2.get("hits") or {}).get("type"))) if front and front.kind != "tank" else None
            # 这一队带着哪种保命的人（打输了要用：已经带了还那样倒，下一次就不能只是“带一个”）
            self.last_had = (["tank"] if front else []) + (["heal"] if any(ST.can_heal(u) for u in plan.team) else [])
            if boss == 1:
                self.boss_lineups.clear()
            named = sum(1 for u in units if u.name)
            vs = f"打{self.enemy}，" if self.enemy else ""
            mech = (tweak2 or {}).get("mech")
            source_label = TEAM_SOURCE_CN.get(team_source, team_source)
            if team_judge == "mzq":
                source_label += "，MZQ 试打选定"
            elif est is not None:
                source_label += "，MZQ 已试打，保留规则队"
            else:
                source_label += "，跳过 MZQ" if self.battle_kind == "normal" else "，未经 MZQ 裁决"
            if team_source == "rules" and team_judge != "mzq":
                source_label += f"；{PROFILE_CN[plan.profile]}"
            if rule_based:
                if plan.side:
                    source_label += f"，{ST.SIDE_CN[plan.side]}"
                if self.targets in ST.TARGETS_CN:
                    source_label += f"；{ST.TARGETS_CN[self.targets]}"
                if plan.concept:
                    source_label += f"；阵容特征：{plan.concept}"
            who = "、".join(show(u) for u in plan.team) if rule_based else "、".join(self.last_team)
            r.log.say(f"      名单 {len(units)} 人。这一场（{KIND_CN.get(self.battle_kind, self.battle_kind)}，{vs}第 {self.attempt + 1} 次打，"
                      f"{source_label}）带：{who}；要换下 {len(plan.drop)} 个、换上 {len(plan.add)} 个。"
                      + (f"名单里认得出名字的有 {named} 个。" if named else ""))
            if rule_based and "heal" in (tweak2.get("need") or []):
                hs = [u for u in plan.team if ST.can_heal(u)]
                r.log.say("      这一场要带奶：" + ("、".join(f"{u.name or CD.ROLE_CN[u.role]}" for u in hs)
                                              if hs else "名单里没有会给全队回血的人，带不了") + "。")
            if why_retry:
                r.log.say(f"      {why_retry}。")
            gap2 = float((tweak2 or {}).get("spread") or 0.0)
            near2 = ST.crowd(plan.team, gap2) if gap2 > 0 else None
            hits2 = (tweak2 or {}).get("hits") or {}
            if rule_based:
                if "tank" in set(tweak2.get("need") or ()) | set(tweak2.get("always") or ()):
                    if front:
                        r.log.say(f"      {front.name or CD.ROLE_CN[front.role]} 负责前排保护（基础站位 {front.pos}）。")
                    else:
                        r.log.say("      未确认这一队有符合要求的实际前排。")
                all_positions_known = bool(plan.team) and all(u.pos is not None for u in plan.team)
                if (tweak2 or {}).get("pack") and all_positions_known:
                    ps = sorted(u.pos for u in plan.team)
                    r.log.say(f"      这一关要站位集中（攻略：伤害看最前面的人和其他人离得多远）：这一队站位 {ps[0]}～{ps[-1]}，"
                              f"最前面的人和第二个人差 {ps[1] - ps[0] if len(ps) > 1 else 0}。")
                if gap2 > 0 and all_positions_known:
                    ps = sorted(plan.team, key=lambda u: u.pos)
                    r.log.say(f"      这一关要把站位拉开（攻略：一个人站最前面，其余的都放后排；它的大招打最前面的人和她周围）：最前面是 {ps[0].name}（站位 {ps[0].pos}），"
                              f"其余的人站位 {'、'.join(str(u.pos) for u in ps[1:])}"
                              + ("，都离她 %g 以上。" % gap2 if not near2 else f"；名单里凑不出四个离得够远的人，还有 {near2} 个人站在离她 {gap2:g} 以内。"))
                if plan.profile != "fast" and all_positions_known:
                    fr = min(plan.team, key=lambda u: u.pos)
                    if "selfharm" in fr.tags:
                        r.log.say(f"      前排 {fr.name} 有自损技能（扣自身血量或降低自身防御）。")
                    if hits2.get("n"):
                        hk = hits2.get("type") if hits2.get("type") in ST.SIDES else None
                        n = int(hits2["n"])
                        zone = sorted(plan.team, key=lambda u: u.pos)[:n]
                        hit_cn = {"phys": "物理", "magic": "魔法"}.get(hk, "")
                        r.log.say(f"      规则按最前面 {n} 个位置评估{hit_cn}耐久："
                                  + "、".join(f"{u.name or '？'}（耐久分 {ST.tank_score(u, hk):g}）" for u in zone) + "。")
                kept = [u.name for u in plan.team if u.name and self.run_wins.get(u.name)]
                if kept and plan.profile != "fast":
                    r.log.say(f"      这一队里这一局赢过的人：{'、'.join(f'{n}（{self.run_wins[n]} 场）' for n in kept)}。")
                if any(u.pvp for u in plan.team):
                    r.log.say(f"      注意：{'、'.join(u.name for u in plan.team if u.pvp)} 是纯竞技场用的角色，名单里没有别人可上才带的。")
            if self.full_tabs:
                r.log.say(f"      注意：「{'、'.join(TAB_CN[t] for t in sorted(self.full_tabs))}」页签往下翻了 {MAX_LIST_SCROLL} 屏还没到底，"
                          f"后面可能还有没看到的角色，这一场只从看到的人里挑。")
            if rule_based and eff_n > 0:
                tagged = sum(1 for u in units if want & u.tags)
                fielded = sum(bool(want & u.tags) or u.effective for u in plan.team)
                r.log.say(f"      对策效果标签：名单中识别到 {tagged} 名，当前阵容匹配 {fielded} 名。")
            r.log.event("team_plan", n=self.battles + 1, team_no=boss or 1,
                        source=team_source, judge=team_judge, mzq_trial=team_judge == "mzq" or est is not None,
                        decision_state=self._decision_state(units, joint is not None, tb.get("named_direct")),
                        battle=self.battle_kind, attempt=self.attempt, profile=plan.profile, weak=self.weak,
                        enemy=self.enemy, listed=len(units), tabs=tb["tabs"], screens=tb["screens"], team=[[u.role, u.attr] for u in plan.team],
                        names=[u.name for u in plan.team], named=named, side=plan.side, atks=[u.atk for u in plan.team],
                        targets=self.targets, hits=[u.hit for u in plan.team], pos=[u.pos for u in plan.team],
                        concept=plan.concept, heals=[ST.ability_score(u, "heal") for u in plan.team], mech=bool(mech),
                        stand_in=self.last_front[0] if self.last_front else None, front_lost=(tweak2 or {}).get("front_lost"),
                        had=list(self.last_had), swapped=swapped, pack=bool((tweak2 or {}).get("pack")), pvp=[u.name for u in plan.team if u.pvp],
                        spread=gap2 or None, crowd=near2, need_hit=(tweak2 or {}).get("need_hit"),
                        proven=[self.run_wins.get(u.name or "", 0) for u in plan.team], selfharm=[u.name for u in plan.team if "selfharm" in u.tags],
                        survival=[ST.tank_score(u, hits2.get("type")) for u in plan.team], hit_zone=dict(hits2) if hits2 else None,
                        tank_front=ST.tank_in_front(plan.team), lost_how=self.lost_how, tries=[t.get("how") for t in self.tries],
                        need=list(tweak2.get("need") or []), full_tabs=sorted(self.full_tabs),
                        add=len(plan.add), drop=len(plan.drop), roster=dict(self.roster), score=round(plan.score, 1),
                        effective=[sum(u.effective for u in units), sum(u.effective for u in plan.team)] if eff_n > 0 else None)
            tb.pop("road_plan", None)
            tb.pop("named_roster", None)
            tb["phase"] = "apply"

        if tb["phase"] == "apply":
            cur = CD.active_tab(s.img, is_boss)
            pend = tb["pending"]
            present = None
            if tb.get("named_direct"):
                present = self._road_members(members, tb["by_name"])
                if present is None:
                    self._named_rescan("unread_members")
                    return
                if pend:
                    act, u = pend
                    if (u.name in present) != (act == "add"):
                        tb["tries"] += 1
                        if tb["tries"] >= 4:
                            self._named_rescan("tap_unverified")
                        else:
                            r.pause(self.beat)
                        return
                    tb["pending"], tb["tries"], pend = None, 0, None
                    self.team_changed = True
            if pend is not None:
                act, u = pend
                tab = u.key[0]
                if cur != tab:
                    self._tap_tab(s, tb, tab, is_boss)
                    return
                card = self._find_card(s, tb, u)
                ok = card is not None and card.selected == (act == "add")
                if not ok and act == "add":
                    target_fp = tb["by_name"].get(u.name) if "by_name" in tb else tb["pool"][u.key[4]][2].fp
                    if any(member is not None and (CD.same_card(member.fp, target_fp) >= CD.FP_SAME or
                           (u.name and self.chars.identify(member.fp, member.role, member.attr)[0] == u.name)) for member in members):
                        ok = True
                        r.log.say("      已从成员栏头像确认上场，不重复点击。")
                if not ok:
                    tb["tries"] += 1
                    if tb["tries"] <= 3:             # 对勾要半秒左右才变：再等等
                        r.pause(0.4 * self.patience)
                        return
                    if tb["tries"] == 4 and card is not None and (not tb.get("joint") or not card.busy):
                        r.tap(s, card.tap_box, f"再点一次（刚才那一下{'没上场' if act == 'add' else '没下场'}）")
                        r.pause(self.beat)
                        return
                    if tb.get("joint"):
                        self._joint_boss_fallback("tap_unverified")
                        return
                    if tb.get("verify_members"):
                        self._model_team_rescan("tap_unverified", members)
                        return
                    r.log.shot(s.img, "team_tap_no_effect", png=True)
                    raise PageStall("编队角色点击后对勾一直没有变化")
                tb["pending"], tb["tries"] = None, 0
                self.team_changed = True
            if tb["queue"]:
                act, u = tb["queue"][0]
                tab = u.key[0]
                if tb.get("named_direct") and act == "drop":
                    card = present.get(u.name)
                    if card is None:
                        self._named_rescan("member_changed")
                        return
                    if r.tap(s, card.tap_box, f"成员栏下场：{u.name}") != "changed":
                        tb["queue"].pop(0)
                        tb["pending"] = (act, u)
                        self.team_changed = True
                    r.pause(self.beat)
                    return
                if act == "add" and n_mem >= CD.SLOTS:           # 队伍是满的：有名单上没看到的人占着位置，先请下去
                    if tb.get("named_direct"):
                        self._named_rescan("unexpected_full_row")
                        return
                    if tb.get("joint"):
                        self._joint_boss_fallback("unexpected_full_row")
                        return
                    slot = self._extra_member(members, tb["plan"])
                    if slot is None:
                        raise Halt("队伍已经满了，但是分不出该请谁下场，停下")
                    tb["clears"] += 1
                    if tb["clears"] > 8:
                        raise PageStall("编队成员反复点击未下场")
                    r.tap(s, members[slot].tap_box, f"成员栏第 {slot + 1} 个下场（{members[slot].text}，不在这一场的名单里）")
                    self.team_changed = True
                    r.pause(self.beat)
                    return
                if cur != tab:
                    self._tap_tab(s, tb, tab, is_boss)
                    return
                what = f"{CD.ROLE_CN[u.role]}/{CD.ATTR_CN[u.attr]}"
                card = self._find_card(s, tb, u)
                if card is None:                                 # 这张卡不在现在这一屏：翻到它那一屏去
                    if (tb.get("named_direct") and tab == "all") or not self._seek_card(s, tb, u, is_boss):
                        r.log.event("team_card_lost", role=u.role, attr=u.attr, name=u.name, act=act,
                                    tab=tab, team_no=tb.get("boss_tab"), seek=tb.get("seek"))
                        r.log.say(f"      未能唯一定位角色卡「{u.name or what}」，当前页签「{TAB_CN[tab]}」。")
                        if tb.get("named_direct"):
                            self._named_rescan("card_missing_or_ambiguous")
                            return
                        if tb.get("joint"):
                            self._joint_boss_fallback("card_missing_or_ambiguous")
                            return
                        r.log.shot(s.img, "team_card_lost", png=True)
                        if tb.get("verify_members"):
                            tb["missing_model_card"] = True
                        else:
                            r.log.say(f"      名单里找不到刚才看到的那张卡了（{u.name or what}），这一个不{'上' if act == 'add' else '下'}了，接着弄别的。")
                        tb["queue"].pop(0)
                        tb["seek"] = 0
                        tb.pop("seek_at", None)
                    return
                if tb.get("named_direct") and (card.busy or card.selected):
                    self._named_rescan("card_unavailable")
                    return
                if tb.get("joint") and (card.busy or card.selected):
                    self._joint_boss_fallback("card_unavailable")
                    return
                tb["seek"] = 0
                tb.pop("seek_at", None)
                box = (card.cx - 36.0, card.cy - 30.0, 72.0, 60.0)
                # 上场要“想一想”的只有这一队的第一个人（挑谁是一次想好的，后面几个是接着点）；想的时间从看到名单那一刻算起，
                # 排队伍、推演花掉的已经算在里面（Runner._react）
                first = act == "add" and not tb.get("added")
                if r.tap(s, box, f"{'上场' if act == 'add' else '下场'}：{what}", think=first) != "changed":
                    tb["queue"].pop(0)
                    tb["pending"], tb["tries"] = (act, u), 0
                    if tb.get("named_direct"):
                        self.team_changed = True
                    if act == "add":
                        tb["added"] = int(tb.get("added", 0)) + 1
                r.pause(self.beat)
                r.settled = "dlg_team"               # 对勾盖上去的时间已经等过了：主循环下一眼不用再多看一次
                return
            tb["phase"] = "done"

        # ---- 队伍定了：自动装备，然后开打（首领战是翻到下一队） ----
        if fill and self.combined_policy is not None and not tb.get("model_checked"):
            self._retry_model_scan("当前队伍缺少 L1/L2 提名记录", relay=is_boss)
            return
        if tb.get("named_direct"):
            actual = self._road_members(members, tb["by_name"])
            if actual is None or set(actual) != {u.name for u in tb["plan"].team}:
                self._named_rescan("member_bar_mismatch")
                return
        if tb.get("joint") and not self._joint_members_match(tb, members):
            tb["verify_waits"] = tb.get("verify_waits", 0) + 1
            if tb["verify_waits"] <= 3:
                r.pause(self.beat)
            else:
                self._joint_boss_fallback("member_bar_mismatch")
            return
        if tb.get("verify_members") and not self._joint_members_match(tb, members):
            reason = "card_missing_or_ambiguous" if tb.get("missing_model_card") else "member_bar_mismatch"
            self._model_team_rescan(reason, members)
            return
        if fill and n_mem == 0:
            if self._team_empty_again(s):
                return
            raise Halt("队伍编组里一个能上场的角色都没有" + self._no_cards_why(s))
        self.team_empty = 0
        if fill and self.team_changed and not self.equip_done and self.auto_equip:
            self._tap_wait(s, BOX["team.equip"], "特别装备（队伍换过人，重新自动装备一次）")
            return
        if is_boss:
            note = f"{n_mem} 人" if fill else "留空"
            self._faces(s, boss_tab=boss, members=members)
            if self.attempt and boss == self._boss_teams():
                teams = [self.boss_lineups.get(n, {}).get("team") or [] for n in range(1, boss + 1)]
                if self._proposal_signature(teams, True) in self._failed_signatures(relay=boss > 1):
                    raise Halt("实际首领编队与已败阵容相同，请手动检查编队。")
            self._advance_boss_team(s, boss, note)
            return
        label = f"战斗开始（{n_mem} 人）"
        self._faces(s, members=members)
        confirmed_names = [name for name in self.face_names if name]
        if self.attempt and len(confirmed_names) == n_mem:
            if self._proposal_signature(confirmed_names, False) in self._failed_signatures(relay=False):
                raise Halt("实际编队与已败阵容相同，请手动检查编队。")
        if r.tap(s, BOX["team.start"], label) != "changed":
            self.fighting = True
            r.wait_leave(s.page)

    @staticmethod
    def _extra_member(members: list, plan: ST.TeamPlan | None) -> int | None:
        """成员栏里哪一个不在打算带的 5 个人里（按 职能 + 属性 对）。都对得上就返回最左边那个。"""
        left: dict[tuple, int] = {}
        for u in (plan.team if plan else []):
            if u.selected:
                left[(u.role, u.attr)] = left.get((u.role, u.attr), 0) + 1
        for i, m in enumerate(members):
            if m is None:
                continue
            sig = (m.role, m.attr)
            if left.get(sig, 0) > 0:
                left[sig] -= 1
            else:
                return i
        return next((i for i, m in enumerate(members) if m is not None), None)

    def _learn_join(self, s: Seen) -> bool:
        """「角色加入」：把每一行的名字读下来，和小头像一起记进头像库。返回 False = 名字还没读全，等一下再读。"""
        r = self.r
        if not ocr.available():
            return True
        rows = CD.join_rows(s.img)
        reads = [self.chars.read_name(s.img, row["name_box"], ink="dark") for row in rows]      # 对话框里是白底深色字
        raw = [g["raw"] for g in reads]
        got = [(row, g["name"]) for row, g in zip(rows, reads)]                                 # 只认正式名单里有的名字
        if (not rows or any(not n for _row, n in got)) and self.join_tries < 2:      # 对话框还在弹出来，字没显示全
            self.join_tries += 1
            r.pause(0.4 * self.patience)
            return False
        signature = tuple(name for _, name in got)
        if signature != self.join_seen:
            self._record_join_rows(s, rows, got, reads, raw)
            self.join_seen = signature
            self.join_tries = 0
        if CD.join_more_below(s.img) and self.join_scrolls < 5:
            self.join_scrolls += 1
            r.swipe(s, (760, 470), (760, 343), "向下看其余加入角色", duration=0.45, hold_end=0.20)
            r.pause(self.beat)
            return False
        return True

    def _record_join_rows(self, s, rows, got, reads, raw):
        r = self.r
        out = []
        for row, name in got:
            how = self.chars.learn(name, row["fp"]) if name else "skip"
            out.append([name, how])
            if name and name not in self.run_units:  # 这一局多了谁（属性按资料站的；职能等下一次编队看名单时补上）
                self.run_units[name] = (self.chars.attrs.get(name), self.chars.role_as(name))
                self.roster_heal = self.roster_heal or self.chars.heal(name) >= 1
        self.chars.resolve_sightings()               # 「读角色」里还分不出版本的头像，这下可能对上了
        self.chars.save()
        ok = [n for n, _h in out if n]
        if ok:
            new = [n for n, h in out if h == "new"]
            r.log.say(f"      加入的角色：{'、'.join(ok)}" + (f"（头像库新认识 {len(new)} 个，现在一共 {len(self.chars.names())} 个）" if new else ""))
        if len(ok) < len(rows):
            self.unknown_joins += len(rows) - len(ok)
            guess = [g["guess"] for g in reads if not g["name"] and g["guess"]]
            r.log.shot(s.img, "join_name_unread", png=True)
            r.log.say(f"      「角色加入」里有 {len(rows) - len(ok)} 行名字没认出来"
                      + (f"（读到 {'、'.join(guess)}，未匹配名单。新角色可在「其他 → 更新角色资料」更新名单）" if guess else "") + "，画面已存下来。")
        r.log.event("joined", names=out, rows=len(rows), raw=raw)

    def _recruit_names(self, s: Seen, cards: list, offsets=(0, 0, 0)) -> list:
        """招募三选一：优先比对头像，读字补充未识别的卡。"""
        names = []
        for i, (c, offset) in enumerate(zip(cards, offsets, strict=True)):
            portrait, score = self.chars.identify(c.fp, c.role, c.attr)
            if portrait and score >= CH.SAME_SIGHT:
                names.append(portrait)
                continue
            name = self.chars.read_name(s.img, CD.recruit_name_box(i, offset), ink="dark", lines=2)["name"]
            if name and c.fp is not None:
                self.chars.learn(name, c.fp, c.role, c.attr)
            names.append(name or portrait)
        return names

    def _retries(self) -> int:
        """这一场打输以后最多再打几次：对策表里给这个敌人单独写了次数就用它（比如美空：攻略说打一两次不过就撤）。"""
        n = (self.tweak or {}).get("retries")
        return self.defeat_retries if n is None else max(0, min(int(n), self.defeat_retries))

    def _read_enemy(self, s: Seen) -> bool:
        """「战斗准备」：认一下是哪个敌人，查对策表。返回 False = 名字还没显示出来，等一下再来。"""
        r = self.r
        if not self.enemy_done and self.team_mode == "role":
            # 页面中间有一条血条 = 一个大敌人；没有 = 一排敌人站开（普通战的小怪、带小怪的首领、装置那几组）
            self.targets = "single" if EN.has_name_bar(s.img) else "multi"
            if self.battle_kind == "normal":
                self.road_lineup = EN.road_lineup_signature(s.img)
                self.enemy_levels, self.enemy_max_hp = EN.ready_panel(s.img, single=self.targets == "single")
                if getattr(self, "combined_policy", None) is not None:
                    self.road_enemy_count = 1 if self.targets == "single" else EN.road_enemy_count(s.img)
                self.enemy_done = True
        if self.enemy_done or self.team_mode != "role" or self.battle_kind not in ("extreme", "boss"):
            return True
        got = EN.read_enemy(r.book, s.img, self.counters)
        while got["bar"] and not got["name"] and self.enemy_tries < 2:   # 血条有了、名字没认出来：可能画面还在淡入，等一下再看
            self.enemy_tries += 1
            r.pause(0.4 * self.patience)
            again = r.observe()
            if again.page != s.page:
                return False
            s = again
            got = EN.read_enemy(r.book, s.img, self.counters)
        self.enemy_done = True
        self.enemy = got["name"]
        self.learning_enemy = EN.learning_name(got)
        if not self.enemy and self.battle_kind == "boss":        # 首领战的页面上没认出来：开局点进度条看过这一局的首领是谁，用那个
            index = 0 if self.area <= 3 else 1
            known = self.bosses[index] if self.area else None
            trusted = getattr(self, "scout_learning", {}).get(index, known)
            if known and (known in self.counters or trusted == known):
                self.enemy, got = known, {**got, "name": known, "how": "scout"}
                self.learning_enemy = trusted
                r.log.say(f"      首领战的页面上认不出是谁，开局看过这一局的{'区域 3 首领' if self.area <= 3 else '最终首领'}是 {known}，按它来。")
                if not got["bar"]:
                    r.log.shot(s.img, "enemy_lineup")            # 画面留一张，之后补上按画面认
        if self.learning_enemy or getattr(self, "combined_policy", None) is not None:
            self.enemy_levels, self.enemy_max_hp = EN.ready_panel(s.img, single=got["bar"])
            if getattr(self, "combined_policy", None) is not None:
                self.road_enemy_count = 1 if got["bar"] else EN.road_enemy_count(s.img)
            if self.learning_enemy and self.advisor is not None:
                self.enemy_stage = self._observed_stage()
        self.tweak = self._enemy_guide(self.enemy)
        self.targets = (self.tweak or {}).get("targets") or ("single" if got["bar"] else "multi")      # 对策表里写了的（多部位、带小怪）以表为准
        self.weak = CD.weak_attr(r.book, s.img) if got["bar"] else None           # 名字那一栏“弱点”后面有属性图标就是它怕的属性（一条横线 = 没有）
        if self.weak:
            r.log.say(f"      已识别敌方弱点为{CD.ATTR_CN[self.weak]}属性。")
        kind = KIND_CN.get(self.battle_kind, self.battle_kind)
        if self.tweak:
            r.log.say(f"      敌人：{self.enemy}（{kind}）。对策参考：{self.tweak.get('guide', '')}")
        elif got["bar"]:
            r.log.shot(s.img, "enemy_unknown", png=True)
            seen = f"读到的字是“{got['text']}”" if got["text"] else "名字没读出来"
            r.log.say(f"      这个敌人（{kind}）未匹配到对策资料（{seen}）。已保存敌阵画面。")
        elif self.battle_kind == "extreme" and self.unseen_group:
            # 极难格子里的一排敌人 = 六组“装置 + 几个角色”里的一组，或者带一个装置的蜂后 / 美空。2026-11-27 傍晚起这些都有模板；
            # 还是认不出时按“要范围输出”排，不用什么都不管的默认打法（2026-11-27：玩家在区域 5 遇到带回复的那一组，上了一队打单体的，打到时间到）
            self.tweak = dict(self.unseen_group)
            self.targets = self.tweak.get("targets") or self.targets
            r.log.shot(s.img, "enemy_lineup")
            r.log.say(f"      这一场（{kind}）未确认具体敌阵。规则对照候选偏向范围输出，仍由 L1/L2 提名。已保存敌阵画面。")
        else:
            r.log.shot(s.img, "enemy_lineup")
            r.log.say(f"      这一场（{kind}）未确认具体敌阵。已保存敌阵画面。")
        r.log.event("enemy", battle=self.battle_kind, name=self.enemy, learning_name=self.learning_enemy,
                    how=got["how"], text=got["text"], bar=got["bar"], levels=self.enemy_levels,
                    maximum_hp=self.enemy_max_hp, stage=self.enemy_stage, area=self.area,
                    arena=self.arena_event, enemy_count=self.road_enemy_count)
        return True

    def _restart_after_mzq(self, reason):
        self.want_retreat = self.restart = True
        self.why_retreat = reason
        self.r.log.say(f"      {reason}，撤退重开。")
        self.r.log.event("combined_retreat", n=self.battles + 1, area=self.area, battle=self.battle_kind, reason=reason)

    def _can_escalate_relay(self, names):
        return (self.battle_kind == "boss" and self.area in (3, 5) and len(set(names)) >= 10
                and (self.area == 5 or not self.reroll["boss3_single"]))

    def _recover_mzq_lineup(self, reason, names):
        if self._can_escalate_relay(names):
            self._switch_mzq_relay(2, reason)
        else:
            self._restart_after_mzq(reason)

    def _recover_mzq_relay(self, reason, *, roster_size=None):
        available = roster_size if roster_size is not None else self.hud.get("chars")
        if self._boss_teams() == 2 and (available or 0) >= 15:
            self._switch_mzq_relay(3, reason)
        else:
            self._restart_after_mzq(reason)

    def _switch_mzq_relay(self, count, reason):
        self.boss_extra = count - self._boss_teams_base()
        self.mzq_relay_required = True
        self.boss_preview = None
        self._prepare_boss_teams()
        self.tb = None
        self.r.log.say(f"      {reason}，改试{RELAY_COUNT_CN[count]}接力。")
        self.r.log.event("combined_escalate_relay", n=self.battles + 1, area=self.area, teams=count, reason=reason)

    def _replacement_lineups(self, opening, units, rule, tweak, targets, side, eligible, proposals):
        actors = {opening.names[uid]: (uid, label) for uid, label in opening.state["roster"]}
        size = min(5, len(units))
        pool = [u for u in units if u.name in eligible]
        if len(pool) < size:
            return
        tried = {frozenset(names) for names, _ in proposals.values()}
        tried.update(frozenset(names[0]) for names in self._failed_signatures(relay=False))
        initial = [u.name for u in rule.team if u.name in eligible]
        if len(initial) == size and frozenset(initial) not in tried:
            tried.add(frozenset(initial))
            yield initial, [actors[name] for name in initial]
        for _ in range(3):
            plan, _ = ST.choose_new_team(pool, self.battle_kind, self.weak, getattr(self, "attempt", 0), lost=tried, tweak=tweak,
                                         side=side, targets=targets, profile=rule.profile)
            names = [u.name for u in plan.team]
            if len(names) != size or frozenset(names) in tried:
                break
            tried.add(frozenset(names))
            yield names, [actors[name] for name in names]
        ranked = list(dict.fromkeys([*initial, *(u.name for u in pool)]))
        for names in combinations(ranked, size):
            if frozenset(names) not in tried:
                yield names, [actors[name] for name in names]

    def _combined_rf_verdicts(self, state, teams, opening, *, relay):
        try:
            if "rf_probe" not in state:
                state["rf_probe"] = self.advisor.probe_missing_rf(teams, opening.stage, opening.mods, relay=relay)
                if state["rf_probe"] is not None:
                    state["rf_started"] = time.monotonic()
                    state["until"] = max(state.get("until", 0), state["rf_started"] + MZQ_DECISION_TIMEOUT)
            job = state["rf_probe"]
            if job is None:
                state.pop("rf_probe")
                return {}
            if not job.done():
                return None
            state.pop("rf_probe")
            verdicts = job.result()
        except AD.mzq_service.RFProbeTimeout as exc:
            self.r.log.event("combined_rf_probe_skip", reason=str(exc), relay=relay, status="timeout",
                             elapsed=round(time.monotonic() - state["rf_started"], 2))
            raise
        except Exception as exc:
            self.r.log.event("combined_rf_probe_skip", reason=str(exc), relay=relay)
            raise AD.Incomparable(f"MZQ 动作对照失败：{exc}") from exc
        verified = [rule for rule, proved in verdicts.items() if proved]
        unverified = [rule for rule, proved in verdicts.items() if not proved]
        self.r.log.event("combined_rf_probe", verified=verified, unverified=unverified, relay=relay)
        if verified:
            self.r.log.say(f"      MZQ 动作对照通过，补录 {len(verified)} 项国服技能替换。")
        return verdicts

    def _road_prior_names(self, units, members):
        """Use the member bar, never infer occupants from the planned team."""
        if (self.battle_kind != "normal" or self.attempt or self.tries or self.battles < 1
                or self.unknown_joins or self.run_unnamed or len(members) != 5):
            return ()
        count = sum(m is not None for m in members)
        if count != 5 and not (count == 3 and self.area == 1 and self.battles == 1):
            return ()
        seen = self._road_members(members, {})
        if not seen or set(seen) != {u.name for u in units if u.selected}:
            return ()
        if count == 3 and (len(self.last_team) != 3 or set(self.last_team) != set(seen)):
            return ()
        return tuple(sorted(seen))

    def _combined_lineup(self, tb, units, rule, tweak, targets, *, side=None):
        policy = getattr(self, "combined_policy", None)
        if policy is None or self._multi_boss():
            return False, None
        stage = self._combined_stage(policy)
        task_area = self._task_area(stage)
        # V5.3 同规模普通敌阵在三区至五区的怪物组合一致。实机后两区也会显示 Lv.380。
        # 只借用同等级的整组候选，绝不把它当作已确认的任务。
        if (stage is None and self.battle_kind == "normal" and self.area in (4, 5)
                and getattr(self, "road_enemy_count", None) in (3, 4, 5)
                and 2 <= len(self.enemy_levels) <= self.road_enemy_count and set(self.enemy_levels) == {380}):
            candidates = policy.road_tasks(3, self.road_enemy_count, self.enemy_levels)
            if len(candidates) > 1:
                task_area, stage = 3, candidates
        # 普通战人数或等级误读时，重扫己方名单无法改变敌方读数。
        area_estimate = stage is None and self.battle_kind == "normal" and self.area in (1, 2, 3, 4, 5)
        if area_estimate:
            stage = policy.road_tasks(self.area, None, ()) or None
        tb["task_missing"] = stage is None
        names, mods = self._combined_inputs(units)
        if stage is None or mods is None or self.advisor is None:
            if not tb.get("combined_missing"):
                missing = [label for label, valid in (("任务", stage is not None), ("可编队名单", bool(names)),
                                                       ("遗物", mods is not None or not names),
                                                       ("账号输入", self.advisor is not None))
                           if not valid]
                reason = "开战输入尚未确认。" + "、".join(missing)
                tb["lineup_error"] = reason
                self.r.log.say(f"      L1/L2 与 MZQ 跳过。{reason}。")
                self.r.log.event("combined_skip", n=self.battles + 1, area=self.area, stage=stage,
                                 reason=reason, enemy_levels=self.enemy_levels,
                                 enemy_count=getattr(self, "road_enemy_count", None), battle=self.battle_kind)
                tb["combined_missing"] = True
            return False, None
        if (self.battle_kind == "normal" and not self.attempt and not self.tries
                and not area_estimate and task_area == self.area and tb.get("road_previous")
                and isinstance(stage, tuple) and len(stage) > 1
                and not mods.get("offline_partial_roster") and "verified_relics" in mods):
            mods = dict(mods, road_previous=tb["road_previous"], road_battle=self.battles + 1)
        borrowed = frozenset(u.name for u in units if u.unlisted and u.name in names)
        evidence = policy.evidence_key(self.advisor, names)
        key = journey_combined.fingerprint((self.battles, self.attempt, self.area, stage, area_estimate,
                                            names, sorted(borrowed), mods, evidence))
        saved = tb.get("combined")
        if saved is None or saved[0] != key:
            eligible = None
            if (self.took_over and self.battle_kind == "extreme"
                    and not isinstance(stage, tuple) and "verified_relics" in mods
                    and not mods.get("offline_partial_roster")
                    and self._mzq_enabled()):
                until = tb.setdefault("combined_eligibility_until", time.monotonic() + MZQ_DECISION_TIMEOUT)
                try:
                    startup = AD.mzq_service.prewarm()
                    if startup is not None and not startup.done() and time.monotonic() < until:
                        self._waiting_combined_review = True
                        return True, None
                    if startup is not None:
                        startup.result(timeout=0)
                    valid, excluded = self.advisor.review_eligible(names, stage, mods, relay=False)
                    if excluded and len(valid) >= 5:
                        eligible = valid
                        self.r.log.say(f"      {len(excluded)} 名角色暂无法用 MZQ 核验，L1/L2 从其余 {len(valid)} 人中选队。")
                        self.r.log.event("combined_nomination_eligible", n=self.battles + 1, stage=stage, excluded=excluded)
                except (AD.Incomparable, AD.mzq_service.MzqError, OSError, MZQInputError) as exc:
                    self._pause_mzq_on_error(exc)
                    self.r.log.event("combined_nomination_eligible_skip", n=self.battles + 1, stage=stage, reason=str(exc))
            if saved is not None and saved[2] is not None:
                saved[2].cancel()
            try:
                opening = policy.capture(self.advisor, names, borrowed, stage, self.battle_kind, task_area, mods)
                if area_estimate:
                    opening.state.update(partial_inputs=True, road_area_estimate=True)
                    self.r.log.event("road_area_estimate", n=self.battles + 1, area=self.area,
                                     enemy_count=self.road_enemy_count, enemy_levels=self.enemy_levels,
                                     candidates=len(stage))
                    self.r.log.say(f"      普通战敌阵未匹配，L1/L2 按本区 {len(stage)} 个候选离线配队，跳过 MZQ。")
                if task_area != self.area and self.battle_kind == "extreme":
                    self.r.log.say(f"      斗技场敌阵匹配 {task_area} 区任务 {stage}，地图仍在 {self.area} 区。")
                elif task_area != self.area:
                    opening.state.update(partial_inputs=True, proxy_area=task_area)
                    self.r.log.say(f"      {self.area} 区普通战显示 Lv.380，借用三区同规模敌阵离线估算。")
                if self.battle_kind in ("extreme", "boss"):
                    opening = self._allow_unnamed_bench_review(opening, names, mods)
            except journey_combined.Unavailable as exc:
                tb["lineup_error"] = str(exc)
                self.r.log.event("combined_skip", n=self.battles + 1, area=self.area, stage=stage, reason=str(exc))
                self.r.log.say(f"      L1/L2 跳过。{exc}。")
                tb["combined"] = key, None, None
                return False, None
            self._report_lineup_inputs(names, opening)
            try:
                future = policy.nominate(opening) if eligible is None else policy.nominate(opening, eligible=eligible)
            except (RuntimeError, OSError) as exc:
                tb["lineup_error"] = f"单队提名提交失败：{exc}"
                return False, None
            tb["combined"] = saved = key, opening, future
        _, opening, result = saved
        if result is None:
            return False, None
        judge = (opening.stage is not None and not opening.state.get("partial_inputs")
                 and self._mzq_enabled())
        if not result.done():
            return True, None
        if not judge and self._mzq_enabled() and tb.get("combined_review_key") != key:
            reason = "任务未唯一确认" if opening.stage is None else self._partial_review_reason(mods, opening)
            self.r.log.say(f"      MZQ 跳过。{reason}，离线选队。")
            self.r.log.event("combined_review_skip", n=self.battles + 1, area=self.area, reason=reason)
            tb["combined_review_key"] = key
        if result.cancelled() or result.exception() is not None:
            reason = "L1/L2 提名取消" if result.cancelled() else str(result.exception())
            tb["lineup_error"] = reason
            self.r.log.event("combined_skip", n=self.battles + 1, area=self.area, stage=stage, reason=reason)
            return False, None
        answer = result.result()
        if not answer or not answer.get("team") or answer.get("source") != "l1l2":
            tb["lineup_error"] = "L1/L2 未返回可核对的提名"
            return False, None
        if projected := answer.get("projected_units"):
            self._report_inputs("单队按已读练度折算基础属性，技能窗口仍用参考值",
                                [opening.names[str(uid)] for uid in projected if str(uid) in opening.names])
        if self.attempt and not self._retry_proposals(opening, answer, relay=False, log=False):
            waiting, source, formation = self._combined_offline_retry(tb, key, opening)
            if waiting or not formation:
                if not waiting:
                    tb["lineup_error"] = "模型未提供未试阵容，无法确认全部可用阵容均已实战失败"
                return waiting, None
            answer = dict(answer, team=formation, source=source)
            if source != "l1l2" or not self._retry_proposals(opening, answer, relay=False, log=False):
                return False, None
        if judge:
            def alternatives(eligible, proposed):
                baseline = {u.name for u in rule.team}
                for proposal in self._replacement_lineups(opening, units, rule, tweak, targets, side, eligible, proposed):
                    yield ("rules" if self.attempt and set(proposal[0]) == baseline else "replacement"), proposal

            supplement = self.battle_kind in ("boss", "extreme") and len(opening.names) > 5
            try:
                waiting, picked = self._combined_mzq_choice(tb, key, opening, answer, alternatives=alternatives,
                                                            supplement=supplement)
            except NoMZQWin as exc:
                if not self.attempt:
                    self._recover_mzq_lineup(str(exc), names)
                    return True, None
                self.r.log.say(f"      第 {self.attempt} 次重打。{exc}，保留未实战过的模型候选。")
                waiting, picked = False, answer
            if waiting:
                return True, None
        else:
            picked = answer
        try:
            if picked["team"] is None:
                reason = (picked.get("errors") or {}).get("l1l2") or opening.state.get("l1_unavailable")
                raise journey_combined.Unavailable(reason or "L1/L2 无可用阵容")
            mapped = {u.name: u for u in units}
            team = [mapped[opening.names[str(uid)]] for uid, _ in picked["team"]]
            if len(team) != min(5, len(units)) or len({u.name for u in team}) != len(team) or picked["simulations"] != 0:
                raise ValueError("离线首选队伍人数、角色或推断方式有误")
            plan = ST.plan_of(units, team, rule.profile, self.weak, tweak, targets)
        except Exception as exc:
            self.r.log.event("combined_skip", n=self.battles + 1, area=self.area, stage=stage, reason=str(exc))
            self.r.log.say(f"      L1/L2 阵容不可用。{exc}。")
            return False, None
        requested = [u.name for u in plan.team]
        quest = opening.state.get("quest_id")
        tb.update(team_source=picked.get("source") or "offline", team_judge=picked.get("judge"))
        task_source = ("area_estimate" if opening.state.get("road_area_estimate") else
                       "proxy_area" if opening.state.get("proxy_area") else
                       "candidate_set" if opening.state.get("road_quests") else
                       "matched" if quest else "unknown")
        self.r.log.event("combined_plan", n=self.battles + 1, area=self.area, quest=quest,
                         task_source=task_source, battle=self.battle_kind, resumed=self.took_over,
                         wave=opening.state.get("wave"), enemy_count=getattr(self, "road_enemy_count", None)
                         if self.battle_kind == "normal" else None,
                         alpha_snapshot_id=opening.state.get("alpha_snapshot_id"),
                         unit_versions=opening.state.get("l1_state", {}).get("unit_versions"),
                         team=requested, opening=key, attempt=self.attempt,
                         source=picked.get("source"), judge=picked.get("judge"),
                         proposal_errors=picked.get("errors"), l1_win=picked.get("win"), l1_seconds=picked.get("seconds"),
                         possible_tasks=opening.state.get("road_quests"),
                         proxy_area=opening.state.get("proxy_area"), enemy_levels=self.enemy_levels,
                         partial_inputs=opening.state.get("partial_inputs", False), model_mzq_requests=0)
        return False, plan

    def _combined_offline_retry(self, tb, key, opening):
        saved = tb.get("combined_offline_reserves")
        if saved is None or saved[0] != key:
            if saved is not None:
                for future in saved[1].values():
                    future.cancel()
            ids = {name: uid for uid, name in opening.names.items()}
            tried = {frozenset(ids[name] for name in names) for (names,) in self._failed_signatures(relay=False)
                     if all(name in ids for name in names)}
            try:
                jobs = self.combined_policy.nominate_single_reserves(opening, ids.values(), tried)
            except (RuntimeError, OSError) as exc:
                raise journey_combined.Unavailable(f"替补提名提交失败：{exc}") from exc
            tb["combined_offline_reserves"] = key, jobs
        else:
            _, jobs = saved
        for source, job in jobs.items():
            if not job.done():
                return True, None, None
            try:
                formations = job.result()
            except Exception as exc:
                self.r.log.event("combined_reserve_skip", n=self.battles + 1, source=source, reason=str(exc))
                continue
            if formations:
                return False, source, formations[0]
        return False, None, None

    def _combined_battle_proposals(self, context, opening, answer, *, relay, log=True):
        def names(team):
            return [opening.names[str(uid)] for uid, _ in team]

        proposals = {}
        slot = "teams" if relay else "team"
        if formation := answer.get(slot):
            source = answer.get("source") or "l1l2"
            proposals[source] = ([names(row) for row in formation] if relay else names(formation), formation)
            if relay and source == "l1l2":
                for index, pair in enumerate(answer.get("relay_reserves", ()), 2):
                    proposals[f"l1l2_{index}"] = ([names(row) for row in pair], pair)
        if log:
            self.r.log.event("combined_battle_proposals", **context,
                             l1l2=proposals.get("l1l2", (None,))[0],
                             errors=answer.get("errors"), l1_panels=opening.state.get("l1_state", {}).get("panel_sources"))
        return proposals

    @staticmethod
    def _proposal_signature(names, relay):
        return tuple(tuple(sorted(row)) for row in (names if relay else [names]))

    def _failed_signatures(self, *, relay):
        if not getattr(self, "attempt", 0):
            return set()
        failed = set()
        count = self._boss_teams() if relay else 1
        for attempt in self.tries:
            if attempt.get("team_count", count) != count:
                continue
            if relay:
                rows = attempt.get("by_team", {})
                teams = [rows.get(n, {}).get("team") or [] for n in range(1, self._boss_teams() + 1)]
                if sum(bool(row.get("team")) for row in rows.values()) == len(teams) and all(len(set(team)) == 5 for team in teams):
                    failed.add(self._proposal_signature(teams, True))
            elif names := attempt.get("team"):
                failed.add(self._proposal_signature(set(names), False))
        return failed

    def _read_retry_enemy_hp(self, img):
        # Match the fraction on the same preparation panel used for stage identification.
        if not self.enemy_max_hp or not EN.has_name_bar(img):
            return None
        crop = to_norm(img)[370:460, 95:1190]
        pairs = set()
        for raw, _, confidence in ocr.read_items(crop):
            if confidence < .9:
                continue
            text = re.sub(r"[\s,]", "", unicodedata.normalize("NFKC", raw))
            if match := re.fullmatch(r"(\d+)/([1-9]\d{4,})", text):
                current, maximum = map(int, match.groups())
                if current <= maximum == self.enemy_max_hp:
                    pairs.add((current, maximum))
        return next(iter(pairs)) if len(pairs) == 1 else None

    def _retry_proposals(self, opening, answer, *, relay, log=True):
        context = dict(n=self.battles + 1, area=self.area, attempt=self.attempt, relay=relay)
        proposals = self._combined_battle_proposals(context, opening, answer, relay=relay, log=log)
        failed = self._failed_signatures(relay=relay)
        return {source: proposal for source, proposal in proposals.items()
                if self._proposal_signature(proposal[0], relay) not in failed}

    def _relay_hp_caps(self, opening):
        caps = self.combined_policy.reference["relay"].get(str(opening.state["quest_id"]))
        if caps is None and self.area == 3:
            try:
                caps = self.advisor.inputs.relay_caps(opening.stage, opening.mods)
            except MZQInputError as exc:
                raise AD.Incomparable(str(exc)) from exc
        if not caps:
            raise AD.Incomparable("首领缺少已核对的槽位上限")
        return caps

    @staticmethod
    def _mzq_proposal_label(model):
        source, _, number = model.partition("_")
        return f"{TEAM_SOURCE_CN[source]} {number}" if number else TEAM_SOURCE_CN[source]

    def _combined_review_eligible(self, opening, *, relay):
        eligible, excluded = self.advisor.review_eligible(opening.names.values(), opening.stage, opening.mods,
                                                           relay=relay)
        self.r.log.event("combined_review_eligible", quest=opening.state["quest_id"], relay=relay,
                         count=len(eligible), excluded=excluded)
        if excluded:
            details = "、".join(f"{name}（{reason}）" for name, reason in excluded.items())
            self.r.log.say(f"      MZQ 资格检查排除 {details}。")
        if relay and len(eligible) < 5 * self._boss_teams():
            self.r.log.say(f"      MZQ 接力需要 {5 * self._boss_teams()} 名可核验角色，当前仅 {len(eligible)} 名。")
        return eligible, excluded

    def _prepare_combined_mzq(self, opening, review, *, relay, alternatives=None, limit=3):
        proposals = review["proposals"]
        requests, ids, tested, blocked, estimated = review.setdefault("preparation", ([], [], [], {}, {}))
        if "caps" not in review:
            review["caps"] = self._relay_hp_caps(opening) if relay else None
        caps = review["caps"]
        conditions = {k: v for k, v in requests[0].items() if k != "PlayerList"} if requests else None
        rejected = review.setdefault("rf_rejected", set())

        def check_eligibility():
            eligible, excluded = self._combined_review_eligible(opening, relay=relay)
            rejected.update(name for name, reason in excluded.items()
                            if reason.startswith("players.rf_coverage: 未验证国服替换资源"))
            return eligible

        if "eligibility" not in review:
            review["eligibility"] = check_eligibility()
        eligible = review["eligibility"]

        def teams(names):
            return names if relay else [names]

        def is_eligible(names):
            return all(set(team) <= eligible for team in teams(names))

        def candidates():
            for model, (names, formation) in proposals.items():
                if model not in tested and model not in blocked and is_eligible(names):
                    yield model, (names, formation)
            if alternatives is None or ("previous" in review and not rejected):
                return
            previous = {model: proposal for model, (proposal, _) in review.get("previous", {}).items()}
            proposed = previous | proposals
            seen = self._failed_signatures(relay=relay)
            seen.update(self._proposal_signature(names, relay) for names, _ in proposed.values())
            indexes = {}
            for source, candidate in alternatives(eligible, proposed):
                signature = self._proposal_signature(candidate[0], relay)
                if signature in seen or not is_eligible(candidate[0]):
                    continue
                seen.add(signature)
                index = indexes.get(source, 0) + 1
                while f"{source}_{index}" in proposed:
                    index += 1
                indexes[source] = index
                model = f"{source}_{index}"
                yield model, candidate

        while len(tested) < limit:
            if time.monotonic() >= review.get("until", float("inf")):
                raise TimeoutError("等待 MZQ 裁决超时")
            if "rf_batch" not in review:
                batch = dict(islice(candidates(), limit - len(tested)))
                if not batch:
                    break
                proposals.update(batch)
                review["rf_batch"] = batch
            batch = review["rf_batch"]
            participants = [team for names, _ in batch.values() for team in teams(names)]
            verdicts = self._combined_rf_verdicts(review, participants, opening, relay=relay)
            if verdicts is None:
                return None
            review.pop("rf_batch")
            if verdicts:
                review["until"] = time.monotonic() + (MZQ_RELAY_DECISION_TIMEOUT if relay else MZQ_DECISION_TIMEOUT)
            if any(not proved for proved in verdicts.values()):
                eligible = review["eligibility"] = check_eligibility()
            for model, (names, _) in batch.items():
                if not is_eligible(names):
                    continue
                diagnostics = {}
                try:
                    if relay:
                        rows, by_id, _ = self.advisor.prepare_relay_review([names], opening.stage, opening.mods, caps,
                                                                           diagnostics=diagnostics)
                    else:
                        rows, by_id = self.advisor.prepare_review([names], opening.stage, opening.mods,
                                                                 diagnostics=diagnostics, use_observed_ex=True)
                except AD.Incomparable as exc:
                    if (getattr(exc, "status", "incomparable") != "incomparable"
                            or isinstance(exc.__cause__, (AD.mzq_service.MzqError, OSError))):
                        raise
                    blocked[model] = str(exc)
                    continue
                if not rows or len(rows) != len(by_id):
                    raise AD.Incomparable("MZQ 请求与候选角色映射不完整")
                matchup = {field: value for field, value in rows[0].items() if field != "PlayerList"}
                if conditions is not None and conditions != matchup:
                    raise AD.Incomparable("提案间的开战条件不一致")
                conditions = matchup
                requests.extend(rows)
                ids.extend(by_id)
                tested.append(model)
                estimates = {}
                for row, sources in zip(rows, diagnostics.get("player_sources", ())):
                    for player in row["PlayerList"]:
                        uid = player["unitId"]
                        if fields := player_observations_missing(player, sources[uid]):
                            estimates[opening.names[str(uid)]] = fields
                if estimates:
                    estimated[model] = estimates
        review.pop("preparation")
        prepared = (requests, ids, caps) if relay else (requests, ids)
        return prepared, tested, blocked, estimated

    def _single_supplement_proposals(self, opening, review, alternatives, context):
        previous = {model: proposal for model, (proposal, _) in review["previous"].items()}
        seen = self._failed_signatures(relay=False)
        seen.update(self._proposal_signature(names, False) for names, _ in previous.values())
        eligible = review["eligible"]
        proposals = {}

        def add(source, candidates):
            sources = ("replacement", "rules") if source == "replacement" else (source,)
            first_count = sum(model.partition("_")[0] in sources for model in previous)
            added = 0
            limit = 3 - (len(proposals) if review.get("rescue_round") else first_count)
            if limit <= 0:
                return
            for names, formation in candidates:
                signature = self._proposal_signature(names, False)
                if signature not in seen and len(set(names)) == 5 and set(names) <= eligible:
                    seen.add(signature)
                    added += 1
                    number = first_count + added
                    label = source if source == "l1l2" and number == 1 else f"{source}_{number}"
                    proposals[label] = names, formation
                    if added == limit:
                        break

        for source, future in review["reserve"].items():
            try:
                ranked = future.result()
            except Exception as exc:
                review["reserve_error"] = str(exc)
                self.r.log.event("combined_reserve_skip", **context, source=source, reason=str(exc))
                continue
            add(source, (([opening.names[str(uid)] for uid, _ in formation], formation) for formation in ranked))
        if alternatives is not None and not review.get("rescue_round"):
            add("replacement", (proposal for _, proposal in alternatives(eligible, previous | proposals)))
        return proposals

    def _extreme_mzq_fallback(self, answer, context, failed):
        use_hp = all(result.enemy_remaining_hp is not None for _, result in failed.values())

        def rank(entry):
            model, (_, result) = entry
            source = model.partition("_")[0]
            damage = result.total_damage if result.total_damage is not None else -1
            return (result.enemy_remaining_hp if use_hp else 0, -damage, -result.frames,
                    source != answer["source"], source != "l1l2")

        model, ((names, formation), result) = min(failed.items(), key=rank)
        label = self._mzq_proposal_label(model)
        metric = (f"敌方剩余 {result.enemy_remaining_hp:,} HP" if use_hp
                  else f"总伤害 {result.total_damage:,}" if result.total_damage is not None
                  else f"持续 {result.time:.2f} 秒")
        self.r.log.say(f"      极难战 MZQ 试打均未通关，改派 {label} 实战尝试（{metric}）。{'、'.join(names)}。")
        self.r.log.event("combined_extreme_fallback", **context, selected=model, team=names,
                         ranking="enemy_remaining_hp" if use_hp else "damage", evidence=AD.brief(result))
        return False, dict(answer, source=model.partition("_")[0], judge="mzq", team=formation)

    @staticmethod
    def _winning_relay_size(result, count):
        """Only omit reserves after a confirmed kill with every enemy slot depleted."""
        rows = result.get("rows")
        if not isinstance(rows, list) or not 0 < len(rows) < count:
            return count
        if any(not isinstance(row, dict) or row.get("win") is not (i == len(rows) - 1)
               for i, row in enumerate(rows)):
            return count
        remaining = rows[-1].get("remaining")
        if not isinstance(remaining, list) or not remaining or not all(
                isinstance(slot, (list, tuple)) and len(slot) == 2 and type(slot[1]) is int and slot[1] == 0
                for slot in remaining):
            return count
        return len(rows)

    def _combined_mzq_choice(self, store, key, opening, answer, *, relay_teams=0, alternatives=None, supplement=False):
        quest = opening.state["quest_id"]
        relay = bool(relay_teams)
        event = "combined_relay_review" if relay else "combined_review"
        context = dict(n=self.battles + 1, quest=quest, opening=key, area=self.area, battle=self.battle_kind,
                       attempt=getattr(self, "attempt", 0), relay=relay)
        if relay:
            context["team_count"] = relay_teams
        review = store.get("combined_judge")
        if review is None or review["key"] != key:
            proposals = self._combined_battle_proposals(context, opening, answer, relay=relay)
            # Keep model priority when the winning times are identical.
            preferred = answer["source"]
            proposals = dict(sorted(proposals.items(), key=lambda entry: entry[0] != preferred))
            seen = self._failed_signatures(relay=relay)
            distinct = {}
            for model, (names, formation) in proposals.items():
                signature = self._proposal_signature(names, relay)
                if signature not in seen:
                    seen.add(signature)
                    distinct[model] = names, formation
            if not any(model.partition("_")[0] == "l1l2" for model in distinct):
                return False, answer
            timeout = MZQ_RELAY_DECISION_TIMEOUT if relay else MZQ_DECISION_TIMEOUT
            review = store["combined_judge"] = dict(key=key, until=time.monotonic() + timeout,
                                                    proposals=distinct, job=None)
        rescue_round = review.get("rescue_round", 0)
        if "previous" in review:
            context["phase"] = f"rescue_{rescue_round}" if rescue_round else "supplement"

        def pending():
            self._waiting_combined_review = True
            return True, None

        def schedule_rescue(all_failed):
            ids = {uid for uid, name in opening.names.items() if name in review["eligible"]}
            tried = review["tried"] | {frozenset(str(uid) for uid, _ in formation)
                                      for (_, formation), _ in all_failed.values()}
            (_, first), _ = all_failed.get("l1l2", next(iter(all_failed.values())))
            lead = tuple(str(uid) for uid, _ in first)
            reserve = self.combined_policy.nominate_single_rescue(opening, ids, tried, lead=lead, limit=3)
            review.update(previous=all_failed, proposals={}, job=None, reserve=reserve,
                          rescue_round=rescue_round + 1, until=time.monotonic() + MZQ_DECISION_TIMEOUT)
            for field in ("prepared", "eligibility", "limit"):
                review.pop(field, None)
            self.r.log.say(f"      MZQ 单队救场第 {rescue_round + 1} 轮，已试 {len(all_failed)} 队。")
            return pending()

        try:
            job = review["job"]
            if time.monotonic() >= review.get("until", float("inf")) and (job is None or not job.done()):
                if job is not None:
                    job.cancel()
                raise TimeoutError("等待 MZQ 裁决超时")
            if job is not None and job.done():
                try:
                    outcomes = job.result()
                except (AD.Incomparable, AD.mzq_service.MzqError, OSError):
                    raise
                except Exception as exc:
                    raise AD.ReviewServiceError(f"MZQ 执行失败：{exc}") from exc
                tested = review["tested"]
                if not isinstance(outcomes, (list, tuple)) or not tested or len(outcomes) != len(tested):
                    raise AD.Incomparable("MZQ 返回的候选结算数不符")
                winners = []
                used_rows = {}
                lines = []
                for model, result in zip(tested, outcomes, strict=True):
                    try:
                        if relay:
                            win, frames = result["win"], round(result["sec"] * AD.BATTLE_FPS)
                        else:
                            win, frames = result.win, result.frames
                        if type(win) is not bool or type(frames) is not int or frames <= 0:
                            raise ValueError("无效胜负或帧数")
                    except (AttributeError, KeyError, ValueError, TypeError, OverflowError) as exc:
                        raise AD.Incomparable(f"MZQ 返回无法核对的结算：{exc}") from exc
                    status = "通关" if win else "未通关"
                    label = self._mzq_proposal_label(model)
                    lines.append(f"{label} {status} {frames / AD.BATTLE_FPS:.2f} 秒")
                    if win:
                        winners.append((frames, model))
                        if relay and self.area == 5 and not self.attempt:
                            used_rows[model] = self._winning_relay_size(result, relay_teams)
                chosen = min(winners, key=lambda winner: (
                    used_rows.get(winner[1], relay_teams), winner[0], winner[1].partition("_")[0] != "l1l2",
                ))[1] if winners else None
                source = chosen.partition("_")[0] if chosen else None
                # 没有模型对照不能证明规则更快，也不能判定所有候选均失败。
                untested = [key for key in review["proposals"]
                            if key.partition("_")[0] == "l1l2" and key not in tested]
                if untested and not any(key.partition("_")[0] == "l1l2" for _, key in winners):
                    reason = "模型候选未完成试打，保留未经裁决的 L1/L2 阵容"
                    self.r.log.say(f"      {reason}。")
                    self.r.log.event(f"{event}_skip", **context, reason=reason, status="incomparable",
                                     tested=tested, untested=untested, proposal_errors=review["blocked"])
                    slot = "teams" if relay else "team"
                    return False, dict(answer, source="l1l2", judge=None,
                                       **{slot: review["proposals"][untested[0]][1]})
                if lines:
                    title = f"{RELAY_COUNT_CN[relay_teams]}接力试打" if relay else "试打"
                    self.r.log.say(f"      MZQ {title}。" + "，".join(lines) + "。")
                model_frames = min((frames for frames, key in winners if key.partition("_")[0] == "l1l2"),
                                   default=None)
                if chosen and source != "l1l2" and model_frames is not None and used_rows.get(chosen, relay_teams) == relay_teams:
                    delta = model_frames - next(frames for frames, key in winners if key == chosen)
                    self.r.log.say(f"      规则方案比最快 L1/L2 方案快 {delta / AD.BATTLE_FPS:.2f} 秒，采用规则方案。")
                self.r.log.event(event, **context, tested=tested,
                                 evidence=outcomes if relay else [AD.brief(row) for row in outcomes],
                                 proposal_errors=review["blocked"], estimated_panels=review["estimated"],
                                 verified_preference=chosen, veto=source != answer["source"])
                if chosen is None:
                    if "previous" in review:
                        review["supplement_losses"] = set(tested)
                    if relay and len(tested) < 3 and (relay_teams == 3 or len(set(opening.names.values())) < 15):
                        raise AD.Incomparable("可试打接力方案不足三套，不能据此撤退")
                    if "reserve_error" in review:
                        raise AD.Incomparable("补试候选生成失败，无法确认全部战败：" + review["reserve_error"])
                    if review["blocked"]:
                        raise AD.Incomparable("部分候选开战输入不可比，无法确认本批阵容均战败")
                    if not relay:
                        failed = {model: (review["proposals"][model], result)
                                  for model, result in zip(tested, outcomes, strict=True)}
                    if not relay and supplement and "previous" not in review:
                        eligible, _ = self.advisor.review_eligible(opening.names.values(), opening.stage,
                                                                   opening.mods, relay=False)
                        ids = {uid for uid, name in opening.names.items() if name in eligible}
                        names_to_ids = {name: uid for uid, name in opening.names.items()}
                        tried = {frozenset(names_to_ids[name] for name in names)
                                 for (names, _), _ in failed.values()}
                        tried.update(frozenset(names_to_ids[name] for name in names if name in names_to_ids)
                                     for (names,) in self._failed_signatures(relay=False))
                        reserve = self.combined_policy.nominate_single_reserves(opening, ids, tried)
                        review.update(previous=failed, proposals={}, job=None, reserve=reserve, eligible=eligible, tried=tried,
                                      until=time.monotonic() + MZQ_DECISION_TIMEOUT)
                        review.pop("prepared")
                        review.pop("eligibility", None)
                        review.pop("limit", None)
                        return pending()
                    if (not relay and supplement and not rescue_round and self.area == 3
                            and self.battle_kind == "boss" and "previous" in review):
                        all_failed = review["previous"] | failed
                        if len(all_failed) >= SINGLE_RESCUE_REQUIRED_LOSSES:
                            return schedule_rescue(all_failed)
                    if not relay and self.battle_kind == "extreme":
                        return self._extreme_mzq_fallback(answer, context, review.get("previous", {}) | failed)
                    if (not relay and not supplement and len(tested) < 3
                            and not self._can_escalate_relay(opening.names.values())):
                        raise AD.Incomparable("可试打单队不足三套，不能据此撤退")
                    stage_label = f"{RELAY_COUNT_CN[relay_teams]}接力" if relay else "单队试打"
                    raise NoMZQWin(f"MZQ {stage_label}未通关")
                slot = "teams" if relay else "team"
                selection = dict(answer, source=source, judge="mzq", **{slot: review["proposals"][chosen][1]})
                if relay:
                    selection["verified_rows"] = used_rows.get(chosen, relay_teams)
                return False, selection
            if job is not None:
                return pending()
            if "prepared" not in review:
                if "reserve" in review:
                    if not all(future.done() for future in review["reserve"].values()):
                        return pending()
                    review["proposals"] = self._single_supplement_proposals(opening, review, alternatives, context)
                    review.pop("reserve")
                    if not review["proposals"]:
                        if "reserve_error" in review:
                            raise AD.Incomparable("补试候选生成失败：" + review["reserve_error"])
                        if self.battle_kind == "extreme":
                            return self._extreme_mzq_fallback(answer, context, review["previous"])
                        raise NoMZQWin("MZQ 单队试打未通关")
                if "previous" in review:
                    limit = review.setdefault("limit", len(review["proposals"]))
                else:
                    limit = 6 if relay_teams == 2 else 2 if supplement else 3
                startup = AD.mzq_service.prewarm(relay=relay)
                if startup is not None:
                    if not startup.done():
                        return pending()
                    startup.result()
                batch = self._prepare_combined_mzq(
                    opening, review, relay=relay, alternatives=alternatives,
                    limit=limit,
                )
                if batch is None:
                    return pending()
                prepared, tested, blocked, estimated = batch
                if alternatives is not None and len(tested) < limit:
                    self.r.log.say(f"      MZQ 只凑齐 {len(tested)} 套可核对的不同方案。")
                    self.r.log.event("combined_review_shortfall", **context, requested=limit, tested=tested, excluded=blocked)
                if not tested:
                    if review["rf_rejected"]:
                        if self.battle_kind == "extreme" and review.get("previous"):
                            return self._extreme_mzq_fallback(answer, context, review["previous"])
                        raise AD.Incomparable("排除未通过动作对照的角色后，没有可试打阵容")
                    raise AD.Incomparable("；".join(f"{model}：{reason}" for model, reason in blocked.items())
                                          or "没有可试打的离线提案")
                if not review.get("previous") and not any(k.partition("_")[0] == "l1l2" for k in tested):
                    raise AD.Incomparable("没有可试打的 L1/L2 对照，跳过单独试打规则队")
                review.update(prepared=prepared, tested=tested, blocked=blocked, estimated=estimated)
            options = {"team_count": relay_teams} if relay else {}
            try:
                job = self.combined_policy.review.submit_job(("battle-decision", key), review["prepared"], relay=relay, **options)
            except Exception as exc:
                raise AD.ReviewServiceError(f"MZQ 试打提交失败：{exc}") from exc
            if job is not None:
                review["job"] = job
                review["until"] = time.monotonic() + (MZQ_RELAY_DECISION_TIMEOUT if relay else MZQ_DECISION_TIMEOUT)
                prepared = review["prepared"]
                if alternatives is not None or "previous" in review:
                    for model, reason in review["blocked"].items():
                        self.r.log.say(f"      {self._mzq_proposal_label(model)} 无法试打。{reason}")
                    for model in review["tested"]:
                        names = review["proposals"][model][0]
                        teams = names if relay else [names]
                        roster = " → ".join("、".join(team) for team in teams)
                        label = self._mzq_proposal_label(model)
                        if relay_teams == 2:
                            label += "（完整双队）"
                        self.r.log.say(f"      MZQ 候选 {label}。{roster}。")
                self.r.log.event(f"{event}_queued", **context, queued=True, tested=review["tested"])
                self.r.log.event("combined_review_inputs", **context,
                                 proposals=list(review["proposals"]), tested=review["tested"],
                                 compared=[review["proposals"][model][0] for model in review["tested"]],
                                 roster=opening.names, requests=prepared[0], auto_equip=self.auto_equip,
                                 enemy_hp_caps=prepared[2] if relay else None, estimated_panels=review["estimated"])
            return pending()
        except (AD.Incomparable, AD.mzq_service.MzqError, OSError, MZQInputError) as exc:
            status = getattr(exc, "status", "incomparable")
            if isinstance(exc, (TimeoutError, AD.mzq_service.MzqTimeout)):
                status = "timeout"
            elif isinstance(exc, (AD.mzq_service.MzqError, OSError)):
                status = "service_error"
            self.r.log.event(f"{event}_skip", **context, reason=str(exc), status=status)
            if isinstance(exc, AD.mzq_service.RFProbeTimeout):
                self.r.log.say(f"      {exc}。本场转离线选队，后续战斗重新核验。")
            else:
                self._pause_mzq_on_error(exc)
                if self._mzq_enabled():
                    self.r.log.say(f"      MZQ {'接力' if relay else '单队'}未能裁决。{exc}。")
            if not relay and review.get("previous"):
                # 补试候选已排除首批败阵和实战败阵。缺少结算时优先用尚未判负的队。
                for model, (names, candidate) in review["proposals"].items():
                    if model in review.get("supplement_losses", ()) or model.partition("_")[0] != "l1l2":
                        continue
                    self.r.log.say(f"      补试未完成，改派{self._mzq_proposal_label(model)}实战，未经 MZQ 裁决。")
                    self.r.log.event("combined_offline_fallback", **context, model=model, teams=names)
                    return False, dict(answer, source=model.partition("_")[0], judge=None, team=candidate)
                if self.battle_kind == "extreme":
                    return self._extreme_mzq_fallback(answer, context, review["previous"])
                return False, answer
            # 动作验证只约束模拟。没有有效对照时，保留模型原案。
            if answer.get("source") == "l1l2":
                self.r.log.event("combined_offline_fallback", **context, model="l1l2",
                                 reason=str(exc))
            return False, answer

    def _mzq_enabled(self):
        return getattr(self, "estimate", True) and not getattr(self, "_mzq_paused", False)

    def _pause_mzq_on_error(self, error):
        # 只隔离当前格的服务故障，不改变模拟开关、失败记录或撤退状态。
        if self.advisor is None or not self._mzq_enabled():
            return
        cause = error
        while cause is not None:
            if isinstance(cause, (AD.ReviewServiceError, AD.mzq_service.MzqError, OSError)):
                self._mzq_paused = True
                self.r.log.event("mzq_paused", area=self.area, battle=self.battle_kind, reason=str(error))
                self.r.log.say(f"      MZQ 本格暂停，继续离线决策，下一格重试。{error}")
                return
            cause = cause.__cause__

    def _poll_combined_review(self):
        policy = getattr(self, "combined_policy", None)
        if policy is not None:
            policy.review.poll()

    def _battle_stage(self, enemy: str | None) -> str | None:
        if not enemy or not (self.enemy_levels or self.enemy_max_hp is not None):
            return None
        return self.enemy_stage if enemy == self._learning_enemy() else None

    def _defeat_box(self, s: Seen, which: str) -> NBox:
        """只点目标文字。三按钮布局中，旧版「结束」的落点可能是「跳过」。"""
        box = self._defeat_mark(s, f"btn_defeat_{which}")
        if box is None:
            raise Halt("未确认战败页的「重新挑战」按钮" if which == "retry" else "未确认战败页的「结束」按钮")
        return box

    def _defeat_mark(self, s: Seen, key: str) -> NBox | None:
        controls = getattr(getattr(s, "res", None), "controls", {})
        if controls:
            return controls.get(key.removeprefix("btn_") if key in ("btn_defeat_retry", "btn_defeat_end") else key)
        book = self.r.book
        mark = book.marks.get(key)
        if mark is None:
            return None
        score, box = book.find_mark(s.img, key)
        return box if score >= float(mark.get("thr", 0.8)) else None

    def _loss_cause(self, s: Seen) -> tuple[str | None, list[float]]:
        """这一场是怎么输的。首领战的失败页面上有每个人的血条：还有人活着 = 时间到了（伤害不够）；全空 = 队伍倒了。
        普通战的失败页面上没有这些，看不出来，返回 None。"""
        book = self.r.book
        if getattr(getattr(s, "res", None), "controls", None) or "btn_defeat_retry" not in book.marks:
            return None, []
        sc, (_x, y, _w, _h) = book.find_mark(s.img, "btn_defeat_retry")
        if sc <= 0 or y < 652:                       # 按钮在上面那个位置：普通战的失败页面
            return None, []
        hp = CD.defeat_hp(s.img)
        return ("timeout" if any(v > 0.02 for v in hp) else "wiped"), hp

    def _estimate(self, units: list[ST.Unit], plan: ST.TeamPlan, tweak: dict[str, Any],
                  side: str | None, *, lost=(), targets=None, accept=None) -> dict[str, Any] | None:
        """Compare one batch of tag-ranked, tactically eligible lineups."""
        if (self.advisor is None or not self._mzq_enabled() or self.battle_kind not in ("extreme", "boss")
                or tweak.get("no_est")):
            return None
        stage = self._battle_stage(self._learning_enemy())
        if stage is None or len(plan.team) != 5 or self.attempt or self._multi_boss():
            reason = ("multi_boss" if self._multi_boss() else "unverified_start" if self.attempt else
                      "unverified_stage" if stage is None else "incomplete_lineup")
            self.r.log.event("estimate_fallback", backend="mzq", reason=reason, team_no=self.tb.get("boss_tab") if self.tb else None)
            return None
        blocked = {frozenset(names) for names in lost}
        limits = ST.lineup_violations(plan.team, side, tweak)
        heal_gap = ST.missing_boss_healer(plan.team, tweak)
        facts = ST.roster_facts(units, tweak)
        guide_limits = dict(ST.guide_gaps(plan.team, facts, tweak))
        hit_kind = (tweak.get("hits") or {}).get("type")
        protection = ST.team_protection(plan.team, hit_kind)
        front = ST.front_guard(plan.team, tweak)
        options = {}
        for incoming in units:
            if incoming in plan.team:
                continue
            for i in range(len(plan.team)):
                team = [*plan.team[:i], incoming, *plan.team[i + 1:]]
                key = frozenset(u.name for u in team)
                if (key in blocked or key in options or (accept and not accept(team))
                        or ST.missing_boss_healer(team, tweak) > heal_gap
                        or ST.team_protection(team, hit_kind) < protection
                        or any(a > b for a, b in zip(ST.lineup_violations(team, side, tweak), limits))
                        or any(n > guide_limits.get(gap, 0) for gap, n in ST.guide_gaps(team, facts, tweak))):
                    continue
                if front is not None:
                    guard = ST.front_guard(team, tweak)
                    if guard is None or ST.tank_score(guard, hit_kind) < ST.tank_score(front, hit_kind):
                        continue
                options[key] = ST.team_score(team, plan.profile, self.weak, tweak, side, targets), team
        candidates = [plan.team, *(team for _, team in sorted(
            options.values(), key=lambda row: row[0], reverse=True)[:AD.MAX_ALTERNATIVES])]
        if len(candidates) == 1:
            return None
        lineups = [[u.name for u in team] for team in candidates]
        roster = self._complete_roster(units)
        mods = self._mods(sorted({name for team in lineups for name in team if name}), roster=roster)
        if self.took_over and (roster is None or "verified_relics" not in mods):
            reason = "缺少已核对的迷宫角色名单" if roster is None else "缺少已核对的遗物账本"
            self.r.log.event("estimate_fallback", backend="mzq", stage=stage, reason=reason)
            return None
        diagnostics = {}
        try:
            chosen, reason, results, replays = self.advisor.compare(lineups, stage, mods, diagnostics=diagnostics)
        except (RuntimeError, AD.mzq_service.MzqError, OSError, MZQInputError) as exc:
            self._pause_mzq_on_error(exc)
            self.r.log.event("estimate_fallback", backend="mzq", stage=stage, teams=lineups, reason=str(exc))
            self.r.log.say(f"      MZQ 规则阵容试打跳过。{exc}。")
            return None
        finally:
            if diagnostics:
                self.r.log.event("estimate_inputs", n=self.battles + 1, attempt=self.attempt, battle=self.battle_kind,
                                 team_no=(self.tb or {}).get("boss_tab") or 1, stage=stage, roster=roster, **diagnostics)
        result = results[chosen]
        explanation = {
            "only_win": "唯一通关队",
            "clear_speed_gain": "同种子下通关更快，轨迹未见额外倒地",
            "replay_speed_gain": "追加两个共同种子后仍稳定更快，轨迹未见额外倒地",
            "replay_kept_tags": "追加两个共同种子后仍未确认稳定优势，保留标签队",
            "replay_stable_win": "速度优势未确认，采用三个种子均通关的队伍中标签排名最高的一队",
            "observed_extra_fall": "更换会增加观察到的倒地，采用标签优先的通关队",
            "tag_fastest_win": "标签优先的通关队耗时最短",
            "no_win": "候选均未通关，保留标签队",
        }[reason]
        lines = [f"      MZQ 批量比较 {len(candidates)} 队，{explanation}。"
                 f"{'、'.join(lineups[chosen])}的首轮计时为 {result.time:.1f} 秒，终局减员未知。"]
        event = {"backend": "mzq", "stage": stage, "pick": lineups[chosen], "nom": AD.brief(result),
                 "rule_nom": AD.brief(results[0]), "tried": len(results), "mods": mods, "reason": reason,
                 "replays": {seed: [AD.brief(outcome) for outcome in row] for seed, row in replays.items()},
                 "candidates": [{"team": names, **AD.brief(outcome)} for names, outcome in zip(lineups, results)]}
        return {"pick": candidates[chosen] if chosen else None, "lines": lines, "event": event}


    def _remembered(self, units: list[ST.Unit], tries=(), team_no=1, *, matched=False) -> dict[str, Any] | None:
        """从本敌人、本队次的实战记录中选一个可复用的候选队。"""
        enemy = self._learning_enemy()
        if not enemy or self.battle_kind not in ("extreme", "boss"):
            return None
        by = {u.name: u for u in units if u.name}
        skip = [set(t.get("team") or []) for t in tries]
        history = WN.WinBook()
        if self.tag_learning is not None:
            scope = self._tag_scope(self.battle_kind, enemy, team_no)
            try:
                recent = self.tag_learning.scope_attempts(scope, limit=WN.KEEP)
            except (OSError, sqlite3.Error) as exc:
                self.r.log.event("tag_learning_error", operation="remembered", error=str(exc))
                recent = []
            for row in reversed(recent):
                cards, meta = row["profiles"], row["metadata"]
                conditions = meta.get("conditions") or {}
                if matched:
                    series = conditions.get("series")
                    if (meta.get("same_team") is not True or conditions.get("attempt") != self.attempt
                            or not isinstance(series, dict) or sum(abs(series.get(k, 0) - self.series.get(k, 0))
                            for k in series.keys() | self.series.keys()) > 1):
                        continue
                if (row["result"] not in ("win", "lose") or len(cards) != 5
                        or meta.get("team_size") != 5 or meta.get("same_team") is False
                        or (meta.get("conditions") or {}).get("area") != self.area
                        or any(name not in by or card.get("unlisted") != by[name].unlisted
                               for name, card in cards.items())):
                    continue
                history.record(enemy, sorted(cards), row["result"] == "win",
                               game=meta.get("game_seconds"), real=meta.get("seconds"))
        rec = history.best(enemy, set(by), skip)
        if rec is None and not matched and self.wins is not None and not self._multi_boss() and not self.tier.guards:
            skip.extend(set(team["team"]) for team in history.teams(enemy))
            rec = self.wins.best(enemy, {name for name, u in by.items() if not u.unlisted}, skip)
        if rec is None:
            return None
        took = f"最快游戏里 {rec['game']} 秒" if rec["game"] is not None else (f"最快现实 {rec['real']:.0f} 秒" if rec["real"] is not None else "用时没记到")
        self.r.log.say(f"      这个敌人（{self.enemy}）以前在真机上用 {'、'.join(rec['team'])} 打赢过 {rec['wins']} 次"
                       + (f"、输过 {rec['losses']} 次" if rec["losses"] else "") + f"（{took}），列为本场候选。")
        self.r.log.event("remembered_team", enemy=self.enemy, team=rec["team"], wins=rec["wins"], losses=rec["losses"], game=rec["game"])
        return dict(rec, units=[by[n] for n in rec["team"]])

    def _multi_boss(self) -> bool:
        return self.battle_kind == "boss" and self._boss_teams() > 1

    def _record_team_result(self, team, win, seconds=None):
        names = [n for n in team if n and "/" not in n]
        self.chars.record_battle(names, self.battle_kind, seconds, win)
        self.chars.save()
        if win:
            for n in names:
                self.run_wins[n] = self.run_wins.get(n, 0) + 1

    def _boss_results(self, img):
        norm = to_norm(img)
        won = False
        for row in range(1, self._boss_teams() + 1):
            lineup = self.boss_lineups.setdefault(row, {})
            result = lineup.get("result")
            if not result:
                result = RP.boss_result(norm, row)
                if won and RP.boss_row_visible(norm, row) and not RP.boss_button(norm, row):
                    result = "unused"
                if result:
                    lineup["result"] = result
                    team = lineup.get("team", [])
                    if result != "unused":
                        if result == "lose":
                            hp = CD.defeat_hp(norm, row)
                            lineup["final_hp"] = hp
                            lineup["how"] = ("protection" if CD.boss_protection_loss(self.r.book, norm, row, hp)
                                             else ST.loss_cause([], hp))
                        if self._multi_boss() and team:
                            self._record_team_result(team, result == "win")
                    self.r.log.event("boss_team_result", team_no=row, team=team, result=result,
                                     attempt=self.attempt, enemy=self.enemy)
            won = won or result == "win"

    def _remember(self, win: bool) -> None:
        """这一场打完：先记进这一趟的战斗清单（小结里列“输了哪几场、哪几场最慢”用）；再把上场的队和结果按敌人记进账本
        （账本只记极难和单队打的首领战，五个人都认得出名字的）。"""
        self.tag_result = "win" if win else "lose"
        self.pending_victory_gold = (victory_gold(self.battle_kind, self.last_game)
                                     if win and self.last_game is not None and 0 <= self.last_game <= 90 else 0)
        actual = self.tag_attempts.get(1, {}).get("names")
        played = (self.boss_lineups.get(1, {}).get("team", []) if self.battle_kind == "boss"
                  else self.last_team if actual is None else [name or "?/?" for name in actual])
        if not self._multi_boss():
            self._record_team_result(played, win, self.last_secs)
        self.recruit_win = win and not (self.battle_kind == "boss" and self._boss_teams() > 1)
        self.fights.append({"area": self.area, "kind": self.battle_kind, "enemy": self.enemy, "win": bool(win), "game": self.last_game,
                            "real": self.last_secs, "attempt": self.attempt, "how": None if win else self.lost_how})
        if self.wins is None or not self.enemy or self.battle_kind not in ("extreme", "boss"):
            return
        if self.battle_kind == "boss" and self._boss_teams() > 1:
            return
        team = [n for n in played if "/" not in n]
        if len(team) != 5 or len(team) != len(played):
            return
        est = None                                   # 开打前战斗估算说这一队几秒打完（上的是规则排的队就看规则那一队的估算）
        le = self.last_est or {}
        res = le.get("rule_nom") if (le.get("kept_rule") or le.get("distrust")) else le.get("nom")
        if set(played) != set(le.get("pick") or []):
            res = None
        if isinstance(res, dict) and res.get("win") and isinstance(res.get("sec"), (int, float)):
            est = float(res["sec"])
        self.wins.record(self.enemy, team, win, game=self.last_game, real=self.last_secs, area=self.area, tier=self.tier.n, kind=self.battle_kind,
                         est=est, how=None if win else self.lost_how)
        self.wins.save()

    @staticmethod
    def _damage_tag(kind, targets):
        return "d3" if kind == "normal" or targets == "multi" else "d1"

    def _learning_enemy(self):
        # Synthetic replays can supply an already trusted name without OCR state.
        return getattr(self, "learning_enemy", self.enemy)

    def _tag_scope(self, kind, enemy, team_no):
        if kind != "normal" and not enemy:
            return None
        return Scope(kind, enemy, self.tier.n, team_no)

    apply_learning = False  # Keep recording encounters while evaluating account profiles.

    def _tag_weights(self, kind, enemy, team_no):
        if not self.apply_learning:
            return {}
        scope = self._tag_scope(kind, enemy, team_no)
        if self.tag_learning is None or scope is None:
            return {}
        try:
            return self.tag_learning.scope_weights(scope)
        except Exception as exc:
            self.r.log.event("tag_learning_error", operation="weights", error=str(exc))
            return {}

    def _enemy_guide(self, enemy):
        guide = self.counters.get(enemy)
        stats = (guide or {}).get("cn_area_stats", {}).get(str(self.area))
        return {**guide, "stats": {**(guide.get("stats") or {}), **stats}} if stats else guide

    def _tag_profile(self, name, weights, *, unlisted=None, include_relics=True):
        if unlisted is None:
            unlisted = self.chars.owns(name) is False
        scores = None
        if unlisted:
            scores = recruit_account.loan_scores().get(name)
        elif name:
            if not hasattr(self, "_reward_accounts"):
                from subprocess import SubprocessError

                try:
                    self._reward_accounts = recruit_account.load_profiles(self.chars)
                except (OSError, ValueError, SubprocessError) as exc:
                    self._reward_accounts = {}
                    self.r.log.event("account_profile_error", error=str(exc))
                    self.r.log.say("      账号能力评分读取失败，自有角色暂用通用能力评分。详情见运行记录。")
            panel = self._reward_accounts.get(name)
            if panel and not panel["borrowed"]:
                scores = panel["scores"]
        if scores is None:
            scores = AB.profile(name, unlisted)
        personal = weights.get(name, {}) if name else {}
        if include_relics:
            scores = relic_combat.adjust_scores(scores, self._relic_mods())
        return AB.AccountRewardProfile((tag, score * personal.get("d3" if tag == "short_d3" else tag, 1.0))
                for tag, score in scores.items())

    def _relic_mods(self):
        return relic_combat.modifiers(getattr(self, "relics", None), getattr(self, "hud", {}))

    def _verified_relics(self):
        book = getattr(self.relics, "book", None)
        hud = journey_inputs.reward_hud(self)
        total, coins, members = (hud.get(key) for key in ("relics", "coins", "chars"))
        if book is None or any(type(value) is not int or value < 0 for value in (total, coins, members)):
            return None
        if getattr(self.relics, "used", None):
            return None
        catalog = RL.catalog()["items"]
        items, points = {}, dict.fromkeys(book.points, 0)
        for entry in book.entries:
            item, quantity = entry.get("id"), entry.get("quantity")
            if item not in catalog or type(quantity) is not int or quantity <= 0:
                return None
            items[item] = items.get(item, 0) + quantity
            if series := catalog[item]["series"]:
                points[series] += catalog[item]["points"] * quantity
        if total != sum(items.values()) or points != book.points or set(points) != book.exact:
            return None
        return {"items": items, "points": points, "coins": coins, "members": members}

    def _complete_roster(self, units, *, allow_unnamed=False):
        names = [u.name for u in units if u.name]
        if (names and not self.full_tabs and len(units) == self.hud.get("chars")
                and len(set(names)) == len(names) and (allow_unnamed or len(names) == len(units))):
            return sorted(names)
        return None

    @staticmethod
    def _allow_unnamed_bench_review(opening, names, mods):
        # Capture also marks missing unit IDs, relics or account growth as partial.
        # Clear the flag only when the verified HUD count includes unnamed bench cards.
        members = mods.get("verified_relics", {}).get("members")
        if (opening.state.get("partial_inputs") and not mods.get("offline_partial_roster")
                and "offline_relics" not in mods and type(members) is int and members == opening.state.get("owned_count")
                and not opening.state.get("l1_state", {}).get("unit_versions")
                and len(opening.names) == len(names) < members
                and opening.state.get("l1_state", {}).get("panel_sources", {}).get("growth") != "reference"):
            return replace(opening, state=dict(opening.state, partial_inputs=False))
        return opening

    def _partial_review_reason(self, mods, opening):
        missing = []
        if opening.state.get("l1_state", {}).get("unit_versions"):
            missing.append("预载画像超出本地 MZQ 版本")
        if "offline_relics" in mods:
            hud = journey_inputs.reward_hud(self)
            missing.append("金币未读到" if hud.get("coins") is None else "遗物未核对")
        if mods.get("offline_partial_roster") or len(opening.names) != opening.state.get("owned_count"):
            missing.append("角色池未核对")
        if opening.state.get("l1_state", {}).get("panel_sources", {}).get("growth") == "reference":
            missing.append("账号练度未核对")
        if (mods.get("alpha_snapshot") or {}).get("status", "complete") != "complete":
            missing.append("阿尔法强化未核对")
        return "、".join(missing) or "开战输入不完整"

    def _task_area(self, stage):
        if getattr(self, "arena_event", False) and self.battle_kind == "extreme" and isinstance(stage, str):
            match = re.search(r"\|a([1-5])$", stage)
            if match:
                return int(match[1])
        return self.area

    def _needs_cross_area_level(self):
        # 单体同名、同最大生命仍可能有不同等级。多人阵容保留整组候选，不强行锁定单关。
        return (self.battle_kind == "extreme" and not self.enemy_levels
                and (self.area == 4 or getattr(self, "arena_event", False))
                and (self.enemy_max_hp is not None or getattr(self, "road_enemy_count", None) == 1))

    def _combined_stage(self, policy):
        enemy = self._learning_enemy()
        count = getattr(self, "road_enemy_count", None)
        if self._needs_cross_area_level():
            # 同名同血量在四、五区可能对应不同等级，禁止候选回退绕过缺级保护。
            return None
        if self.battle_kind in ("extreme", "boss") and count is not None and len(self.enemy_levels) > count:
            return None
        # 未认出首领时，少读一条等级与多认一个详情按钮可能分别落在两组不同关卡。
        if (self.battle_kind == "boss" and self.advisor is not None and not enemy and count
                and 0 < len(self.enemy_levels) < count
                and policy.battle_tasks(self.advisor.inputs, "boss", self.area, len(self.enemy_levels),
                                        self.enemy_levels, None, self.enemy_max_hp)):
            return None
        stage = self._battle_stage(enemy)
        if (stage is not None and self.advisor is not None
                and policy.exact_task(self.advisor.inputs, stage, self.battle_kind, self._task_area(stage))):
            stages = getattr(self.advisor.inputs, "stages", None)
            if count is not None and isinstance(stages, dict):
                foes = stages.get(stage, {}).get("enemies")
                if foes and len(foes) != count:
                    return None
            return stage
        if self.battle_kind == "normal":
            return policy.road_tasks(self.area, count, self.enemy_levels) or None
        if self.advisor is not None:
            return policy.battle_tasks(self.advisor.inputs, self.battle_kind, self.area, count,
                                       self.enemy_levels, enemy, self.enemy_max_hp) or None
        return None

    def _combined_inputs(self, units, *, minimum=None):
        complete = self._complete_roster(units, allow_unnamed=self.battle_kind in ("extreme", "boss"))
        names = complete
        expected = self.hud.get("chars")
        if type(expected) is not int or expected <= 0:
            expected = None
        if not names:
            counts = Counter(u.name for u in units if u.name)
            names = sorted(name for name, count in counts.items() if count == 1)
        if minimum is None:
            minimum = min(5, expected or 5) if self.battle_kind == "normal" else 5
        if len(names) < minimum:
            return None, None
        mods = self._mods(names, roster=complete if len(names) == expected else None)
        if (complete is None or (len(names) != len(units)
                and mods.get("verified_relics", {}).get("members") != expected)):
            mods["offline_partial_roster"] = True
        if "verified_relics" not in mods:
            mods["offline_relics"] = journey_inputs.offline_relics(self, max(expected or 0, len(names)))
        return names, mods

    def _decision_state(self, units, joint, named_direct):
        roster = self._complete_roster(units)
        enemy = self._learning_enemy()
        return {
            "area": self.area, "stage": self._battle_stage(enemy), "enemy": enemy,
            "enemy_levels": self.enemy_levels, "enemy_max_hp": self.enemy_max_hp,
            "road_lineup": getattr(self, "road_lineup", None) if self.battle_kind == "normal" else None,
            "enemy_count": getattr(self, "road_enemy_count", None),
            "source": "joint-allocation" if joint else named_direct or "team-scan",
            "complete_roster": roster is not None, "roster_count": self.hud.get("chars"),
            "candidates": [{"name": u.name, "position": u.pos, "owned": self.chars.owns(u.name),
                            "selected": u.selected} for u in units],
            "mods": self._mods(sorted({u.name for u in units if u.name}), roster=roster),
        }

    def _tag_tweak(self, tweak, weights, side, targets):
        if mods := self._relic_mods():
            tweak = {**(tweak or {}), "relic_mods": mods}
        if not weights.get(None):
            return tweak
        merged = ST.ability_tweak(tweak, side, targets)
        priorities = merged["tag_weights"]
        for tag, factor in weights[None].items():
            priorities[tag] = priorities.get(tag, 1.0) * factor
        return merged

    @staticmethod
    def _tag_guide(tweak):
        return {key: value for key, value in (tweak or {}).items()
                if key not in ("roles", "picks", "proven", "front_lost")}

    def _mods(self, names: list[str], *, roster=None) -> dict[str, Any]:
        """Freeze observed encounter modifiers for the candidate group."""
        mods: dict[str, Any] = dict(self._relic_mods())
        if (relics := self._verified_relics()) is not None:
            mods["verified_relics"] = relics
            if roster is not None:
                mods["labyrinth_owned_units"] = roster
        growth_path = getattr(self.chars, "seed_path", None) or getattr(self.chars, "path", None)
        mods["knight"], mastery_slots = (knight.observed_settings(growth_path.with_name("account_growth.json"))
                                         if growth_path else (knight.settings(), {}))
        if snapshot := getattr(self, "alpha_snapshot", None):
            mods["alpha_snapshot"] = snapshot
            mods["knight"] = dict(mods["knight"], alpha_tree_full=(
                snapshot["status"] == "complete" and set(snapshot["active_ids"]) == alpha.node_ids()))
        if mastery_slots:
            mods["mastery_slots"] = mastery_slots
        mods["unlisted"] = sorted({name for name in names if self.chars.owns(name) is False})
        training = {card["name"]: card["training"] for card in getattr(self.chars, "sightings", ())
                    if card.get("name") in names and card.get("training")}
        if training:
            mods["observed_training"] = training
        return mods

    def _with_learned_guard(self, units, row, tweak, *, kind=None, enemy=None):
        if not self.apply_learning:
            return tweak
        scope = self._tag_scope(kind or self.battle_kind, enemy if kind else self._learning_enemy(), row)
        if scope is None or self.tag_learning is None:
            return tweak
        try:
            observations = self.tag_learning.scope_early_deaths(scope)
        except Exception as exc:
            self.r.log.event("tag_learning_error", operation="protection", team_no=row, error=str(exc))
            return tweak
        units_by_name = {u.name: u for u in units}
        hit_kind = (tweak.get("hits") or {}).get("type")
        relevant = {}
        # The encounter exposes a formation slot even when its old occupant
        # is unavailable. Only the optional guard-ahead check needs that name.
        for obs in observations:
            if hit_kind not in ("phys", "magic") or obs["hit_type"] in (None, hit_kind, "mixed"):
                relevant.setdefault((obs["rank"], obs["position"], obs["hit_type"]), obs)
        if not relevant:
            return tweak
        needs = list(tweak.get("need") or ())
        front_positions = [units_by_name[obs["name"]].pos for obs in relevant.values()
                           if obs["position"] == "front" and obs["name"] in units_by_name
                           and units_by_name[obs["name"]].pos is not None]
        kinds = ({hit_kind} if hit_kind in ("phys", "magic") else
                 {obs["hit_type"] for obs in relevant.values()} & {"phys", "magic"})
        has_shield = any(ST.ability_score(u, "shield") > 0 for u in units)
        if not has_shield and front_positions and any(u.pos is not None and u.pos < min(front_positions)
                                   and (u.kind == "tank" or any(ST.can_stand_in(u, k) for k in kinds or {None}))
                                   for u in units):
            needs.append("tank")
        elif not has_shield and front_positions and any(ST.can_heal(u) for u in units):
            needs.append("heal")
        guarded = {**tweak, "need": list(dict.fromkeys(needs))}
        baseline = ST.ability_tweak(guarded, None, tweak.get("targets"))["tag_weights"]
        priority = dict(tweak.get("tag_weights") or {})
        # For a middle/back casualty, a tank alone doesn't explain the observed
        # loss. Prefer protection usable by that lineup without forcing a role.
        if kinds:
            for damage_kind in kinds:
                attack_down = "patkdown" if damage_kind == "phys" else "matkdown"
                durability = "ptank" if damage_kind == "phys" else "mtank"
                priority[attack_down] = 1.25 * baseline.get(attack_down, 1.0)
                if front_positions:
                    priority[durability] = 1.25 * baseline.get(durability, 1.0)
        for tag in ("heal", "shield"):
            priority[tag] = 1.25 * baseline.get(tag, 1.0)
        return {**guarded, "tag_weights": priority,
                "learned_protection": list(relevant.values())}

    def _capture_tag_attempt(self, row, members, roles) -> None:
        if self.battle_kind == "boss" and row > self._boss_teams():
            self.tag_attempts.pop(row, None)
            return
        names = [name for card, name in zip(members, self.face_names) if card is not None]
        if not names:
            self.tag_attempts.pop(row, None)
            return
        enemy = self._learning_enemy()
        scope = self._tag_scope(self.battle_kind, enemy, row)
        known = [name for name in names if name]
        weights = self._tag_weights(self.battle_kind, enemy, row)
        members_seen = []
        for slot, (card, name) in enumerate(zip(members, self.face_names), 1):
            if card is not None:
                pos = self.chars.pos(name) if name and names.count(name) == 1 else None
                members_seen.append({"name": name, "slot": slot, "pos": pos})
        positions = [m["pos"] for m in members_seen if m["pos"] is not None]
        rank_kind = "complete" if len(positions) == len(members_seen) else "known_members_only"
        for member in members_seen:
            pos = member["pos"]
            member["front_rank"] = None if pos is None else 1 + sum(p < pos for p in positions)
            member["rank_scope"] = "unknown" if pos is None else rank_kind
        profiles = {
            name: {**member, "role": roles.get(name), "attr": members[member["slot"] - 1].attr,
                   "unlisted": self.chars.owns(name) is False, "scores": self._tag_profile(name, {}),
                   "applied_scores": self._tag_profile(name, weights)}
            for member in members_seen if (name := member["name"]) and names.count(name) == 1
        }
        # Use the member bar even if the selected plan changed or report scanning is disabled.
        if not self._multi_boss():
            self.last_team = [name or "?/?" for name in names]
            self.recruit_team = [(name, roles.get(name) or card.role, card.attr)
                                 for card, name in zip(members, self.face_names) if card is not None]
            self.last_front, self.last_had = self._actual_guards(self.recruit_team, weights)
        stage = self._battle_stage(enemy)
        mods = self._mods(known)
        self.tag_attempts[row] = {
            "id": uuid4().hex, "scope": scope, "profiles": profiles, "names": names,
            "stage": stage,
            "simulate": bool(self._mzq_enabled() and stage and row == 1 and self.battle_kind in ("boss", "extreme")
                             and not self.attempt and not self._multi_boss() and "verified_relics" in mods
                             and not (self.tweak or {}).get("no_est")),
            "mods": mods,
            "tag": self._damage_tag(self.battle_kind, self.targets),
            "enemy_profile": {"name": enemy, "targets": self.targets, "guide": dict(self.tweak or {})},
            "metadata": {"team_size": len(names), "conditions": {
                "area": self.area, "attempt": self.attempt, "targets": self.targets,
                "road_lineup": getattr(self, "road_lineup", None) if self.battle_kind == "normal" else None,
                "members": members_seen, "position_basis": "base_database", "series": dict(self.series),
                "relic_mods": self._relic_mods(),
                "game_difficulty": 5, "play_tier": self.tier.n,
                "hit_type": ((self.tweak or {}).get("hits") or {}).get("type"),
            }},
            "committed": None,
        }
        snapshot = self.tag_attempts[row]
        relic_book = getattr(getattr(self, "relics", None), "book", None)
        relics = None if relic_book is None else {
            "items": [{"id": entry.get("id"), "quantity": entry["quantity"]} for entry in relic_book.entries],
            "points": dict(relic_book.points), "coins": self.hud.get("coins"), "members": self.hud.get("chars"),
        }
        self.r.log.event("tag_snapshot", n=self.battles + 1, team_no=row, attempt=self.attempt, names=names,
                         snapshot=snapshot["id"], members=members_seen, battle=self.battle_kind,
                         enemy=enemy, stage=stage, mods=snapshot["mods"], relics=relics, area=self.area,
                         enemy_levels=self.enemy_levels, enemy_max_hp=self.enemy_max_hp,
                         road_lineup=getattr(self, "road_lineup", None) if self.battle_kind == "normal" else None)

    def _actual_guards(self, cards, weights):
        tweak = getattr(self, "team_guard_tweak", None) or self.tweak
        actual = [ST.Unit(i, role, attr, name=name, pos=self.chars.pos(name),
                          abilities=self._tag_profile(name, weights))
                  for i, (name, role, attr) in enumerate(cards)]
        front = ST.front_guard(actual, tweak)
        exposed = front
        if self.battle_kind == "boss" and actual and all(u.pos is not None for u in actual):
            first = min(actual, key=lambda u: u.pos)
            exposed = first if sum(u.pos == first.pos for u in actual) == 1 else None
        stand_in = (exposed.name, ST.tank_score(exposed, ((tweak or {}).get("hits") or {}).get("type"))) if exposed and (self.battle_kind == "boss" or exposed.kind != "tank") else None
        had = (["tank"] if front else []) + (["heal"] if any(ST.can_heal(unit) for unit in actual) else [])
        return stand_in, had

    @staticmethod
    def _hud_order(gray, templates):
        """Match all member-bar portraits to distinct live HP slots."""
        x0, dx, width, hp_top, _ = CD.BATTLE_HP
        start = x0 - 18
        strip = gray[hp_top - 125:hp_top - 2, start:x0 + dx * (CD.SLOTS - 1) + width + 18]
        scale, matches = RP.find_faces(strip, list(templates.values()), RP.SCALES[::2])
        by_slot = {}
        for name, match in zip(templates, matches):
            if match is None or match[0] < 0.80:
                return None
            _, (x, _, w, _) = match
            center = start + x + w / 2
            slot = round((center - x0 - width / 2) / dx)
            if slot in by_slot or abs(center - (x0 + dx * slot + width / 2)) > width / 2:
                return None
            by_slot[slot] = name
        slots = range(CD.SLOTS - 1, CD.SLOTS - 1 - len(templates), -1)
        if set(slots) != by_slot.keys():
            return None
        return tuple(by_slot[slot] for slot in slots), scale

    @staticmethod
    def _hud_anchor_score(gray, slot, template):
        x0, dx, width, hp_top, _ = CD.BATTLE_HP
        x = x0 + dx * slot
        patch = gray[hp_top - 125:hp_top - 2, x:x + width]
        return cv2.minMaxLoc(cv2.matchTemplate(patch, template, cv2.TM_CCOEFF_NORMED))[1]

    @staticmethod
    def _scaled_hud_faces(faces, scale):
        return {name: cv2.resize(face, (round(face.shape[1] * scale), round(face.shape[0] * scale)),
                                 interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR)
                for name, face in faces.items()}

    def _boss_hud_members(self, img, hp, anchor, previous):
        gray = cv2.cvtColor(to_norm(img), cv2.COLOR_BGR2GRAY)
        if anchor is None and self._hp_anchor is not None:
            anchor = self._hp_anchor
        if anchor is None:
            matches = []
            for row, sample in self.tag_attempts.items():
                faces = sample.get("hud_faces")
                match = self._hud_order(gray, faces) if faces else None
                if match:
                    order, scale = match
                    rivals = {str((r, n)): f for r, party in self.tag_attempts.items() if r != row
                              for n, f in party.get("hud_faces", {}).items()}
                    matches.append((row, sample["id"], order, self._scaled_hud_faces(faces, scale),
                                    self._scaled_hud_faces(rivals, scale)))
            if len(matches) == 1:
                anchor = matches[0]
        if anchor:
            row, identity, order, faces, rivals = anchor
            live = [(CD.SLOTS - i - 1, name) for i, name in enumerate(order) if hp[i] > 0]
            verified = self.tag_attempts.get(row, {}).get("id") == identity and bool(live)
            for slot, name in live:
                score = self._hud_anchor_score(gray, slot, faces[name])
                if score < (.90 if len(live) == 1 else .80) or (len(live) == 1 and any(
                        self._hud_anchor_score(gray, slot, other) >= score - .08 for other in rivals.values())):
                    verified = False
                    break
            if verified:
                members = []
                for i, name in enumerate(order):
                    before = previous.get(name)
                    if hp[i] > 0:
                        state = "alive"
                    elif before in ("empty_bar", "possibly_down"):
                        state = "possibly_down"
                    else:
                        state = "empty_bar"
                    members.append(dict(slot=CD.SLOTS-i, name=name, hp_ratio=hp[i], state=state,
                                        hp_returned=state == "alive" and before == "possibly_down"))
                return row, members, anchor
        return None, [dict(slot=CD.SLOTS-i, name=None, hp_ratio=value if value else None,
                           state="unknown", hp_returned=False) for i, value in enumerate(hp)], None

    def _observe_team_hp(self, img, second):
        # A reset timer does not identify a Boss row. Require one unambiguous
        # match against the actual member-bar portraits in this frame.
        candidates = {row: sample for row, sample in self.tag_attempts.items()
                      if sample.get("hud_faces") and sample.get("scope") is not None}
        if not candidates or (self._hp_anchor is None and second > 3):
            return
        gray = cv2.cvtColor(to_norm(img), cv2.COLOR_BGR2GRAY)
        if self._hp_anchor is None:
            matched = [(row, match) for row, sample in candidates.items()
                       if (match := self._hud_order(gray, sample["hud_faces"])) is not None]
            if len(matched) != 1:
                return
            row, (order, scale) = matched[0]
            sample = candidates[row]
            hp = CD.battle_hp(img, len(order))
            if sample.get("verified_hp") or len(hp) != len(order) or min(hp) <= 0.05:
                return
            scaled = self._scaled_hud_faces(sample["hud_faces"], scale)
            rivals = self._scaled_hud_faces(
                {str((other, name)): face for other, party in candidates.items() for name, face in party["hud_faces"].items()
                 if other != row}, scale)
            self._hp_anchor = (row, sample["id"], order, scaled, rivals)
            sample["hud_order"] = order
            sample["verified_hp"] = [(second, hp)]
            return
        row, attempt_id, order, scaled, rivals = self._hp_anchor
        sample = candidates.get(row)
        if sample is None or sample["id"] != attempt_id:
            self._hp_anchor = None
            return
        samples = sample["verified_hp"]
        if second <= samples[-1][0]:
            return
        hp = CD.battle_hp(img, len(order))
        alive = [(CD.SLOTS - index - 1, name) for index, name in enumerate(order) if hp[index] > 0.05]
        if not alive:
            return  # An empty HUD supplies no team or death evidence.
        for slot, name in alive:
            score = self._hud_anchor_score(gray, slot, scaled[name])
            if score < (0.90 if len(alive) == 1 else 0.80):
                self._hp_anchor = None
                return
            if len(alive) == 1 and any(self._hud_anchor_score(gray, slot, rival) >= score - 0.08
                                      for rival in rivals.values()):
                self._hp_anchor = None
                return
        samples.append((second, hp))

    @staticmethod
    def _early_deaths(sample):
        order = sample.get("hud_order", ())
        samples = sample.get("verified_hp", ())
        if not order or not samples:
            return {}
        hit_type = sample["metadata"].get("conditions", {}).get("hit_type")
        hit_type = hit_type if hit_type in ("phys", "magic", "mixed") else None
        deaths = {}
        # Work backward so later verified recovery invalidates every earlier
        # zero streak for that portrait.
        recovered = set()
        for (second, first), (confirmed, after) in reversed(list(zip(samples[1:], samples[2:]))):
            recovered.update(index for index, hp in enumerate(after) if hp > 0.05)
            if second > 15:
                continue
            if confirmed - second > 3 or not any(hp >= 0.30 for hp in after):
                continue
            for index, name in enumerate(order):
                if index not in recovered and first[index] <= 0.02 and after[index] <= 0.02:
                    deaths[name] = {"rank": index + 1, "second": second, "hit_type": hit_type}
        return deaths

    def _needs_hp_followup(self):
        if self._hp_anchor is None:
            return False
        row = self._hp_anchor[0]
        sample = self.tag_attempts.get(row, {})
        frames = sample.get("verified_hp", ())
        return bool(self._early_deaths(sample) or
                    (frames and frames[-1][0] <= 15 and min(frames[-1][1]) <= 0.02))

    def _opening_death(self, sample):
        return next((name for name, death in self._early_deaths(sample).items() if death["rank"] == 1), None)

    def _settle_tag_attempts(self) -> None:
        if self.tag_learning is None or self.tag_result is None:
            return
        for row, sample in self.tag_attempts.items():
            if sample["scope"] is None:
                continue
            result = self.boss_lineups.get(row, {}).get("result") if self._multi_boss() else self.tag_result
            if result == "unused":
                continue
            result = result or "unknown"
            metadata = dict(sample["metadata"])
            lineup = self.boss_lineups.get(row, {}) if self.battle_kind == "boss" else {}
            if lineup.get("final_hp"):
                metadata.setdefault("final_hp", lineup["final_hp"])
            if lineup.get("how"):
                metadata.setdefault("cause", lineup["how"])
            deaths = self._early_deaths(sample)
            if "damage_input" in sample:
                self._tag_damage_evidence(row, *sample["damage_input"])
                if sample["metadata"].get("source"):
                    metadata["source"] = sample["metadata"]["source"]
                metadata["damage_survivor_conditioned"] = bool(deaths and sample.get("evidence"))
            if sample.get("verified_hp"):
                metadata.update(opening_hp=list(sample["verified_hp"]), hp_team_verified=True,
                                hp_order=sample["hud_order"],
                                front_need=self._opening_death(sample) or False)
            if not self._multi_boss():
                metadata.update(seconds=self.last_secs, game_seconds=self.last_game)
                if self.timed_hp:
                    metadata.setdefault("final_hp", self.timed_hp[-1][1])
            evidence = sample.get("evidence", {})
            committed = (result, metadata, evidence, deaths)
            if committed == sample["committed"]:
                continue
            try:
                self.tag_learning.record_attempt(
                    sample["id"], sample["scope"], sample["profiles"], result,
                    enemy_profile=sample["enemy_profile"], metadata=metadata,
                    early_deaths=deaths if sample.get("verified_hp") else None, **evidence)
                sample["committed"] = committed
            except Exception as exc:
                self.r.log.event("tag_learning_error", operation="settle", team_no=row, error=str(exc))

    def _tag_damage_evidence(self, row, names, shares, result) -> None:
        sample = self.tag_attempts.get(row)
        if (self.tag_learning is None or sample is None or sample["scope"] is None
                or result == "unused"
                or names != sample["names"] or len(names) != len(sample["profiles"])
                or not all(n in shares for n in names)):
            return
        sample["metadata"]["same_team"] = True
        deaths = self._early_deaths(sample)
        if sample.get("damage_cohort") == deaths:
            return
        sample["damage_input"] = (list(names), dict(shares), result)
        sample["damage_cohort"] = deaths
        sample.pop("evidence", None)
        sample["metadata"].pop("source", None)
        tag = sample["tag"]
        expected = {}
        if sample.get("simulate") and self._mzq_enabled() and self.advisor is not None and all(self.advisor.knows(n) for n in names):
            try:
                expected = self.advisor.predict_shares(
                    names, sample["stage"], sample["mods"])
            except AD.Incomparable as exc:
                self._pause_mzq_on_error(exc)
                self.r.log.event("tag_learning_error", operation="predict", team_no=row, error=str(exc))
        source = "simulation"
        if not expected:
            scores = {name: sample["profiles"][name]["scores"].get(tag) for name in names}
            if any(score is None or not 0 <= score < 100 for score in scores.values()):
                return
            # Static score = 100 * raw / (scale + raw). The common scale cancels.
            raw = {name: score / (100 - score) for name, score in scores.items()}
            total = sum(raw.values())
            if total <= 0:
                return
            expected = {name: value / total for name, value in raw.items()}
            source = "static_tag_inverse"
        subjects = [n for n in names if n not in deaths and expected.get(n, 0) >= 0.01
                    and sample["profiles"][n]["scores"].get(tag, 0) > 0]
        actual_total = sum(shares[n] for n in subjects) if deaths else 1.0
        expected_total = sum(expected[n] for n in subjects) if deaths else 1.0
        if len(subjects) >= 2 and actual_total > 0 and expected_total > 0:
            sample["metadata"]["source"] = source
            sample["evidence"] = {
                "observed": {n: {tag: shares[n] / actual_total} for n in subjects},
                "expected": {n: {tag: expected[n] / expected_total} for n in subjects},
                "attribution": {n: [tag] for n in subjects},
            }

    # ---- 真机伤害 ----
    def _faces(self, s: Seen, boss_tab: int = 0, members=None) -> bool:
        """开打之前：把成员栏里每个位置的头像截下来、认一下是谁（打完去伤害报告里找同一张脸）。总是返回 True。
        首领战要翻三个页签才到「战斗开始」，那时成员栏里是第 3 队（常常是空的）：所以首领战在离开第 1 队的页签时就截（boss_tab=1），
        到点「战斗开始」时（boss_tab=3）已经有第 1 队的头像就不再截。"""
        self.report_done = False                     # 新的一场：伤害报告还没看
        self.last_secs = self.last_game = None
        self.last_shares = {}
        if boss_tab == 1:
            self.boss_lineups.clear()
        if boss_tab <= 1:
            self.defeat_next_pending = self.defeat_next_report_checked = self.defeat_next_report_full = False
            self.tag_attempts.clear()
            self.tag_result = None
            self.timed_hp = []
            self.report_teams.clear()
            self.report_attempts.clear()
            self.report_row = self.report_waits = 0
        self.faces, self.face_names, self.faces_tab = [], [], boss_tab
        try:
            if members is None:
                members = CD.member_cards(self.r.book, s.img)
            self.face_names = [self.chars.identify(c.fp, c.role, c.attr)[0] if c else None for c in members]
        except Exception as e:
            if boss_tab:
                self.boss_lineups[boss_tab] = {"team": [], "had": [], "front": None, "front_tough": None}
            self.r.log.say(f"      成员栏识别失败，本队跳过伤害报告：{e}")
            return True
        roles = {n: self.chars.role_as(n) or c.role or self.chars.roster.get(n, {}).get("role")
                 for n, c in zip(self.face_names, members) if n and c}
        self.last_roles = roles
        try:
            self._capture_tag_attempt(boss_tab or 1, members, roles)
        except Exception as exc:
            self.tag_attempts.pop(boss_tab or 1, None)
            self.r.log.event("tag_learning_error", operation="capture", team_no=boss_tab or 1, error=str(exc))
        if boss_tab:
            cards = [(name, roles.get(name) or card.role, card.attr)
                     for card, name in zip(members, self.face_names) if card is not None]
            stand_in, had = self._actual_guards(cards, self._tag_weights(self.battle_kind, self._learning_enemy(), boss_tab))
            self.boss_lineups[boss_tab] = {
                "team": list(dict.fromkeys(n for n in self.face_names if n)), "had": had,
                "front": stand_in[0] if stand_in else None, "front_tough": stand_in[1] if stand_in else None,
            }
        if not (self.report_on or self.tag_learning is not None) or self.team_mode != "role":
            return True
        try:
            self.faces = RP.member_faces(s.img)
            sample = self.tag_attempts.get(boss_tab or 1)
            if sample and len(sample["profiles"]) == len(sample["names"]) and len(sample["names"]) >= 2:
                hud_faces = {name: face for name, face in zip(self.face_names, self.faces)
                             if name in sample["profiles"] and face is not None}
                if len(hud_faces) == len(sample["names"]):
                    sample["hud_faces"] = hud_faces
            if not boss_tab:
                self.last_roles = roles
        except Exception as e:  # noqa: BLE001  这一步出什么错都不该挡住开打
            self.faces, self.face_names = [], []
            self.r.log.say(f"      （记成员栏头像时出错：{type(e).__name__}: {e}——这一场不看伤害报告）")
        if boss_tab and any(face is not None for face in self.faces):
            self.report_teams[boss_tab] = (self.faces, self.face_names, roles)
        return True

    def _damage_report(self, s: Seen, where: str = "win") -> bool:
        """点开「伤害报告」，读每个人打了多少，记下来，点「确认」关掉。点开过返回 True（主流程重新看画面）。
        where：win = 普通战 / 极难的 WIN!（按钮在右上角）；boss = 首领战的 WIN!（按钮在「第 N 战 胜利」那一行）；defeat = 战斗失败（右上角）。
        只点这一个按钮和弹窗里的「确认」；弹窗开着却认不出来、也关不掉，就停下（拿不准就停）。"""
        r = self.r
        if self.battle_kind == "boss" and where in ("boss", "defeat"):
            self._boss_results(s.img)
        splash = where == "defeat_next"
        if (not self.report_on or self.team_mode != "role"
                or (self.defeat_next_report_checked if splash else self.report_done)):
            return False
        if where == "defeat" and self.defeat_next_report_full and not self._multi_boss():
            return False
        if splash:
            self.defeat_next_report_checked = True
            if self._multi_boss():
                # The splash has one unlabelled button. The next page has the indexed reports.
                r.log.event("damage_report", ok=False, why="unindexed_multi_boss", where=where)
                return False
        norm = to_norm(s.img)
        row_layout = where in ("boss", "defeat")
        rows = sorted(self.report_teams) if self.battle_kind == "boss" else [1]
        row = next((team for team in rows if row_layout and self.report_attempts.get(team, 0) < 2
                    and RP.boss_button(norm, team)), None)
        if row is not None:
            self.report_row = row
            if where == "defeat" and self.tries:
                entry = self.tries[-1].get("by_team", {}).get(row)
                if entry is not None and entry.get("how") is None:
                    entry["how"] = self.boss_lineups.get(row, {}).get("how")
            if row in self.report_teams:
                self.faces, self.face_names, _ = self.report_teams[row]
            box = RP.result_row_box(row)
        else:
            if not splash and (self.report_attempts or where == "boss" or (where == "defeat" and self._multi_boss())):
                wait_limit = 6 if where == "boss" and not RP.boss_row_visible(norm, 1) else 2
                if self.report_waits < wait_limit and any(self.report_attempts.get(team, 0) < 2 for team in rows):
                    self.report_waits += 1
                    r.pause(0.5)
                    return True
                self.report_done = True
                return False
            matched = self._defeat_mark(s, "btn_defeat_next_report") if splash else None
            seen, note = (True, "defeat_next template") if matched else RP.button_seen(s.img, r.book)
            if not seen:                             # 这张画面上没有「伤害报告」（已经翻到「获得道具」那张了，或者按钮没认出来）
                if where == "defeat" and self.report_waits < 2:
                    self.report_waits += 1
                    r.pause(0.5)
                    return True
                if not splash:
                    self.report_done = True
                r.log.say(f"      这张画面右上角没看到「伤害报告」（{note}），这一场不看伤害。")
                r.log.event("damage_report", ok=False, why="no_button", note=note, where=where)
                return False
            box = matched or RP.BTN_WIN
            self.report_row = 0
            if self.battle_kind == "boss" and 1 in self.report_teams:
                self.faces, self.face_names, self.last_roles = self.report_teams[1]
        if not any(face is not None for face in self.faces):
            if not splash:
                self.report_done = True
            return False
        if row is None and not splash:
            self.report_done = True
        elif row is not None:
            self.report_attempts[row] = self.report_attempts.get(row, 0) + 1
        if r.tap(s, box, f"伤害报告（第 {row or 1} 队）") == "changed":
            return True
        back = ("defeat", "defeat_next") if where in ("defeat", "defeat_next") else ("win", "win_next", "win_crown")
        rep, s2, last = None, s, None
        for i in range(6):                           # 弹窗弹出来、条长到位要一点时间：两次看到的条一样长才算稳了
            r.pause(0.9 if i == 0 else 0.45)
            s2 = r.look()
            rep = RP.read_report(s2.img, self.faces, numbers=False)
            if rep.open and rep.rows:
                now = [x["ratio"] for x in rep.rows]
                if now == last:
                    break
                last = now
            elif rep.close is not None and (rep.matched or i >= 1):
                break
        if rep.open and rep.rows:
            rep = RP.read_report(s2.img, self.faces)     # 稳了：这一次连数字一起读
        shot = r.log.shot(s2.img, "damage_report", png=True)
        if rep.close is None and s2.page in back and not rep.title:
            r.log.say("      点了「伤害报告」但弹窗没出来，这一场不看了。")
            r.log.event("damage_report", ok=False, why="not_opened", shot=shot, where=where)
            return True
        self._dismiss_damage_report(s2, rep, shot, where, back)
        return True

    def _dismiss_damage_report(self, s: Seen, report: "RP.Report", shot: str, where: str,
                               back: tuple[str, ...]) -> None:
        """Finish this report on the UI thread, using the first close animation for learning."""
        r = self.r
        pending = report.close is not None or bool(report.matched)
        learning_error = None
        timing = None

        def close_once(seen: Seen, box: NBox, label: str, wait: float) -> Seen:
            nonlocal pending, learning_error, timing
            remaining = wait
            outcome = None
            try:
                outcome = r.tap(seen, box, label)
            finally:
                if pending:
                    pending = False
                    started = time.perf_counter()
                    try:
                        self._record_damage(report, shot, where)
                    except Exception as exc:
                        learning_error = exc
                    elapsed = time.perf_counter() - started
                    if outcome == "tapped":
                        remaining = max(0.0, wait - elapsed)
                    timing = {
                        "tap": outcome, "learn_ms": round(elapsed * 1000, 1),
                        "budget_ms": round(wait * 1000, 1),
                        "overlap_ms": round((wait - remaining) * 1000, 1),
                        "remaining_ms": round(remaining * 1000, 1),
                    }
            r.pause(remaining)  # Also checks stop/limits when the full wait was covered.
            return r.look()

        try:
            if report.close is None:
                for _ in range(2):
                    s = close_once(s, RP.CLOSE_GUESS, "确认（弹窗不是认识的样子，按大弹窗的按钮常在的位置点）",
                                   0.9 * self.patience + self.beat)
                    if s.page in back:
                        r.log.say("      伤害报告的弹窗不是我认识的样子，按常见的位置点掉了（截图存了，把记录给我，我照着把读法对上）。")
                        r.log.event("damage_report", ok=False, why="close_by_guess", shot=shot, texts=report.texts[:40], where=where)
                        break
                else:
                    r.log.event("halt", why="damage_report", shot=shot, texts=report.texts[:40])
                    raise Halt("点开了「伤害报告」，但弹窗不是我认识的样子，按常见的位置点了两次也没关掉——请手动把它关掉再重新开始，截图在记录里。"
                               "（不想让它看伤害：界面上把「看伤害报告」的勾去掉）")
            else:
                rep = report
                for _ in range(3):
                    x, y, w, h = rep.close
                    box = (float(x), float(y), float(w), float(h)) if rep.open else (x - 8.0, y - 5.0, w + 16.0, h + 10.0)
                    s = close_once(s, box, "确认（关掉伤害报告）", 0.8)
                    if s.page in back:
                        break
                    rep = RP.read_report(s.img, [], numbers=False)
                    if rep.close is None:
                        break
        finally:
            if timing is not None:
                r.log.event("damage_report_timing", shot=shot, where=where, **timing)
            if learning_error is not None:
                r.log.event("damage_report_learning_error", shot=shot, where=where, error=str(learning_error))
        if learning_error is not None:
            raise learning_error

    def _record_damage(self, rep: "RP.Report", shot: str, where: str = "win") -> None:
        r = self.r
        if self.report_row:
            self.report_attempts[self.report_row] = 2
        slots = [k for k, f in enumerate(self.faces) if f is not None]          # 空位不算人
        names = [self.face_names[k] if k < len(self.face_names) else None for k in slots]
        damage = [rep.damage[k] if k < len(rep.damage) else None for k in slots]
        role_map = self.report_teams[self.report_row][2] if self.report_row in self.report_teams else self.last_roles
        roles = [role_map.get(n) if n else None for n in names]
        result = "lose" if where in ("defeat", "defeat_next") else "win"
        lineup = self.boss_lineups.get(self.report_row or 1, {}) if self.battle_kind == "boss" else {}
        if self._multi_boss():
            result = lineup.get("result", "unknown")
        team_cause = lineup.get("how")
        sim_share = None
        row = self.report_row or 1
        sample = self.tag_attempts.get(row, {})
        early = self._early_deaths(sample)
        stage = sample.get("stage")
        if sample.get("simulate") and self._mzq_enabled() and self.advisor is not None and len(names) == 5:
            try:
                if names == sample.get("names"):
                    sim_share = self.advisor.predict_shares(names, stage, sample["mods"]) or None
            except AD.Incomparable as exc:
                self._pause_mzq_on_error(exc)
                sim_share = None
        learned_enemy = self._learning_enemy()
        res = self.dmg.record([n or "?/?" for n in names], roles, damage, sim_share, battle=self.battle_kind,
                              enemy=learned_enemy, guide_enemy=self.enemy, area=self.area,
                              team_no=row, tier=self.tier.n, learning_enemy=learned_enemy,
                              attempt=self.attempt, seconds=self.last_secs, game=self.last_game, result=result, cause=team_cause,
                              early_deaths=list(early), shot=shot, unit=rep.unit,
                              raw=[v for v, _b in rep.numbers][:30])
        self.dmg.save()
        if self.battle_kind == "boss" and self.boss_dmg is not None:
            res = self.boss_dmg.record([n or "?/?" for n in names], roles, damage, sim_share,
                                              battle="boss", enemy=learned_enemy, guide_enemy=self.enemy, area=self.area, result=result,
                                              cause=team_cause, early_deaths=list(early),
                                              attempt=self.attempt, game=self.last_game, seconds=self.last_secs,
                                              team_no=row, tier=self.tier.n, learning_enemy=learned_enemy,
                                              shot=shot, unit=rep.unit)
            if not self.boss_dmg.save():
                r.log.say("      BOSS 专项伤害记录未保存；原伤害记录不受影响。")
        if self.battle_kind == "normal" and self.road_dmg is not None:
            res = self.road_dmg.record([n or "?/?" for n in names], roles, damage, sim_share,
                                       battle="normal", enemy=self.enemy, result=result, unit=rep.unit,
                                       cause=team_cause, early_deaths=list(early))
            if self.road_dmg.path and not self.road_dmg.save():
                r.log.say("      道中专项记录未保存，本场报告仍在总记录中。")
        self.last_shares = dict(res["shares"]) if res["full"] else {}
        if where == "defeat_next":
            self.defeat_next_report_full = bool(res["full"])
        if sample and "evidence" not in sample:
            metadata = sample["metadata"]
            if res["full"] or "damage" not in metadata:
                metadata.update(damage=[{"name": name, "amount": amount} for name, amount in zip(names, damage)],
                                damage_source=rep.unit,
                                same_team=bool(res["full"] and names == sample["names"]))
        if res["full"]:
            self._tag_damage_evidence(row, names, self.last_shares, result)
        if sample.get("committed") is not None:
            self._settle_tag_attempts()  # A report can arrive after a no-report/unknown upsert.
        if where in ("defeat", "defeat_next") and self.tries:
            entry = self.tries[-1]
            if self.battle_kind == "boss":
                entry = entry.get("by_team", {}).get(self.report_row or 1, {})
            team_cause = team_cause or entry.get("how")
        r.log.event("damage_report", ok=bool(res["full"]), shot=shot, team=names, roles=roles, attempt=self.attempt, cause=team_cause,
                    team_no=self.report_row or 1, shares={n: round(v, 4) for n, v in res["shares"].items()},
                    sim_shares={n: round(v, 4) for n, v in (sim_share or {}).items()}, rate=res["rate"], sim=res["sim"], where=where, result=result,
                    **RP.as_event(rep))
        if not res["full"]:
            r.log.say(f"      伤害报告：弹窗里有 {len(rep.rows) or len(rep.numbers)} 行，上场的 {len(names)} 个人里对上了 {sum(1 for d, n in zip(damage, names) if d is not None and n)} 个"
                      "——没对全，这一场只存截图和原始数字，不调比重。")
            return
        total = float(sum(d for d in damage if d is not None))
        order = sorted(zip(names, damage), key=lambda z: -(z[1] or 0))
        if rep.unit == "bar":
            r.log.say("      伤害报告（数字没读出来，按每个人那根条的长度算的占比）：" + "、".join(f"{n} {d / total * 100:.0f}%" for n, d in order))
        else:
            r.log.say("      伤害报告：" + "、".join(f"{n} {d / total * 100:.0f}%（{d / 1e4:.0f} 万）" for n, d in order)
                      + (f"；合计 {total / 1e4:.0f} 万" if total else ""))
        if sim_share:
            off = sorted(((n, sim_share.get(n, 0.0), res["shares"].get(n, 0.0)) for n in names), key=lambda z: -abs(z[1] - z[2]))
            r.log.say("        战斗估算原来以为：" + "、".join(f"{n} {a * 100:.0f}%" for n, a, _b in sorted(off, key=lambda z: -z[1]))
                      + f"。差得最多的是 {off[0][0]}（估算 {off[0][1] * 100:.0f}%，实际 {off[0][2] * 100:.0f}%）。")

    def _weak_dealers(self, roles) -> tuple[list[str], list[str]]:
        """刚看的那张伤害报告里，哪几个输出角色打得少（下一次换掉）、谁打得多（留着）。只拿“该打输出的人”（攻击 / 破防）来比，
        增益、减益、坦克、治疗不看她自己打了多少。返回（打得少的, 打得多的）；报告没读全返回 ([], [])。"""
        shares = getattr(self, "last_shares", None) or {}
        if len(shares) < 2:
            return [], []
        even = 1.0 / len(shares)
        dealers = [(n, v) for n, v in shares.items() if roles.get(n) in DM.DAMAGE_ROLES]
        weak = [n for n, v in dealers if v < 0.6 * even]
        if not weak and len(dealers) >= 2:
            weak = [min(dealers, key=lambda z: z[1])[0]]
        strong = [n for n, v in dealers if v >= 1.5 * even and n not in weak]
        return weak, strong

    def damage_lines(self, top: int = 40) -> list[str]:
        """到现在为止记过伤害的输出角色（一局结束时写进日志）。"""
        if self.dmg is None:
            return []
        rows = [x for x in self.dmg.table() if x.get("role") in DM.DAMAGE_ROLES]
        if not rows:
            return []
        return ["      真机伤害记录（输出角色，按比重从高到低；比重 1 = 没调过）："] + [
            f"        {x['name']}：比重 {float(x.get('rate', 1.0)):g}，记了 {x['n']} 场，平均占全队 {float(x.get('share', 0)) * 100:.0f}%" for x in rows[:top]]

    def _team_tweak(self) -> dict[str, Any] | None:
        """这一场编队用的对策：对策表里这个敌人的那一条；首领战页面上游戏自己写着“坦克型”的，再加一条“要带坦克”。"""
        tw = self.tweak
        if self.eff_tank and "tank" not in ((tw or {}).get("need") or []):
            tw = dict(tw or {})
            tw["need"] = list(tw.get("need") or []) + ["tank"]
        return tw

    def _on_defeat(self, s: Seen) -> None:
        """战斗失败：先换一套打法「重新挑战」；超过次数就「结束」，回地图撤退（不带奖励，通行证退回），外面再重开。"""
        r = self.r
        splash = s.page == "defeat_next"
        refresh = not splash and self.defeat_next_pending and self.defeat_report
        self.defeat_next_pending = splash
        new_loss = self.fighting
        if new_loss:
            self.fighting = False
            if not self.battle_logged:
                r.log.event("battle_end", n=self.battles + 1, seconds=None, result="lose", battle=self.battle_kind, attempt=self.attempt,
                            team=[] if self._multi_boss() else list(self.last_team), enemy=self.enemy, est=self.last_est)
                self.last_secs = self.last_game = None
                self._remember(False)
            self.battle_logged = False
            self.losses += 1
            r.log.shot(s.img, s.page, png=True)
        if new_loss or refresh:
            multi = self._multi_boss()
            page_how, hp = (None, []) if splash or multi else self._loss_cause(s)
            log = [] if multi else list(self.hp_log)
            if page_how is None and log:             # 普通战 / 极难的失败页面上没有血条：看战斗中最后一次读到的
                alive = [v for v in log[-1][1] if v > 0.02]
                if not (len(alive) >= 2 and sum(alive) / len(alive) > 0.3):      # 只剩一个残血的：当作倒光了（最后一下没赶上读）
                    log.append((log[-1][0] + 0.5, [0.0] * len(log[-1][1])))
            self.lost_how = ST.loss_cause(log, hp if page_how is not None else None)
            by_team = {}
            if self.battle_kind == "boss":
                if not splash:
                    self._boss_results(s.img)
                for team_no, lineup in self.boss_lineups.items():
                    how = self.lost_how
                    if multi or lineup.get("how") == "protection":
                        how = lineup.get("how")
                    if not multi and how == "protection":
                        self.lost_how = how
                    by_team[team_no] = {**lineup, "how": how}
                if multi:
                    self.lost_how = None  # 战斗中的混合血量序列不能归给某一队
            if not multi and 1 in self.tag_attempts:
                metadata = self.tag_attempts[1]["metadata"]
                metadata.update(cause=self.lost_how)
                if hp and page_how is not None:
                    metadata["final_hp"] = hp
            say = {"protection": "有人倒下，存活者中未看到输出。规则候选参考坦克和治疗",
                   "timeout": f"战斗超时，仍有 {sum(v > 0.02 for v in (hp or (log[-1][1] if log else [])))} 人存活。规则候选参考输出替换",
                   "front": "最前排率先倒下，后排血量仍高。规则候选参考前排保护",
                   "collapse": "首位角色倒下时其余成员也已低血量。规则候选参考团队治疗",
                   "wiped": "队伍倒下，血量记录不足以判断原因。规则候选参考攻略和保护能力"}.get(self.lost_how or "")
            if say:
                r.log.say(f"      这一场是{say}。")
            if refresh and not new_loss:
                self.tries[-1].update(how=self.lost_how, by_team=by_team)
            else:
                self.tries.append({"how": self.lost_how, "team": [n for n in self.last_team if "/" not in n], "had": list(self.last_had),
                                   "by_team": by_team, "team_count": self._boss_teams() if multi else 1,
                                   **({"front": self.last_front[0], "front_tough": self.last_front[1]} if self.last_front else {})})
            r.log.event("defeat_cause", how=self.lost_how, by_team=by_team, hp=hp, battle=self.battle_kind, attempt=self.attempt,
                        hp_log=[[t, v] for t, v in log[:: max(1, len(log) // 40)]])
            self.tb = None
            self.team_changed = self.equip_done = self.auto_done = False
            self.defeat_report = True
        if splash:
            if self.defeat_report and self._damage_report(s, "defeat_next"):
                return
            if self.defeat_report:
                self._settle_tag_attempts()  # Persist before the splash can disappear.
            next_box = self._defeat_mark(s, "btn_defeat_next")
            if next_box is None:
                r.pause(0.5)
            else:
                self._tap_wait(s, next_box, "下一步（战斗失败）")
            return
        if self.defeat_report:
            if self._damage_report(s, "defeat"):
                return
            if self.battle_kind == "boss" and self.tries:
                by_team = self.tries[-1]["by_team"]
                for row, lineup in self.boss_lineups.items():
                    entry = by_team.setdefault(row, {})
                    entry.update({key: value for key, value in lineup.items() if value is not None})
            self._finish_defeat_report()
            if (self.attempt <= self._retries() and self.battle_kind == "boss"
                    and (self.area == 5 or not self.reroll["boss3_single"]) and self._boss_teams() < 3):
                count = self._boss_teams()
                needed = 5 * (count + 1)
                available = self.hud.get("chars") or 0
                # 接力提名要求每队五名不同的已识别角色。人数存疑时保留原队数换阵。
                if self.combined_policy is not None:
                    available = min(available, len(self.run_units))
                if available >= needed:
                    self.boss_extra += 1
                    r.log.say(f"      区域 {self.area} 首领本次未通关，重打准备编 {self._boss_teams()} 队。")
                else:
                    r.log.say(f"      尚未确认有 {needed} 名可用角色，保留 {count} 队换阵重打。")
        kind = KIND_CN.get(self.battle_kind, self.battle_kind) + (f"·{self.enemy}" if self.enemy else "")
        if self.attempt <= self._retries():
            if self.battle_kind == "boss":
                self._prepare_boss_teams()
            r.log.say(f"      这一场（{kind}）输了，已经打了 {self.attempt} 次。换一套队伍再打（最多再打 {self._retries() - self.attempt + 1} 次）。")
            self._tap_wait(s, self._defeat_box(s, "retry"), "重新挑战（换一套队伍）")
        else:
            self.want_retreat, self.restart = True, True
            self.why_retreat = f"{kind}打了 {self.attempt} 次都没打过"
            self.arriving = False
            r.log.say(f"      {self.why_retreat}：不打了，撤退重开。")
            r.log.event("gave_up_battle", battle=self.battle_kind, attempts=self.attempt)
            self._request_retreat(s, self._defeat_box(s, "end"), "结束（不再打这一场）")

    def _finish_defeat_report(self) -> None:
        if self.defeat_report:
            self._settle_tag_attempts()
            self.defeat_report = False
            self.attempt += 1
            self._retry_enemy_hp = None

    def _after_defeat_next(self, s: Seen) -> None:
        """Handle the splash leaving without a retry page."""
        if not self.defeat_next_pending or s.page not in (
            "map", "battle_ready", "dlg_end", "lab_home", "result", "dlg_chest_result", "dlg_items",
        ):
            return
        self._finish_defeat_report()
        self.defeat_next_pending = False

    def _on_team(self, s: Seen) -> None:
        if self.want_retreat:
            self._tap_wait(s, BOX["team.cancel"], "取消编队，返回战斗准备")
            return
        if self._route_first_boss_tab(s) or self._fix_sort(s):
            return
        if self.retry_clear_tabs:
            self._clear_retry_team(s)
            return
        if self.combined_policy is not None or self.team_mode == "role":
            self._on_team_role(s)
            return
        r = self.r
        tv = TM.read_team(r.book, s.img)
        if tv.tab:
            self._on_boss_team(s, tv)
            return
        checked = len(tv.cells) - len(tv.free)
        r.log.event("team", members=tv.members, empty=tv.empty_slots, listed=len(tv.cells), checked=checked, free=[c.index for c in tv.free])
        if self._team_settling(tv):
            return
        if tv.empty_slots > 0 and tv.free:
            c = tv.free[0]
            if r.tap(s, c.tap_box, f"上场：名单第 {c.index + 1} 格（成员栏还空 {tv.empty_slots} 个）") != "changed":
                self.team_changed = True
                self.team_expect = (tv.members + 1, c.cx, c.cy)
            r.pause(self.beat)
        elif tv.members == 0:
            if self._team_empty_again(s):
                return
            raise Halt("队伍编组里一个能上场的角色都没有" + self._no_cards_why(s))
        elif self.team_changed and not self.equip_done and self.auto_equip:
            self._tap_wait(s, BOX["team.equip"], "特别装备（队伍换过人，重新自动装备一次）")
        else:
            self._faces(s)
            if r.tap(s, BOX["team.start"], f"战斗开始（{tv.members} 人）") != "changed":
                self.fighting = True
                r.wait_leave(s.page)

    def _select_boss_tab(self, s: Seen, target: int, label: str) -> None:
        self.r.tap(s, (TM.TAB_X[target - 1] - 24, 112, 48, 16), label)

    def _clear_retry_team(self, s: Seen) -> None:
        """释放本次需要清空的队伍，再回到第一队。"""
        current = self._read_boss_tab(s)
        if not current:
            return
        self.retry_clear_steps += 1
        if self.retry_clear_steps > 18:
            raise PageStall(f"编队前没能确认队伍 {self.retry_clear_tabs[0]} 已清空")
        target = self.retry_clear_tabs[0]
        if current != target:
            self._select_boss_tab(s, target, f"重排前切到队伍 {target}")
        elif current == target:
            members = [m for m in CD.member_cards(self.r.book, s.img) if m is not None]
            if members:
                self.r.tap(s, members[-1].tap_box, f"重排前释放队伍 {target} 的角色")
            else:
                self.retry_clear_tabs.pop(0)
                self.retry_clear_steps = 0
                self.r.log.event("retry_team_empty", team=target)
                self.tb = None
        self.r.pause(self.beat)

    def _recruit_combat_candidate(self, names, roles, attrs):
        owned = self.chars.owned()

        def unit(name, role, attr):
            return RC.unit(self.chars, owned, None, name, role, attr, abilities=self._tag_profile(name, {}))

        lineup = [unit(name, self.run_units[name][1], self.run_units[name][0])
                  for name in dict.fromkeys(self.last_team) if name in self.run_units]
        offers = [unit(*card) for card in zip(names, roles, attrs, strict=True)]
        eligible = [i for i, name in enumerate(names) if name not in self.run_units] or list(range(len(names)))
        return RC.combat_recruit(lineup, offers, eligible)

    def _on_choice3(self, s: Seen, what: str) -> None:
        r = self.r
        btns = r.book.find_all(s.img, "btn_choose")
        role_reward = what == "角色加入奖励"
        # 按钮随卡片分别滑入。列正确时，星级和名称仍可能不在识别区内。
        centers = [y + h / 2 for _, (_, y, _, h) in btns]
        if (len(btns) != 3 or max(centers) - min(centers) > 3
                or any(abs(x + w / 2 - (271 + 370 * i)) > 90
                       for i, (_, (x, y, w, h)) in enumerate(btns))):
            self.choice_wait += 1
            if self.choice_wait <= 6:
                r.pause(0.5 * self.patience)
            else:
                self.choice_wait = 0
                r.hand_over(s, f"「{what}」的三个选择按钮没读齐或未对齐，请选择这次奖励")
                r.wait_leave(s.page, 15.0)
            return
        if role_reward:
            # The cards move independently as they enter. Their buttons move with them.
            offsets = [box[1] - CD.RECRUIT_CHOOSE_Y for _, box in btns]
            cards = CD.recruit_cards(r.book, s.img, offsets=offsets)
        if self.team_mode != "role":
            self.choice_wait = 0
            if role_reward:
                names = self._recruit_names(s, cards, offsets) if self.chars else [None] * len(cards)
                options = self._recruit_options(cards, names)
                reward = "recruit"
            else:
                reward, options = self._relic_or_mark_options(s)
            status = r.tap(s, choose_button(btns[0][1]), f"选择（{what}，{len(btns)} 选 1，先选最左边）",
                           think=True)
            if status == "tapped" and r.wait_leave(s.page, 6.0):
                self._log_reward_choice(reward, options, 0, "leftmost")
            return
        # 阶段 3：按规则选
        pick, label, after = 0, "", None
        if what == "角色加入奖励":
            if all(c.role is None for c in cards) and self.choice_wait < 4:      # 卡片还在飞进来，图标没到位
                self.choice_wait += 1
                r.pause(0.5 * self.patience)
                return
            names = self._recruit_names(s, cards, offsets)
            self._observe_pool(s.img, cards, "招募")
            complete = all(names) and len(set(names)) == len(names)
            if not complete and self.choice_wait < 2 and ocr.available():
                self.choice_wait += 1
                r.pause(0.35)
                return
            saved = [self.chars.roster.get(name, {}) if name else {} for name in names]
            attrs = [card.attr or record.get("attr") or self.chars.attrs.get(name)
                     for card, record, name in zip(cards, saved, names)]
            # 职能按实际用法算（有的强力增益被游戏标成了治疗）；增益、强化、减益型看她帮的是物理队还是法队
            roles = [self.chars.role_as(name) or card.role or record.get("role") for name, card, record in zip(names, cards, saved)]
            options = self._recruit_options(cards, names, roles, attrs)
            show = [f"{name}[{CD.ROLE_CN.get(role, '?')}/{CD.ATTR_CN.get(attr, '?')}]" if name else card.text
                    for name, card, role, attr in zip(names, cards, roles, attrs)]
            result = None
            model_pick = None
            unavailable = "候选名单未读全"
            offers = {name: (attr, role) for name, attr, role in zip(names, attrs, roles, strict=True)
                      if name and names.count(name) == 1}
            if complete or (self.combined_rewards_required and len(offers) >= 2):
                preferred = tuple(sorted(set(self.last_team).intersection(self.run_units)))
                waiting, result = self._combined_reward("recruit", names, preferred=preferred)
                if waiting:
                    return
                model_pick = result[0] if result else None
                source = "combined" if result else "journey"
                if result is not None:
                    result = self._resolve_recruit(names, offers, preferred, result)
                elif complete:
                    journey = journey_inputs.value(self, offers)
                    result = journey_inputs.pick_recruit(self, journey, names, offers, preferred) if journey else None
                    unavailable = "招募模型和行程估值均无可用提案"
            if result or self.combined_rewards_required:
                combat_pick, combat = self._recruit_combat_candidate(names, roles, attrs)
                if result:
                    pick, details = result
                    reason = "预计行程收益最高"
                    if review := details.get("recruit_review"):
                        reason = {"l1l2_hard_clear": "复评优先提升极难与首领胜率",
                                  "long_term": "复评综合关键战、未来队友和首领接力后改选",
                                  "fielded_close": "胜率接近，优先能在极难或首领战出场的角色",
                                  "l1l2_normal_speed": "复评优先加快普通战斗用时",
                                  "journey": "后续行程复评收益最高",
                                  "owned": "复评持平，优先自有角色",
                                  "model_priority": "复评持平，沿用模型提名",
                                  "mark_thinning": "复评持平，优先压缩后续属性印记池",
                                  "fallback": "复评持平，从剩余候选中选取",
                                  "card_order": "复评持平，使用原有顺序"}.get(review["reason"], reason)
                        if review["reason"] == "journey":
                            source = "journey_review"
                else:
                    pick, details, source = combat_pick, {}, "combat_strength"
                    reason = ("按当前练度和可组队的战斗潜力选人" if combat["candidates"][pick]["scores"] is not None
                              else "能力未核实，按识别与持有状态选人")
                    r.log.event("recruit_model_unavailable", area=self.area, col=self.col, options=names, reason=unavailable)
                    r.log.say(f"      {unavailable}，{reason}。")
                decision_source = self._say_reward_pick("recruit", names, pick, details, model_pick=model_pick)
                r.log.event("journey_decision", decision="recruit", options=names, pick=pick, method=source,
                            decision_source=decision_source, recruit_combat=combat, **details)
                label = f"选择第 {pick + 1} 个（{show[pick]}，{reason}）"
                status = r.tap(s, choose_button(btns[pick][1]), label, think=True)
                if status != "tapped" or not r.wait_leave(s.page, 6.0):
                    return
                event = dict(cards=[[c.role, c.attr] for c in cards], resolved=list(zip(roles, attrs)), names=names,
                             pick=pick, roster=dict(self.roster), decision=source)
                self._log_reward_choice("recruit", options, pick, source)
                self._confirm_recruit(event, roles[pick], names[pick], attrs[pick])
                self.choice_wait = 0
                return
            sides = [self.chars.atk(n) for n in names]
            owned = self.chars.owned()
            unlisted = [self.chars.owns(name) is False for name in names]
            remaining = range(2) if self.area <= 3 else (1,)
            boss_index = next((i for i in remaining if self.bosses[i] in self.counters),
                              next((i for i in remaining if self.bosses[i]), None))
            boss_name = self.bosses[boss_index] if boss_index is not None else None
            boss_enemy = getattr(self, "scout_learning", {}).get(boss_index, boss_name)
            guide = self._tag_guide(self.counters.get(boss_name))
            tags = [self.chars.tags(n) for n in names]
            road_weights = self._tag_weights("normal", None, 1)
            boss_weights = self._tag_weights("boss", boss_enemy, 1)
            boss_profiles = {n: self._tag_profile(n, boss_weights)
                             for n in set(self.run_units) | {name for name in names if name}}
            roster_units = [
                RC.unit(self.chars, owned, None, name, role, attr, abilities=self._tag_profile(name, road_weights))
                for name, (attr, role) in self.run_units.items()
            ]
            boss_roster = [
                RC.unit(self.chars, owned, None, name, role, attr, abilities=boss_profiles[name])
                for name, (attr, role) in self.run_units.items()
            ]
            boss_offers = [RC.unit(self.chars, owned, None, n, role, attr, abilities=boss_profiles.get(n))
                           for n, role, attr in zip(names, roles, attrs)]
            available = [i for i, n in enumerate(names) if not n or n not in self.run_units]
            # Confirmed cards stay selectable, including borrowed cards; an
            # already recruited version cannot fill an additional roster slot.
            availability = available if available and len(available) < len(names) else None
            needed = set(guide.get("always", [])) | set(guide.get("need", []))
            hit_kind = (guide.get("hits") or {}).get("type")

            def front(unit):
                return unit.pos is not None and (unit.kind == "tank" or (
                    not guide.get("official_tank") and ST.can_stand_in(unit, hit_kind)))

            need_tank = "tank" in needed and not any(front(unit) for unit in boss_roster)
            need_heal = "heal" in needed and sum(ST.can_heal(unit) for unit in boss_roster) < (
                guide.get("heal_min") or guide.get("heals") or 1)
            missing_tags = frozenset(tag for tag in (guide.get("want") or ())
                                     if not ST.guide_effect_count(boss_roster, frozenset([tag])))
            eligible = [i for i in available if (need_tank and front(boss_offers[i]))
                        or (need_heal and ST.can_heal(boss_offers[i]))
                        or (missing_tags and ST.guide_effect_count([boss_offers[i]], missing_tags))] or None
            boss_row = 1
            if guide and not eligible:
                teams = self.teams_final if boss_index == 1 else self.teams_mid
                targets = (guide.get("sides") or [guide.get("side")])[:teams]
                for row in range(1, len(targets) + 1):
                    eligible = RC.side_recruits(self.chars, owned, self.run_units, names, roles, targets[:row],
                                                guide=guide, ability_profiles=boss_profiles)
                    if eligible:
                        boss_row = row
                        break
            wants = {"roles": [r for r, missing in (("tank", need_tank), ("heal", need_heal)) if missing],
                     "tags": sorted(missing_tags)}
            boss_targets = RC.boss_trial_targets(guide)
            boss_sides = guide.get("sides") or [guide.get("side")]
            road_tweak = self._tag_tweak({"road_opening": True}, road_weights, self.recruit_side, "multi")
            actual_team = self.recruit_team if self.recruit_win else []
            preliminary_tweak = self._tag_tweak({**guide, "road_opening": True}, road_weights, self.recruit_side, "multi")
            context = RC.recruit_context(roster_units, [card[0] for card in actual_team],
                                         self.recruit_side, preliminary_tweak)
            pick, why = ST.choose_recruit(list(zip(roles, attrs)), self.roster, tags=tags,
                                          atks=sides, aids=[self.chars.aid(n) for n in names], side=self.recruit_side, wants=wants,
                                          unlisted=unlisted, eligible=eligible or availability,
                                          names=names, roster=context, targets="multi", tweak=preliminary_tweak,
                                          abilities=[self._tag_profile(n, road_weights) for n in names])
            original_pick, trial = pick, {}
            independent_roster = bool(set(self.run_units).difference(names))
            if len(btns) == 3 and (independent_roster or self.recruit_win):
                candidates = set(self.run_units) | {n for n in names + [card[0] for card in actual_team] if n}
                count = self.teams_final if boss_index == 1 else self.teams_mid if boss_index == 0 else 1
                row_profiles, row_tweaks = {}, {}
                for row in range(1, count + 1):
                    weights = self._tag_weights("boss", boss_enemy, row)
                    side = boss_sides[row - 1] if row <= len(boss_sides) else guide.get("side")
                    row_profiles[row] = {name: self._tag_profile(name, weights) for name in candidates}
                    row_guide = self._with_learned_guard(boss_roster, row, guide, kind="boss", enemy=boss_enemy)
                    row_tweaks[row] = self._tag_tweak(row_guide, weights, side, boss_targets)
                later_boss = None
                later_name = self.bosses[1] if boss_index == 0 else None
                later_guide = self._tag_guide(self.counters.get(later_name))
                if independent_roster and later_guide:
                    later_enemy = getattr(self, "scout_learning", {}).get(1, later_name)
                    later_targets = RC.boss_trial_targets(later_guide)
                    later_sides = later_guide.get("sides") or []
                    later_profiles, later_tweaks = {}, {}
                    for row in range(1, self.teams_final + 1):
                        weights = self._tag_weights("boss", later_enemy, row)
                        side = later_sides[row - 1] if row <= len(later_sides) else later_guide.get("side")
                        later_profiles[row] = {name: self._tag_profile(name, weights) for name in candidates}
                        row_guide = self._with_learned_guard(boss_roster, row, later_guide, kind="boss", enemy=later_enemy)
                        later_tweaks[row] = self._tag_tweak(row_guide, weights, side, later_targets)
                    later_boss = dict(guide=later_guide, teams=self.teams_final, profiles=later_profiles,
                                      tweaks=later_tweaks)
                roster_trial = ({
                    "run_units": self.run_units, "boss_teams": count, "boss_row_tweaks": row_tweaks,
                    "road_tweak": road_tweak, "later_boss": later_boss,
                } if independent_roster else {})
                def simulate_offer(row, lineups):
                    if (self.advisor is None or not self._mzq_enabled() or not boss_enemy
                            or count != 1 or len(boss_sides) > 1 or guide.get("no_est")):
                        return None
                    stage = self.advisor.stage(boss_enemy, 3 if boss_index == 0 else 5)
                    if stage is None:
                        return None
                    mods = self._mods(sorted({name for lineup in lineups for name in lineup if name}))
                    if "verified_relics" in mods:
                        mods["verified_relics"]["members"] += 1
                    try:
                        return [dict(win=result.win, seconds=result.time, deaths=None)
                                for result in self.advisor.run_many(lineups, stage, mods)]
                    except AD.Incomparable as exc:
                        self._pause_mzq_on_error(exc)
                        self.r.log.event("recruit_sim_error", enemy=boss_name, team=row["team"], error=str(exc))
                        return None

                pick, trial = RC.trial_recruit(
                    self.chars, owned, actual_team, list(zip(names, roles, attrs)), pick,
                    boss=guide or ({"sides": boss_sides} if boss_enemy else None), simulate_row=simulate_offer,
                    eligible=availability if independent_roster else eligible or availability, **roster_trial,
                    ability_profiles={
                        "road": {name: self._tag_profile(name, road_weights) for name in candidates},
                        "boss": {} if independent_roster else row_profiles[boss_row],
                        "boss_rows": row_profiles,
                    })
                if pick != original_pick:
                    road = trial["road"]["rows"][pick]["gain"]
                    boss_trial = trial["boss"]["rows"][pick]
                    boss = boss_trial["gain"]
                    boss_row = boss_trial.get("team") or boss_row
                    why = f"整队试排从{names[original_pick]}改选{names[pick]}（道中 +{road:g}，首领 +{boss:g}）"
                fallback = trial.get("fallback")
                if confirmation := trial.get("boss_confirmation"):
                    why += ("；道中持平，MZQ 首领比较支持改选" if confirmation["reason"] == "simulated_advantage"
                            else "；道中持平，保留标签初选")
                if fallback:
                    why += (f"；道中及当前首领无增益，按后续首领 {later_name} 试排"
                            if fallback["method"] == "later_boss"
                            else "；道中及当前首领无增益，比较实际可上阵的替换代价")
            if eligible and pick in eligible:
                why += f"；优先补{boss_name}的对策缺口"
            if any(unlisted):
                why += "；借用能力档：" + "、".join(name for name, outside in zip(names, unlisted) if outside)
            label = f"选择第 {pick + 1} 个（{show[pick]}，{why}；三个是 {'、'.join(show)}）"
            recruit_event = dict(cards=[[c.role, c.attr] for c in cards], resolved=list(zip(roles, attrs)), names=names, pick=pick, roster=dict(self.roster),
                        original_pick=original_pick, preliminary_lineup=[u.name for u in context],
                        team_trial=trial, boss_guide=boss_name, boss_team_no=boss_row, eligible=eligible,
                        later_boss_guide=later_name if "later_boss" in trial else None,
                        atks=sides, side=self.recruit_side, wants=wants)
            after = ("role", roles[pick], names[pick], attrs[pick])
        else:
            marks = CD.mark_attrs(r.book, s.img)
            if any(m is not None for m in marks):
                reward = "mark"
                options = [dict(attribute=mark) for mark in marks]
                if None in marks or len(btns) != 3:
                    self.choice_wait += 1
                    if self.choice_wait <= 4:
                        r.pause(0.5 * self.patience)
                        return
                    self.choice_wait = 0
                    r.hand_over(s, "印记的三个属性或选择按钮没有读全，请选择这次印记")
                    r.wait_leave(s.page, 15.0)
                    return
                from .. import mark_trial

                started = time.perf_counter()
                pools, offers = journey_inputs.mark_options(self, marks)
                preferred = tuple(sorted(set(self.last_team).intersection(self.run_units)))
                waiting, result = self._combined_reward("mark", marks, pools=pools, preferred=preferred) if offers else (False, None)
                if waiting:
                    return
                model_pick = result[0] if result else None
                method = "combined" if result else "journey"
                review_started = time.perf_counter()
                result = journey_inputs.resolve_route_reward(self, "mark", marks, result=result, offers=offers, pools=pools)
                if result is None:
                    method = "rules"
                if result:
                    pick, details = result
                    details = dict(details, route_review_ms=round((time.perf_counter() - review_started) * 1000, 2))
                    why = "按各属性可抽角色的平均行程收益"
                    values, self._mark_trial_status = {}, method
                    decision_source = self._say_reward_pick("mark", marks, pick, details, model_pick=model_pick)
                    r.log.event("journey_decision", decision="mark", options=marks, pick=pick, method=method,
                                decision_source=decision_source, **details)
                else:
                    values = self._mark_values(marks)
                    pick, why = mark_trial.choose(marks, values)
                label = f"选择第 {pick + 1} 个（{CD.ATTR_CN[marks[pick]]}属性的印记；三个是 {'、'.join(CD.ATTR_CN[m] for m in marks)}）"
                fallback = {
                    "unknown_account_roster": "账号名单未读，按固定属性顺序。",
                    "unknown_run_roster": "本局成员未确认，按固定属性顺序。",
                    "empty_pools": "未找到可确认的候选池，按固定属性顺序。",
                }.get(self._mark_trial_status, "")
                if result is None:
                    self._say_reward_pick("mark", marks, pick)
                r.log.say(f"      选哪个属性的印记：{why}。{fallback}")
                count = sum(len(value["candidates"]) for value in values.values())
                r.log.event("mark_pick", attrs=marks, pick=pick, values=mark_trial.log_values(values) or None,
                            tried=0 if self._mark_trial_status == "cached" else count, candidate_count=count,
                            elapsed_ms=round(1000 * (time.perf_counter() - started), 1),
                            baseline=getattr(self, "_mark_trial_status", None))
            else:
                reward = "relic"
                opts = CD.relic_options(r.book, s.img)
                if any(series is None or stars < 1 for series, stars in opts):
                    self.choice_wait += 1
                    if self.choice_wait <= 4:
                        r.pause(0.5 * self.patience)
                        return
                    self.choice_wait = 0
                    r.hand_over(s, "三个遗物的系列或星数没有读齐，请选择这次奖励")
                    r.wait_leave(s.page, 15.0)
                    return
                relic_options = [(CD.SERIES_CN[series], stars) for series, stars in opts]
                recognition = []
                ids = RL.reward_ids(s.img, relic_options, diagnostics=recognition)
                for i, read in enumerate(recognition):
                    if read.get("reason") == "corrected_stars":
                        opts[i] = (opts[i][0], read["stars"])
                        relic_options[i] = (read["series"], read["stars"])
                        r.log.event("relic_stars_corrected", area=self.area, col=self.col, card=read)
                levels = dict(self.series)
                if self.relics.book is not None:
                    book = self.relics.book
                    levels.update({code: book.points[name] for code, name in CD.SERIES_CN.items()
                                   if name in book.exact or book.points.get(name, 0) > 0})
                items = RL.catalog()["items"]
                rule_options = [(code, items.get(item, {}).get("points", read["delta"] or stars))
                                for (code, stars), item, read in zip(opts, ids, recognition, strict=True)]
                pick, _ = ST.choose_relic(rule_options, levels)
                options = self._relic_reward_options(relic_options, ids)
                waiting, result = self._combined_reward("relic", ids, fallback=pick)
                if waiting:
                    return
                model_pick = result[0] if result else None
                method = "combined" if result else "journey"
                features = [(series, stars, item) for (series, stars), item in zip(relic_options, ids, strict=True)]
                result = journey_inputs.resolve_route_reward(self, "relic", features, result=result, fallback=pick)
                if result is None:
                    method = "rules"
                details = {}
                if result:
                    pick, details = result
                if None in ids:
                    fallback = "按系列、星级与已知点数做行程估值" if result else "按系列、星级与已知点数走规则"
                    r.log.event("relic_recognition_failed", area=self.area, col=self.col, cards=recognition, fallback=fallback)
                    for read in recognition:
                        if read["id"] is None:
                            r.log.say(RL.recognition_failure(read, fallback))
                for option, read, (code, delta) in zip(options, recognition, rule_options, strict=True):
                    before, exact = RL.reward_points(self.relics.book, option["series"], read, levels.get(code, 0))
                    crossed = [step for step in journey_policy.THRESHOLDS if before < step <= before + delta]
                    option.update(points_before=before, points_after=before + delta, points_exact=exact,
                                  delta_estimated=read["id"] is None and read["delta"] is None, thresholds=crossed)
                    r.log.say(RL.reward_preview(option, read["slot"]))
                decision_source = self._say_reward_pick("relic", ids, pick, details, model_pick=model_pick)
                shadow = relic_shadow.observe(details, options, pick)
                r.log.event("relic_shadow", area=self.area, col=self.col, battle_no=self.battles,
                            method=method, **shadow)
                if result:
                    r.log.event("journey_decision", decision="relic", options=features, pick=pick, method=method,
                                decision_source=decision_source, **details)
                label = f"选择第 {pick + 1} 个（{options[pick]['series']} ★{options[pick]['stars']}，{decision_source}）"
                after = ("series", opts[pick])
        self.choice_wait = 0
        if role_reward:
            status = r.tap(s, choose_button(btns[pick][1]), label, think=True)
            if status == "changed" or not r.wait_leave(s.page, 6.0) or status != "tapped":
                return
            self._log_reward_choice("recruit", options, pick, "rules")
            self._confirm_recruit(recruit_event, *after[1:])
        else:
            status = r.tap(s, choose_button(btns[pick][1]), label, think=True)
            if status != "tapped" or not r.wait_leave(s.page, 6.0):
                return
            self._log_reward_choice(reward, options, pick, method)
            if after is not None and after[0] == "series":
                r.log.event("relic_pick", options=[[o[0], o[1]] for o in opts], pick=pick, levels=levels)
                self.relics.note("三选一", s.img, pick=pick, reward=recognition[pick])
                self._advance_reward_count("relics")
        if after is not None:
            if after[0] == "series" and after[1][0]:
                self.series[after[1][0]] = self.series.get(after[1][0], 0) + max(1, after[1][1])

    @staticmethod
    def _recruit_options(cards, names, roles=None, attrs=None):
        return [dict(name=name, role=role, attribute=attr, raw=getattr(card, "text", None))
                for card, name, role, attr in zip(cards, names, roles or [c.role for c in cards],
                                                  attrs or [c.attr for c in cards], strict=True)]

    @staticmethod
    def _relic_reward_options(options, ids):
        items = RL.catalog()["items"]
        return [dict(id=rid, name=items.get(rid, {}).get("name"), series=series,
                     stars=items.get(rid, {}).get("stars", stars))
                for (series, stars), rid in zip(options, ids, strict=True)]

    def _relic_or_mark_options(self, seen):
        marks = CD.mark_attrs(self.r.book, seen.img)
        if any(marks):
            return "mark", [dict(attribute=mark) for mark in marks]
        relics = [(CD.SERIES_CN.get(series), stars) for series, stars in CD.relic_options(self.r.book, seen.img)]
        return "relic", self._relic_reward_options(relics, RL.reward_ids(seen.img, relics))

    def _log_reward_choice(self, reward, options, pick, method):
        choices = [dict(slot=i, **option) for i, option in enumerate(options, 1)]
        self.r.log.event("reward_choice", reward=reward, area=self.area, col=self.col, battle_no=self.battles,
                         method=method, options=choices, selected_slot=pick + 1, selected=choices[pick])

    def _confirm_recruit(self, event, role, name, attr):
        self.r.log.event("recruit", **event)
        self.recruit_win = False
        if name not in self.run_units:
            self._advance_reward_count("chars")
        if role:
            self.roster[role] = self.roster.get(role, 0) + 1
            if name:
                self.run_units[name] = (attr, role)
                self.roster_heal = self.roster_heal or role == "heal" or self.chars.heal(name) >= 1

    def _mark_values(self, attrs=None, *, roles=None) -> dict[str, dict]:
        """Estimate a draw from each shown element using only known encounter context."""
        from .. import mark_trial

        cb = self.chars
        owned = cb.owned()
        self._mark_trial_status = "unknown_account_roster"
        if not owned:
            return {}
        roster = dict(self.run_units)
        self._mark_trial_status = "unknown_run_roster"
        if not roster:
            return {}
        pools = {}
        for name in sorted((owned | cb.attrs.keys()) - cb.mark_excluded - roster.keys()):
            attr = cb.attrs.get(name) or cb.roster.get(name, {}).get("attr")
            if roles is not None:
                role = AB.official_role(name)
                if role in roles:
                    pools.setdefault(role, []).append(name)
            elif attr in ST.ATTRS and (attrs is None or attr in attrs):
                pools.setdefault(attr, []).append(name)
        if not pools:
            self._mark_trial_status = "empty_pools"
            return {}

        specs = [("normal", None, 1, None, "multi", "fast", {})]
        # The map exposes an extreme tile type, not its enemy. Use an extreme only
        # when the current encounter has already supplied a trusted, unresolved name.
        if (self.battle_kind == "extreme" and self.enemy_done and self.tag_result is None
                and self._learning_enemy()):
            guide = self._tag_guide(self.tweak)
            specs.append(("extreme", self._learning_enemy(), 1, guide.get("side"),
                          self.targets or guide.get("targets") or "single", "burst", guide))
        boss_index = 0 if self.area <= 3 else 1
        scout = self.bosses[boss_index] if self.area and boss_index < len(self.bosses) else None
        boss = getattr(self, "scout_learning", {}).get(boss_index, scout) if scout else None
        if boss:
            raw_guide = self.counters.get(scout)
            guide = self._tag_guide(raw_guide)
            sides = guide.get("sides") or ()
            count = self.teams_final if boss_index else self.teams_mid
            for i in range(count):
                side = sides[i] if i < len(sides) else guide.get("side")
                specs.append(("boss", boss, i + 1, side, RC.boss_trial_targets(raw_guide),
                              "burst", guide))
        next_col = self.col + 1
        next_row = self.plan.row_for(next_col) if self.plan else None
        boss_next = bool(boss and self.area in (3, 5) and self.area_map
                         and (self.area_map.rows.get(next_col, {}).get(next_row) == "boss"
                              or self.area_map.complete and next_col > self.area_map.last))
        weighted = [(*spec, self._tag_weights(spec[0], spec[1], spec[2])) for spec in specs]
        preferred = tuple(n for n in dict.fromkeys(self.last_team) if n in roster)
        all_cards = {**roster, **{n: (cb.attrs.get(n) or cb.roster.get(n, {}).get("attr"),
                                     AB.official_role(n) or cb.roster.get(n, {}).get("role"))
                                for names in pools.values() for n in names}}
        key = (tuple(sorted(roster.items())), tuple((attr, tuple(names)) for attr, names in sorted(pools.items())),
               tuple(sorted(all_cards.items())), tuple((n, cb.owns(n)) for n in sorted(all_cards)),
               preferred, repr(weighted), boss_next, self.area, self.col, self.attempt,
               tuple(sample["id"] for sample in self.tag_attempts.values()))
        cached = getattr(self, "_mark_trial_cache", None)
        if cached and cached[0] == key:
            self._mark_trial_status = "cached"
            return cached[1]

        encounters = {}
        for kind, enemy, number, side, targets, profile, guide, weights in weighted:
            units = {n: RC.unit(cb, owned, None, n, role, attr, abilities=self._tag_profile(n, weights))
                     for n, (attr, role) in all_cards.items()}
            guide = self._with_learned_guard([units[n] for n in roster], number, guide, kind=kind, enemy=enemy)
            tweak = self._tag_tweak(guide, weights, side, targets)
            if kind == "normal":
                tweak = {**(tweak or {}), "road_opening": True}
            encounters.setdefault((kind, enemy), []).append(
                mark_trial.Row(number, side, targets, profile, tweak, units))
        scenes = [mark_trial.Encounter(kind, enemy, rows, roster, preferred if kind == "normal" else ())
                  for (kind, enemy), rows in encounters.items()]
        reference = scenes[0].rows[0].units
        values = mark_trial.evaluate({a: [reference[n] for n in names] for a, names in pools.items()},
                                     scenes, boss_next=boss_next)
        self._mark_trial_status = "partial_run_roster" if self.run_unnamed or self.unknown_joins else "known_roster"
        self._mark_trial_cache = key, values
        return values

    # ---- 商店 ----
    def _shop_note(self, sh: dict[str, Any]) -> str:
        n_relic = sum(1 for b in sh["bought"] if b[0] == "relic")
        n_char = len(sh["bought"]) - n_relic
        parts = ([f"遗物 {n_relic} 个"] if n_relic else []) + ([f"随机印记 {n_char} 个（多 {n_char} 名角色）"] if n_char else [])
        return (("买了 " + "、".join(parts)) if parts else "什么都没买") + (f"，更新 {sh['refreshes']} 次" if sh["refreshes"] else "") \
            + f"，一共花了 {sh['spent']:,} 金币" + (f"，还剩 {sh['coins']:,}" if sh["coins"] is not None else "")

    def _shop_close(self, s: Seen, why: str) -> None:
        sh = self.shop
        assert sh is not None
        if not sh["closing"]:
            sh["closing"] = True
            note = f"已核实消费 {sh['spent']:,} 金币，另有一笔购买结果未知" if sh.get("unresolved") else self._shop_note(sh)
            self.r.log.say(f"      这家商店：{note}。（{why}）")
            done = {"area": self.area, "bought": [list(b) for b in sh["bought"]], "refreshes": sh["refreshes"], "spent": sh["spent"],
                    "coins": sh["coins"], "skipped": [list(k) for k in sh["skip"]], "why": why}
            done.update(start_coins=sh.get("start_coins"), unresolved=bool(sh.get("unresolved")),
                        refresh_cost=sh.get("refresh_cost", 0),
                        purchase_points=sum(ST.SHOP_POINTS.get(item[0], 0) for item in sh["bought"]))
            self.shops.append(done)
            self.r.log.event("shop_done", **done)
        self._tap_wait(s, BOX["shop.close"], "关闭（商店逛完了）")

    @staticmethod
    def _reset_shop_scan(sh: dict[str, Any]) -> None:
        sh.update(need_top=True, top_tries=0, bottom=False, drag_from=None, said=False,
                  swipes=0, catalog=[], scanned=False, seek_down=False, hunt=0, expected_shelf=None)

    @staticmethod
    def _remaining_shelf(sh, pend):
        """核对底部两排。三排店仅在购买底部商品时保留未受重排影响的首排。"""
        catalog = sh.get("catalog")
        if (not sh.get("scanned") or not catalog or len(catalog) not in (2, 3) or pend.get("left") is None
                or any(len(row) != SH.COLS for row in catalog)):
            return None
        remaining = Counter(tuple(item[:5]) for row in catalog[-2:] for item in row if item[5] != "sold")
        bought = tuple(pend["item"][:5])
        if not remaining[bought]:
            return None
        remaining[bought] -= 1
        hidden = []
        if len(catalog) == 3:
            if any(item[5] not in ("buy", "poor") or item[4] is None or tuple(item[:5]) == bought
                   for item in catalog[0]):
                return None
            hidden = [[*item[:5], "poor" if item[4] > pend["left"] else item[5]] for item in catalog[0]]
        return pend["left"], +remaining, hidden

    @staticmethod
    def _same_full_shelf(expected, view, items):
        balance, remaining, _ = expected
        if (view.coins != balance or len(view.rows) != 2 or abs(view.rows[-1] - SH.ROW_BOTTOM) > 4
                or len(items) != 2 * SH.COLS or not any(item[5] == "sold" for item in items)):
            return False
        return Counter(tuple(item[:5]) for item in items if item[5] != "sold") == remaining

    @staticmethod
    def _merge_shop_rows(catalog: list, view: SH.ShopView, items: list, previous_rows: list[int] | None) -> None:
        rows = [[item for it, item in zip(view.items, items) if it.row == i] for i in range(len(view.rows))]
        # 一次向下扫的距离小于一排。首个价格锚点往下跳，说明上一眼最上面那排滑出了画面。
        overlap = min(len(catalog), len(rows))
        if previous_rows:
            dropped = int(view.rows[0] > previous_rows[0] + 4)
            overlap = min(overlap, len(previous_rows) - dropped)
        for old, new in zip(catalog[len(catalog) - overlap:], rows[:overlap]):
            for i, (before, after) in enumerate(zip(old, new)):
                # 重叠排的上半截可能被遮住，保留看得更全的识别结果。
                if sum(bool(x) for x in after[:5]) > sum(bool(x) for x in before[:5]):
                    old[i] = after
        catalog.extend(rows[overlap:])

    def _shop_swipe(self, s: Seen, sh: dict[str, Any], rows: list[int], why: str, *, toward_top: bool = False) -> None:
        start, end = SHOP_DRAG
        if toward_top:
            start, end = end, (start[0], start[1] + 70.0)
            sh["bottom"], sh["drag_from"] = False, None
        else:
            sh["drag_from"] = list(rows)
        sh["swipes"] += 1
        sh["said"] = False
        self.r.swipe(s, start, end, why, duration=0.5, hold_end=0.3)
        self.r.pause(self.beat + 0.3 * self.patience)

    def _shop_series(self, sh):
        """已确认账本优先，购买回执滞后时从本次进店的点数接着估。"""
        book = getattr(self.relics, "book", None)
        levels = dict(self.series)
        if book is None:
            sh.setdefault("entry_levels", levels.copy())
            sh.setdefault("entry_count", 0)
            return levels
        if "entry_levels" not in sh:
            for code, name in CD.SERIES_CN.items():
                if code and name in book.exact:
                    levels[code] = book.points[name]
                elif code and book.points.get(name, 0):
                    levels[code] = max(levels.get(code, 0), book.points[name])
            sh["entry_levels"] = levels.copy()
            sh["entry_count"] = len(book.entries)
        levels = sh["entry_levels"].copy()
        receipts = [e for e in book.entries[sh["entry_count"]:] if e["source"] == "购买"]
        bought = [item for item in sh["bought"] if item[0] == "relic"]
        for _, stars, series, _, _ in bought:
            if series:
                levels[series] = levels.get(series, 0) + stars
        if len(receipts) == len(bought):
            for code, name in CD.SERIES_CN.items():
                if code and name in book.exact:
                    levels[code] = book.points[name]
        return levels

    def _shop_role_order(self) -> list[str]:
        order = list(shopplan.SHOP_ROLE_ORDER)
        if not self.run_units:
            return order
        try:
            owned = self.chars.owned()
            if not owned:
                return order
            have = Counter(AB.official_role(name) for name in self.run_units)
            left = Counter(AB.official_role(name) for name in owned if name not in self.run_units)
        except (AttributeError, OSError, ValueError, TypeError):
            return order
        if not any(have[r] for r in order) or not any(left[r] for r in order):
            return order
        return sorted(order, key=lambda r: (not left[r], have[r]))

    def _on_shop(self, s: Seen) -> None:
        """扫全当前批次后按期望选一步，每次操作后回主循环重新看。"""
        r = self.r
        if not self.shop_buy:
            self._tap_wait(s, BOX["shop.close"], "关闭（设置里关了商店购买，不买东西）")
            return
        if self.shop is None:
            self.shop = {"refreshes": 0, "bought": [], "skip": set(), "pending": None, "refresh_wait": False, "no_refresh": False,
                         "blur": 0, "closing": False, "coins": None, "spent": 0, "misses": 0}
            self._reset_shop_scan(self.shop)
        sh = self.shop
        if sh["closing"]:
            self._tap_wait(s, BOX["shop.close"], "关闭（商店逛完了）")
            return
        view = SH.read_shop(r.book, s.img)
        pend = sh["pending"]
        if pend is not None:
            if pend.get("confirmed") and not pend.get("done"):
                before = pend.get("coins")
                if view.coins is not None and (view.coins == pend.get("left") or
                                               (before is not None and view.coins == before - pend["item"][4])):
                    pend["left"] = view.coins
                    self._record_shop_buy(sh, pend)
                    # 先扣款后回执时，保留这笔已记账的商品，等回执补识别遗物。
                    pend["awaiting_relic"] = pend["item"][0] == "relic"
                    r.log.say(f"      商店金币已扣至 {view.coins:,}，已记下这笔购买。")
                    r.pause(0.4 * self.patience)     # 等货架重排或延迟的「购买完毕」对话框
                    return
                # 确认与回执之间可能短暂出现旧货架，保留原订单，禁止再次点购买。
                if time.monotonic() < pend["receipt_deadline"]:
                    r.pause(0.25 * self.patience)
                    return
                sh["unresolved"] = True
                sh["coins"] = None
                r.log.event("shop_buy_unresolved", item=pend["item"], before=before,
                            expected=pend.get("left"), observed=view.coins)
                self._shop_close(s, "未收到购买回执，余额也未核实，停止购买以免重复扣款")
                return
            if not pend.get("done"):                 # 点了「购买」却没买成（对话框没弹出来，或者取消了）
                sh["misses"] += 1
            if not pend.get("awaiting_relic"):
                sh["pending"] = None
        sh["refresh_wait"] = False
        items = [it.as_list() for it in view.items]
        r.pause(0.25 * self.patience)                # 列表拖完会回弹、买完东西会重新排：隔一小会儿再看一眼，两眼一样才动手
        next_screen = r.look()
        if pend and pend.get("awaiting_relic") and next_screen.page == "dlg_bought":
            self._on_bought(next_screen)
            return
        again = SH.read_shop(r.book, next_screen.img)
        steady = (again.coins == view.coins and again.rows == view.rows and again.refresh == view.refresh
                  and [it.as_list() for it in again.items] == items)
        if not steady or not view.rows or any(it.state == "unknown" or (it.state != "sold" and it.price is None) for it in view.items):
            sh["blur"] += 1                          # 还在动 / 商品还没显示全 / 有东西挡着：等一下再看
            if sh["blur"] <= 6:
                r.pause(0.4 * self.patience)
                return
            r.log.shot(s.img, "shop_unreadable", png=True)
            self._shop_close(s, "商品看不清，不买了")
            return
        sh["blur"] = 0
        sh["pending"] = None
        if view.coins is not None:
            sh.setdefault("start_coins", view.coins)
            sh["coins"] = view.coins
        at_top = len(view.rows) == 1 and abs(view.rows[0] - SH.ROW_TOP) <= 4
        expected = sh.pop("expected_shelf", None)
        reused = expected is not None and self._same_full_shelf(expected, view, items)
        if reused:
            # 先从新画面重建底部两排，合并完成后再补首排，避免被当作重叠排。
            sh["need_top"] = False
            r.log.event("shop_scan_reused", area=self.area, coins=view.coins)
        if sh["need_top"]:
            if at_top:
                sh["need_top"] = False
            elif sh["top_tries"] >= 3:
                sh["need_top"] = False
                sh["catalog"] = None                 # 顶部未确认，这批只按眼前货架买
            else:
                sh["top_tries"] += 1
                self._shop_swipe(s, sh, view.rows, "把商品列表拖回最上面", toward_top=True)
                return
        previous_rows, sh["drag_from"] = sh["drag_from"], None
        if previous_rows == view.rows:
            sh["bottom"] = True                     # 往下拖后价格锚点不再移动
        at_bottom = sh["bottom"] or view.rows[-1] >= SH.ROW_BOTTOM - 14
        if not sh["said"]:
            sh["said"] = True
            r.log.say("      商店里看到：" + "、".join(it.text + ("" if it.state == "buy" else f"（{SH.STATE_CN[it.state]}）") for it in view.items)
                      + (f"；手里有 {view.coins:,} 金币" if view.coins is not None else "；金币数没读出来"))
            r.log.event("shop", area=self.area, items=items, coins=view.coins, refresh=view.refresh, rows=view.rows)
        if len(sh["bought"]) >= SHOP_MAX_BUYS or sh["misses"] >= 4:
            self._shop_close(s, "买的件数到上限了" if len(sh["bought"]) >= SHOP_MAX_BUYS else "点了几次「购买」都没买成，不买了")
            return
        catalog = sh["catalog"]
        if catalog is not None and not sh["scanned"] and items:
            self._merge_shop_rows(catalog, view, items, previous_rows)
            if reused and expected[2]:
                catalog.insert(0, expected[2])
        full_items = [item for row in catalog or [] for item in row]
        seen_f = shopplan.price_factor(full_items or items)
        factor = seen_f if seen_f != 1.0 or self.shop_factor is None else self.shop_factor
        planner = sh.get("planner")
        if catalog is not None and not sh["scanned"] and full_items:
            trap = shopplan.is_trap(full_items, factor) or (planner is not None and planner.trap)
            all_rows = (3 if trap else 2) <= len(catalog) <= 3 and all(catalog)
            sh["scanned"] = at_bottom and all_rows
            if not sh["scanned"] and not sh["bottom"] and sh["swipes"] < SHOP_MAX_SWIPES:
                if view.coins is not None:
                    self._shop_swipe(s, sh, view.rows, "把商品列表往上拖（先把这一批货看全）")
                    return
                at_bottom = False                   # 旧规则也可以继续往下看剩余的货

        # 公会价格系数一局内沿用，货架读不出系数时保留上次识别结果。
        if seen_f != 1.0 or self.shop_factor is None:
            if seen_f != 1.0 and (self.shop_factor is None or abs(seen_f - self.shop_factor) > 0.02):
                change = "打折" if seen_f < 1.0 else "涨价"
                r.log.say(f"      这家商店{change}：价是平常的 {seen_f * 100:.0f}%。")
            self.shop_factor = seen_f
        can_refresh = view.refresh and not sh["no_refresh"]
        skip = tuple(sh["skip"])
        levels = self._shop_series(sh)
        act, idx, why = None, None, ""
        if sh["scanned"] and catalog is not None and view.coins is not None:
            try:
                banned = self.reroll["no_shop_areas"] if self.tier.reroll or self.reroll["no_shop_always"] else ()
                auto_route = (self._auto_shop_route() and not self.took_over and self.tier.extreme != "avoid"
                              and self.area_map is not None and self.area_map.complete
                              and all(survey["ok"] for survey in self.surveys))
                if auto_route and self.area < 5 and not hasattr(self, "_shop_history"):
                    self._shop_history = last_shop_history(getattr(r.log, "dir", None))
                history = getattr(self, "_shop_history", ())
                forecast = shop_forecast(self.area, self.fights, self.tier.extreme == "avoid", banned,
                                         auto_route=auto_route, history=history) if auto_route or banned else None
                role_order = self._shop_role_order()
                act, slot, why, sh["planner"] = shopplan.choose_shop_plan(
                    full_items, view.coins, can_refresh, sh["refreshes"], area=self.area, skip=skip,
                    factor=self.shop_factor, refresh_max=self.shop_refresh_max, series_points=levels, planner=planner,
                    forecast=forecast, role_order=role_order)
                r.log.event("shop_plan", area=self.area, items=full_items, coins=view.coins,
                            can_refresh=can_refresh, refreshes=sh["refreshes"], refresh_max=self.shop_refresh_max,
                            factor=self.shop_factor, series=levels, skip=skip, forecast=forecast,
                            last_shop_history=history, role_order=role_order,
                            act=act, slot=slot, why=why)
                if act == "buy" and slot is not None and 0 <= slot < len(full_items):
                    target = full_items[slot]
                    idx = next((i for i, item in enumerate(items) if item == target), None)
                elif act not in ("refresh", "leave"):
                    raise ValueError(f"无效的商店决策：{act}，槽位 {slot}")
            except Exception as exc:
                r.log.event("shop_plan_fallback", area=self.area, error=str(exc))
                sh["catalog"], sh["planner"], act = None, None, None
            if act == "buy" and idx is None:
                sh["seek_down"] = sh["seek_down"] or at_top
                if sh["hunt"] < SHOP_MAX_HUNT and sh["swipes"] < SHOP_MAX_SWIPES and not (sh["seek_down"] and at_bottom):
                    sh["hunt"] += 1
                    self._shop_swipe(s, sh, view.rows, "拖动商品列表（寻找计划购买的商品）", toward_top=not sh["seek_down"])
                    return
                r.log.say("      没有重新看到计划购买的商品，按眼前货架挑选。")
                sh["catalog"], act = None, None
        if act is None:
            series = {"series_points": levels} if "series_points" in signature(ST.choose_shop).parameters else {}
            act, idx, why = ST.choose_shop(items, view.coins, can_refresh, sh["refreshes"], self.area >= 5,
                                           skip, self.shop_rate, self.shop_factor, **series)
            if act != "buy" and not at_bottom and sh["swipes"] < SHOP_MAX_SWIPES:
                self._shop_swipe(s, sh, view.rows, "把商品列表往上拖（看下面一排的价格）")
                return
        if act == "buy" and idx is not None:
            it = view.items[idx]
            sh["seek_down"], sh["hunt"] = False, 0
            sh["pending"] = {"item": it.as_list(), "text": it.text, "coins": view.coins, "tries": 0}
            if self._tap_wait(s, it.box, f"购买（{it.text} 金币，{why}）") == "changed":
                sh["pending"] = None
        elif act == "refresh":
            sh["refresh_wait"] = True
            sh["refresh_items"] = full_items if sh["scanned"] and sh.get("planner") else None
            self._tap_wait(s, BOX["shop.refresh"], f"更新商品（{why}）")
        else:
            self._shop_close(s, why)

    def _on_buy(self, s: Seen) -> None:
        """购买确认：先核对——花的是阿尔法金币、持有数和买完剩的数读得出来、差额正好是商品上的价格——才点「确认」；对不上就「取消」。"""
        r = self.r
        sh = self.shop
        pend = sh["pending"] if sh else None
        if sh is None or pend is None or pend.get("done"):
            r.log.shot(s.img, "buy_unexpected", png=True)
            self._tap_wait(s, BOX["buy.cancel"], "取消（这个「购买确认」不是我点出来的）")
            return
        price = pend["item"][4]
        have, left = SH.read_buy(r.book, s.img)
        ok = (r.book.has_mark(s.img, "buy_alpha") and have is not None and left is not None and have - left == price
              and (pend["coins"] is None or pend["coins"] == have))
        if ok:
            what = pend["text"].rsplit(" ", 1)[0]
            if r.tap(s, BOX["buy.ok"], f"确认（花 {price:,} 阿尔法金币买 {what}，买完剩 {left:,}）") != "changed":
                pend["confirmed"], pend["left"] = True, left
                pend["receipt_deadline"] = time.monotonic() + 8.0
                r.wait_leave(s.page)
            return
        pend["tries"] += 1
        if pend["tries"] <= 4:                       # 数字上可能正盖着点击的光效：等一下再读
            r.pause(0.4 * self.patience)
            return
        r.log.shot(s.img, "buy_mismatch", png=True)
        r.log.say(f"      「购买确认」上的数对不上（商品上的价格 {price}，这里读到 持有 {have} → 剩 {left}），这件不买。")
        r.log.event("shop_buy_cancel", item=pend["item"], have=have, left=left, coins=pend["coins"])
        sh["skip"].add(tuple(pend["item"][:5]))
        pend["done"] = True                          # 这一件到此为止（不算“没买成”）
        self._tap_wait(s, BOX["buy.cancel"], "取消（金额对不上）")

    def _record_shop_buy(self, sh: dict[str, Any], pend: dict[str, Any], receipt_img: np.ndarray | None = None) -> None:
        pend["done"] = True
        sh["misses"] = 0
        kind, stars, series, role, price, _ = pend["item"]
        sh["bought"].append(pend["item"][:5])
        sh["spent"] += price
        sh["coins"] = pend.get("left", sh["coins"])
        if kind == "relic" and receipt_img is not None:
            self.relics.note("购买", receipt_img, series=CD.SERIES_CN.get(series))
        if kind == "relic" and series:
            self.series[series] = self.series.get(series, 0) + max(1, stars)
        elif kind == "random" and role:
            self.roster[role] = self.roster.get(role, 0) + 1
        self.r.log.event("shop_buy", item=pend["item"][:5], left=pend.get("left"), n=len(sh["bought"]))
        expected = self._remaining_shelf(sh, pend)
        self._reset_shop_scan(sh)
        sh["expected_shelf"] = expected

    def _on_bought(self, s: Seen) -> None:
        sh = self.shop
        pend = sh["pending"] if sh else None
        if sh is not None and pend is not None and pend.get("confirmed") and not pend.get("done"):
            self._record_shop_buy(sh, pend, s.img)
        elif pend and pend.pop("awaiting_relic", False):
            self.relics.note("购买", s.img, series=CD.SERIES_CN.get(pend["item"][2]))
        self._tap_wait(s, BOX["bought.ok"], "确认（购买完毕）")

    def _on_refresh(self, s: Seen) -> None:
        """更新确认：核对花的是阿尔法金币、要花多少读得出来而且不超过上限，才点「确认」。"""
        r = self.r
        sh = self.shop
        if sh is None or not sh["refresh_wait"]:
            r.log.shot(s.img, "refresh_unexpected", png=True)
            self._tap_wait(s, BOX["refresh.cancel"], "取消（这个「更新确认」不是我点出来的）")
            return
        cost, have = SH.read_refresh(r.book, s.img)
        ok = (r.book.has_mark(s.img, "refresh_alpha") and cost is not None and have is not None
              and 0 < cost <= self.shop_refresh_max and have >= cost
              and sh["refreshes"] < len(ST.SHOP_REFRESH_COSTS))
        if ok and sh.get("refresh_items"):
            planner = sh["planner"]
            expected = ST.SHOP_REFRESH_COSTS[sh["refreshes"]]
            if cost != expected or have != sh["coins"]:
                act = "leave"
                if 0 <= have <= planner.coins and have == sh["coins"]:
                    act = planner.decide(shopplan.goods_of(sh["refresh_items"], sh["skip"]), have,
                                         sh["refreshes"], True, cost, self.shop_refresh_max).act
                if act != "refresh":
                    sh.update(no_refresh=True, refresh_wait=False)
                    r.log.event("shop_refresh_replan", cost=cost, have=have, expected=expected, act=act)
                    self._tap_wait(s, BOX["refresh.cancel"], "取消（实际刷新费用或余额改变，重新规划购买）")
                    return
        if ok:
            if r.tap(s, BOX["refresh.ok"], f"确认（花 {cost} 阿尔法金币更新商品，手里有 {have:,}）") != "changed":
                sh["refreshes"] += 1
                sh["spent"] += cost
                sh["refresh_cost"] = sh.get("refresh_cost", 0) + cost
                sh["coins"] = have - cost
                sh["refresh_wait"] = False
                self._reset_shop_scan(sh)
                r.log.event("shop_refresh", cost=cost, have=have, n=sh["refreshes"])
                r.wait_leave(s.page)
            return
        sh["blur"] += 1
        if sh["blur"] <= 4:
            r.pause(0.4 * self.patience)
            return
        sh["blur"] = 0
        sh["no_refresh"], sh["refresh_wait"] = True, False
        r.log.shot(s.img, "refresh_mismatch", png=True)
        r.log.say(f"      「更新确认」上读到要花 {cost}、手里有 {have}：读不出来或者超过上限（{self.shop_refresh_max}），这家商店不更新了。")
        r.log.event("shop_refresh_cancel", cost=cost, have=have)
        self._tap_wait(s, BOX["refresh.cancel"], "取消（不更新）")

    def _unsure_event(self, s: Seen, btns: list, what: str) -> None:
        """未知事件截图留底，按设置选第一项或交给用户。"""
        r = self.r
        r.log.shot(s.img, "event_unsure", png=True)
        if self.unknown_event == "first" and btns:
            r.log.say(f"      {what}。按未知事件设置先选第 1 项，已保存截图。")
            self._tap_wait(s, choose_button(btns[0][1]), f"选择（{what}，先选第 1 项）", think=True)
            return
        r.hand_over(s, f"{what}，这一步请你来选")
        r.wait_leave(s.page, 15.0)

    def _role_pick(self, s: Seen, btns: list) -> tuple[int, str] | None:
        """公会管理协会：认出左右两边各是什么职能，按规则选一边。返回（第几项, 说明）；认不全返回 None。"""
        # “想要坦克型”和“想要治疗型”五个字里有三个一样，所以每一边都把认得的职能各比一遍，取最像的，而且要明显领先
        gray = cv2.cvtColor(to_norm(s.img), cv2.COLOR_BGR2GRAY)
        sides: dict[int, str] = {}
        for side, x0 in ((0, 380), (1, 750)):
            roi = gray[190:250, x0:x0 + 180]
            scores = sorted(((float(cv2.matchTemplate(roi, self.r.book.tmpl[key], cv2.TM_CCOEFF_NORMED).max()), role)
                             for role, key in ROLE_KEYS.items()), reverse=True)
            if scores[0][0] >= 0.9 and (len(scores) < 2 or scores[0][0] - scores[1][0] >= 0.08):
                sides[side] = scores[0][1]
        if len(sides) != 2:
            return None
        roles = (sides[0], sides[1])
        pair = set(roles)
        fallback = next((want for known_pair, want in ROLE_RULE if known_pair == pair), None)
        fallback_index = roles.index(fallback) if fallback is not None else None
        pools, offers = journey_inputs.mark_options(self, roles, by_role=True)
        if all(pools.get(role) for role in roles):
            waiting, proposal = self._combined_reward("role_mark", roles, pools=pools, fallback=fallback_index)
            if waiting:
                self._waiting_combined_reward = True
                return None
            review_started = time.perf_counter()
            result = journey_inputs.resolve_route_reward(self, "role_mark", roles, result=proposal, offers=offers, pools=pools,
                                                         fallback=fallback_index)
            if result is not None:
                pick, details = result
                details = dict(details, route_review_ms=round((time.perf_counter() - review_started) * 1000, 2))
                source = self._say_reward_pick("role_mark", roles, pick, details, model_pick=proposal[0] if proposal else None)
                self.r.log.event("journey_decision", decision="role_mark", options=roles, pick=pick,
                                 method="combined" if proposal else "journey", decision_source=source, **details)
                return pick + 1, f"按后续战斗估值选择{ROLE_NAMES[roles[pick]]}"
        values = self._mark_values(roles=pair)
        if set(values) == pair:
            def rank(role):
                v = values[role]
                return (v["gap_probability"], round(v["value"], 3), -v["neutral_probability"], v["value"], role == fallback)

            winner = max(roles, key=rank)
            why = "；".join(f"{ROLE_NAMES[k]}：{len(values[k]['candidates'])} 人，平均提升 {values[k]['value']:.1%}，补缺 {values[k]['gap_probability']:.1%}" for k in roles)
            idx = roles.index(winner)
            self._say_reward_pick("role_mark", roles, idx)
            return idx + 1, why
        if fallback_index is not None:
            self._say_reward_pick("role_mark", roles, fallback_index)
            return fallback_index + 1, f"职能池资料不足，按原规则选{ROLE_NAMES[fallback]}"
        return None

    def _slot_pick(self, s: Seen) -> tuple[int, str]:
        """「再较量一次！」选哪边。默认选左边“挑战结束”，不押——用户 2026-11-26 21:30 定的（“第二次不押”）：
        第一步赢的 2000 是当场进口袋的，押的 2000 要从口袋里掏，输了就把刚赢的赔回去。
        设置里 walk.slot_bet = true 才押（19:28 做的那套留着）：只押“消耗 2000 赌 4000”这一步、一个事件格里只押一次，而且手里的金币够；
        别的情况（已经押过、按钮上不是 2000、金币不够或者没读出来）都选左边。"""
        if not self.slot_bet:
            return 1, "到这里收手，不押金币"
        ok, whole, digit = slot_cost_is_2000(self.r.book, s.img)
        coins = self.hud.get("coins")
        if self.slot_bets >= 1:
            return 1, "这个事件里已经押过一次了，到这里收手"
        if not ok:
            return 1, f"右边按钮上不是“消耗 {SLOT_BET_COST}”（整块 {whole:.2f}、首位 {digit:.2f}）——只押 {SLOT_BET_COST} 这一步，收手"
        if coins is None or coins < SLOT_BET_COST:
            return 1, ("金币没读出来" if coins is None else f"金币只有 {coins:,}") + f"，不够押 {SLOT_BET_COST}，收手"
        return 2, f"押 {SLOT_BET_COST} 金币赌 4000（手里有 {coins:,}；只押这一次）"

    def _observed_stage(self):
        # 斗技场可能借用其他区域的敌阵。只放宽任务检索，地图进度保持原样。
        area = self.area or None
        if self._needs_cross_area_level():
            return None
        if (getattr(self, "arena_event", False) and self.battle_kind == "extreme"
                and len(self.enemy_levels) == 1 and self.enemy_max_hp):
            area = None
        return self.advisor.stage(self.learning_enemy, area, levels=self.enemy_levels,
                                  maximum_hp=self.enemy_max_hp)

    def _on_event(self, s: Seen) -> None:
        r = self.r
        key, score, _ = r.book.classify(s.img, EVENT_KEYS)
        btns = r.book.find_all(s.img, "btn_choose")
        if key is None and self.slot_bets >= 1 and len(btns) >= 2:
            # 押完金币以后接着出来的事件，标题没见过：有不花金币的选项（按钮上没有“消耗 N”那一行）就选它——到这里收手，不再押。
            # 截图留底，以后照着它补上正式的认法
            free = [i for i, (_sc, b) in enumerate(btns) if b[1] >= PAID_LABEL_Y]
            if free and len(free) < len(btns):
                pick = free[0] + 1
                r.log.shot(s.img, "event_unsure_after_bet", png=True)
                r.log.event("event", id="after_bet", options=len(btns), pick=pick, score=round(score, 3), free=[i + 1 for i in free])
                r.log.say(f"      押完以后接着出来的事件标题我还没见过：第 {pick} 项不花金币，选它收手（不再押）；截图已经留下。")
                self._tap_wait(s, choose_button(btns[pick - 1][1]), f"选择（押完以后的事件，选不花金币的第 {pick} 项）", think=True)
                return
        if key is None:
            r.log.event("event_unknown", score=round(score, 3), options=len(btns))
            self._unsure_event(s, btns, "这个事件我还没见过")
            return
        ev = key[3:]
        if len(btns) != EVENT_OPTIONS[ev]:
            r.log.event("event", id=ev, options=len(btns), pick=None)
            r.hand_over(s, f"事件「{EVENT_NAMES[ev]}」应该有 {EVENT_OPTIONS[ev]} 个选项，画面上找到 {len(btns)} 个，这一步请你来选")
            r.wait_leave(s.page, 15.0)
            return
        if ev == "guild_office":
            self._waiting_combined_reward = False
            got = self._role_pick(s, btns)
            if self._waiting_combined_reward:
                return
            r.log.event("event", id=ev, options=len(btns), pick=got[0] if got else None, why=got[1] if got else None)
            if got is None:
                self._unsure_event(s, btns, "事件「公会管理协会」这一组职能我还没见过")
                return
            self._tap_wait(s, choose_button(btns[got[0] - 1][1]), f"事件「公会管理协会」：{got[1]}（第 {got[0]} 项）", think=True)
            return
        if ev == "slot2":
            pick, why = self._slot_pick(s)
            r.log.event("event", id=ev, options=len(btns), pick=pick, why=why, coins=self.hud.get("coins"), bets=self.slot_bets)
            if pick == 2:
                r.log.shot(s.img, "event_bet", png=True)
            if self._tap_wait(s, choose_button(btns[pick - 1][1]), f"事件「再较量一次」：{why}（第 {pick} 项）", think=True) != "changed" and pick == 2:
                self.slot_bets += 1
                self.bet_watch = 8
            return
        pick = self.event_defaults.get(ev, 1)
        r.log.event("event", id=ev, options=len(btns), pick=pick)
        if not 1 <= pick <= len(btns):
            r.hand_over(s, f"事件「{EVENT_NAMES[ev]}」的默认选法是第 {pick} 项，但画面上只有 {len(btns)} 个选项，这一步请你来选")
            r.wait_leave(s.page, 15.0)
            return
        self.arena_event = ev == "arena"
        self._tap_wait(s, choose_button(btns[pick - 1][1]), f"事件「{EVENT_NAMES[ev]}」：选第 {pick} 项", think=True)

    # ---- 主循环 ----
    def run(self) -> dict[str, Any]:
        if self.combined_rewards_required and (self.combined_policy is None or self.advisor is None):
            raise Halt("L1/L2 或账号输入未加载，无法编队。请检查模型和数据文件。")
        t_start = time.time()
        if self.advisor is not None and self.estimate:
            started = None
            if not (AD.mzq_service.verified_rf() and AD.mzq_service.verified_relay_rf()):
                self.r.log.say("      正在连接客户端 MZQ，等待后台自检…" if AD.mzq_service.session_active()
                               else "      正在启动并自检 MZQ…")
                started = time.perf_counter()
            try:
                AD.mzq_service.wait_for_session(self.r.check)
                AD.mzq_service.ensure_ready()
            except (AD.mzq_service.MzqError, OSError) as exc:
                raise Halt(f"MZQ 启动失败，已停止（未开新局）：{exc}") from exc
            if AD.mzq_service.session_reused() and not getattr(self.advisor, "_mzq_reuse_logged", False):
                self.r.log.say("      已复用客户端自检通过的 MZQ。")
                self.advisor._mzq_reuse_logged = True
            elif started is not None:
                elapsed = time.perf_counter() - started
                self.r.log.say(f"      MZQ 自检通过（{elapsed:.1f} 秒）。")
            relay_info = AD.mzq_service.relay_status()
            self.r.log.event("mzq_relay_source", **relay_info)
            if relay_info["readings"] is False:
                self.r.log.say("      MZQ 自检未返回接力分槽，请检查是否安装了接力版。")
        try:
            return self._loop(t_start)
        except Hold as e:                            # 分数够了、等用户自己打最终首领：这一趟到此为止，游戏停在地图上
            r = self.r
            self.result = {"ok": True, "cleared": False, "at_final": True, "hold": True, "pass_diff": 0.0, "taps": r.taps,
                           "moves": list(self.moves), "battles": self.battles, "why": str(e), "restart": False,
                           "surveys": self.surveys, "seconds": round(time.time() - t_start, 1),
                           "hud": dict(self.hud), "score_if_cleared": self.final_score, "losses": self.losses, "fights": list(self.fights),
                           "shops": list(self.shops), "settled": self.settled, "took_over": self.took_over}
            for line in self.damage_lines():
                r.log.say(line)
            r.log.event("done", **self.result)
            return self.result

    def _stall_position(self):
        return self.area, len(self.moves), self.battles, self.attempt, self.hands_seen

    def _recover_stall(self, s: Seen, reason: str, *, repeated_page=False) -> None:
        """先局部刷新；同一进度连续失败时，经迷宫首页续打一次。"""
        r = self.r
        if (not self.seen_confirm or not self.seen_pick3 or self.opening_map or self.ended
                or self.cleared or self.fighting or self.rejoin or self.want_retreat
                or s.page not in ("map", "dlg_move", "dlg_team", "battle_ready")):
            raise Halt(f"{reason}，当前状态不适合自动恢复，保留本局")
        position = self._stall_position()
        r.pause(1.2)
        fresh = r.look()
        if fresh.page != s.page or fresh.res.busy:
            return
        self._sync_hands(fresh.page)
        if position != self._stall_position():
            return
        if fresh.page == "map" and not {"map_retreat", "map_return"} <= fresh.res.hits.keys():
            raise Halt(f"{reason}，地图按钮未确认，保留本局")
        key = position, fresh.page
        self._stall_counts[key] += 1
        count = self._stall_counts[key]
        r.log.event("page_stall", page=fresh.page, reason=reason, count=count, area=self.area,
                    moves=len(self.moves), attempt=self.attempt)
        if count >= 3:
            if self.batch_restart and fresh.page in ("dlg_team", "battle_ready"):
                self._restart_blocked_lineup(fresh.page, reason)
                return
            if self.at_final or self.settled or self.area not in range(1, 6):
                raise Halt(f"{reason}，处于终局或区域未确认，保留本局")
            if self._stall_resume and self._stall_resume[0] == position and (
                    repeated_page or fresh.page != self._stall_home_page):
                raise Halt("续进后没有确认同一故障持续发生，保留本局")
            self._recover_via_home(fresh, position, reason)
            return
        r.log.say(f"      {reason}。重新进入页面（{count}/2），保留本局进度。")
        self.tb = self.road_preview = self.boss_preview = None
        self.map_idle = self.arrive_wait = 0
        if fresh.page in ("map", "dlg_move"):
            self.pending = None
            self.area_map = self.plan = None
            self.visible_route_area = self.area
            if fresh.page == "dlg_move":
                if self._tap_wait(fresh, BOX["move.cancel"], "取消移动，回地图重新识别") == "tapped":
                    self._moving = None
            else:
                self._stall_panel = self._tap_wait(
                    fresh, BOX["map.characters"], "打开角色面板后重新进入地图") == "tapped"
        elif fresh.page == "dlg_team":
            self._model_scans = 0
            self.team_expect, self.team_retry, self.team_empty = None, 0, 0
            if self.battle_kind == "boss":
                self._prepare_boss_teams()
            self._tap_wait(fresh, BOX["team.cancel"], "取消编队，回准备页重读名单")
        else:
            # 准备页本身没有待取消的弹窗。让主循环重读敌阵，不重复记录移动。
            self.enemy_done, self.enemy_tries = False, 0
            r.pause(1.0)

    @staticmethod
    def _map_back_visible(img):
        # 1280×720 归一化坐标，要求白底和蓝箭头同时出现。
        b, g, red = cv2.split(to_norm(img)[12:71, 5:76].astype(np.int16))
        blue = (b > 180) & (b - red > 70) & (g - red > 30)
        white = (b > 205) & (g > 205) & (red > 205)
        return blue.mean() > 0.08 and white.mean() > 0.24

    def _check_lineup_restart(self, position):
        if (not self.batch_restart or not self._can_restart or not self._can_restart()
                or not self.departed or not self.seen_confirm or not self.seen_pick3
                or self.area not in range(1, 6) or self.took_over or self.pass_unsure or self.pass_before is None
                or self.opening_map or self.hands_seen or position != self._stall_position()
                or self.pending is not None or self._moving or self.fighting or self.rejoin
                or self.cleared or self.ended or self.settled not in ("", "fight")
                or (self.afk is not None and self.afk.recovering)):
            raise Halt("编队恢复失败，无法确认原局、退票核对条件或重开额度，保留本局")

    def _restart_blocked_lineup(self, page, reason):
        """仅处理明确的编队故障。逐页确认，不能把未知页面或人工接管当作重开指令。"""
        if page not in ("dlg_team", "battle_ready"):
            raise Halt("未确认编队或战斗准备页，保留本局")
        position = self._stall_position()
        self._check_lineup_restart(position)
        s = self.r.observe()
        for source, box, label in (("dlg_team", "team.cancel", "取消编队"),
                                   ("battle_ready", "ready.map", "查看地图")):
            if source == "dlg_team" and page == "battle_ready":
                continue
            self._check_recovery(s, position, source, lineup=True)
            self._check_lineup_restart(position)
            if self._tap_wait(s, BOX[box], label) != "tapped":
                raise Halt("编队恢复期间画面变化，保留本局")
            s = self.r.observe()
        self._check_recovery(s, position, "map", lineup=True)
        self._check_lineup_restart(position)
        self._lineup_retreat = position
        self.want_retreat = self.restart = True
        self.why_retreat = f"区域 {self.area} 编队恢复失败，退票补打。{reason}"
        self.r.log.say(f"      {self.why_retreat}。本次不计入完成局数。")
        self.r.log.event("lineup_restart", area=self.area, reason=reason, battle=self.battle_kind)
        self._request_retreat(s, BOX["map.retreat"], "编队恢复失败，申请无报酬撤退")
        if not self._matching_retreat():
            raise Halt("未确认撤退请求，停止补打")

    def _check_recovery(self, s, position, expected, *, lineup=False):
        self._sync_hands(s.page)
        if (position != self._stall_position() or self.rejoin or self.fighting or self.ended
                or (self.afk is not None and self.afk.recovering) or self.cleared
                or self.want_retreat or (not lineup and (self.settled or self.at_final)) or self._moving):
            raise Halt("恢复期间行程已变化，保留本局")
        if s.page != expected or s.res.busy:
            raise Halt(f"恢复时出现「{s.res.name}」，未继续操作，保留本局")
        if expected == "map" and (not {"map_retreat", "map_return"} <= s.res.hits.keys()
                                  or TL.area_number(self.r.book, s.img) != self.area):
            raise Halt("恢复时地图区域或按钮未确认，保留本局")

    def _recover_via_home(self, s, position, reason):
        """严格单向跳转，各按钮只点一次。没有确认原局时不选公会、不确认出发。"""
        r = self.r
        origin = s.page
        resumed = self._stall_resume is not None and self._stall_resume[0] == position
        if resumed:
            self._check_stall_restart(position)
        else:
            r.log.say(f"      {reason}。尝试从黎明界主页重新进入本局。")

        def advance(screen, box, label, expected):
            if self._tap_wait(screen, box, label) != "tapped":
                raise Halt("恢复期间画面或操作已变化，保留本局")
            if screen.page == "dlg_move":
                self._moving = None
            after = r.observe()
            if after.page == screen.page:
                r.wait_leave(after.page, 5.0)
                after = r.observe()
            self._check_recovery(after, position, expected)
            return after

        battle = s.page in ("dlg_team", "battle_ready")
        if s.page == "dlg_team":
            s = advance(s, BOX["team.cancel"], "取消编队，返回战斗准备", "battle_ready")
        if s.page == "battle_ready":
            s = advance(s, BOX["ready.map"], "查看地图，保留当前战斗", "map")
        elif s.page == "dlg_move":
            s = advance(s, BOX["move.cancel"], "取消移动，返回地图", "map")
        self._check_recovery(s, position, "map")
        if resumed:
            self._early_stall_restart(s, position, reason, origin)
            return
        if not self._map_back_visible(s.img):
            raise Halt("地图左上角返回箭头未确认，保留本局")
        home = advance(s, BOX["map.back"], "左上角返回黎明界主页，保留本局", "lab_home")
        if not {"lab_go", "lab_alpha"} <= home.res.hits.keys():
            raise Halt("未确认黎明界主页的出发入口，保留本局")
        advance(home, BOX["lab_home.go"], "出发，续打原局", "map")
        self._stall_resume = position, time.monotonic()
        self._stall_home_page = origin
        self._stall_counts.clear()
        self._resume_battle = battle
        self.pending = self.tb = self.road_preview = self.boss_preview = None
        self.map_idle = self.arrive_wait = self._model_scans = 0
        self.arriving = self.enemy_done = False
        if battle and self.battle_kind == "boss":
            self._prepare_boss_teams()
        r.log.event("stall_resumed", area=self.area, moves=len(self.moves), battle=battle)
        r.log.say(f"      已回到区域 {self.area}，继续原局。")

    def _check_stall_restart(self, position):
        # 恢复只允许放弃尚在前两区的低分开局。续打、掉线后及手动接管过的局无法可靠估分。
        if (self.area not in (1, 2) or len(self.moves) >= 11 or self.took_over or self.pass_unsure
                or self.hands_seen or self.final_score is not None or self.at_final or self.settled
                or not self._can_restart or not self._can_restart() or not self._stall_resume
                or self._stall_resume[0] != position or position != self._stall_position()
                or time.monotonic() - self._stall_resume[1] < 60):
            raise Halt("回到原局后仍然卡顿，未满足早期重开条件，保留本局")

    def _early_stall_restart(self, s, position, reason, origin):
        previous = None
        for delay in (0, 1.5):
            if delay:
                self.r.pause(delay)
                s = self.r.look()
            self._check_recovery(s, position, "map")
            if origin in ("map", "dlg_move") and TL.reachable(TL.find_tiles(self.r.book, s.img)):
                raise Halt("地图已出现可走亮格，取消卡顿撤退，保留本局")
            self._read_hud(s.img)
            counts = self._map_counts.get("chars"), self._map_counts.get("relics")
            if (None in counts or counts[0] <= 0 or (previous and counts != previous)):
                raise Halt("地图人数或遗物数量未稳定，保留本局")
            previous = counts
        score = score_if_cleared(*counts, self.moves.count("normal"), self.moves.count("extreme"))
        if score >= min(TARGET, self.settle_score or TARGET):
            raise Halt(f"当前资源折算分数已达 {score:,}，取消卡顿撤退，保留本局")
        self._check_stall_restart(position)
        self._stall_retreat = position
        self.want_retreat = self.restart = True
        self.why_retreat = f"区域 {self.area} 回到原局后仍卡顿，{reason}"
        self._request_retreat(s, BOX["map.retreat"], "早期卡顿重开，等待核实退票弹窗")
        if not self._retreat_request:
            raise Halt("未确认撤退请求已发出，保留本局")

    def _loop(self, t_start: float) -> dict[str, Any]:
        r = self.r
        last, same = "", 0
        route_position, route_page, switches = None, "", 0
        last_bet_page = ""
        while True:
            self._sync_goal(last)
            s: Seen = r.observe()
            self._poll_combined_review()
            page = s.page
            self._sync_hands(page)
            if page == "dlg_daychange":
                self._on_daychange(s)
                last, same = "", 0
                continue
            if self.afk is not None and self.afk.recovering and not self.rejoin:
                self._begin_rejoin()
            if self.rejoin and page not in OUTSIDE:
                self._rejoined(s)
            if page == "unknown" and self._matching_retreat() and getattr(s.res, "bar_y", None) is not None:
                self._confirm_retreat(s)
                continue
            if self._refund_pending and page != "dlg_end":
                raise Halt("选择无报酬撤退后未见退票确认，不重复点击")
            if self._stall_retreat is not None and not self.ended and page != "dlg_end":
                raise Halt("卡顿撤退后未见匹配的退票弹窗，不重复点击，保留本局")
            if self._lineup_retreat is not None and not self.ended and page != "dlg_end":
                raise Halt("编队撤退后未见退票弹窗，停止补打")
            if self._moving and page != "dlg_move":
                kind, hands = self._moving
                self._moving = None
                if (hands == self.hands_seen and page not in OUTSIDE and not self.rejoin
                        and not (self.afk is not None and self.afk.recovering)):
                    self._enter_tile(kind)
                    self.arriving, self.arrive_wait = True, 0
            # 页面交替会绕开同页次数上限。只统计未发生移动、战斗或重试进度的连续跳转。
            if page in ("map", "dlg_move", "battle_ready", "dlg_team", "dlg_status"):
                position = self._stall_position()
                if position != route_position:
                    route_position, switches = position, 0
                elif page != route_page:
                    switches += 1
                    if switches > 12:
                        raise Halt("地图和编队页面反复切换但没有进展，停止点击，保留本局")
                route_page = page
            else:
                route_position = None
            if page not in ("dlg_end", "map", "defeat", "loading", "unknown"):
                self._retreat_request = None
            self.relics.page(page)
            waiting = getattr(self, "_waiting_combined_review", False) or getattr(self, "_waiting_combined_reward", False)
            if page == "dlg_shop" and self.shop:
                order = self.shop.get("pending") or {}
                waiting = waiting or (order.get("confirmed") and not order.get("done")
                                      and time.monotonic() < order["receipt_deadline"])
            same = same + 1 if page == last and not waiting else 1
            self._waiting_combined_review = False
            self._waiting_combined_reward = False
            last = page
            limit = SAME_LIMIT.get(page, SAME_DEFAULT)
            if same > limit:
                # 最后一次点击可能仍在排队。仅多等一轮，不重复点击，也不抹掉累计次数。
                if same == limit + 1 and r.wait_leave(page, 3.0):
                    continue
                r.log.shot(s.img, f"stuck_{page}", png=True)
                self._recover_stall(s, f"连续 {same - 1} 次观察仍停在「{s.res.name}」", repeated_page=True)
                last, same = "", 0
                continue
            if self._stall_panel:
                if page == "dlg_status":
                    self._tap_wait(s, RL.STATUS_CLOSE, "关闭角色面板，重新进入地图")
                    continue
                self._stall_panel = False
            if page == "dlg_move" and self._moving:
                r.wait_leave(page, 3.0)
                continue
            if self.bet_watch > 0:                   # 刚押过金币：后面出什么画面还没见过，各存一张原图（回到地图为止）
                if page == "map":
                    self.bet_watch = 0
                elif page != last_bet_page:
                    self.bet_watch -= 1
                    last_bet_page = page
                    r.log.shot(s.img, f"unsure_after_bet_{page}", png=True)
            else:
                last_bet_page = ""
            if page != "win":
                self.win_wait = 0
            if page != "map":
                self.map_idle = 0
            if page != "dlg_join":
                self.join_seen, self.join_tries, self.join_scrolls = None, 0, 0
            self._after_defeat_next(s)
            if page in ("battle_ready", "relic_pick", "recruit_pick", "event", "scene", "dlg_shop", "dlg_items", "dlg_join"):
                self.arriving = False
            if page in ("win", "win_next") and self.fighting:
                self.fighting = False
                self.battles += 1
                if not self.battle_logged:
                    r.log.event("battle_end", n=self.battles, seconds=None, result="win", battle=self.battle_kind, attempt=self.attempt,
                                team=[] if self._multi_boss() else list(self.last_team), enemy=self.enemy, est=self.last_est)
                    self.last_secs = self.last_game = None
                    self._remember(True)
                self.battle_logged = False
            if self.tag_result == "win" and page in ("map", "recruit_pick", "relic_pick", "result", "dlg_chest_result"):
                self._settle_tag_attempts()

            if page == "lab_home":
                resume = self.rejoin and self.departed and self.seen_confirm and not self.ended
                if self.afk is not None and self.afk.recovering and not resume:
                    self.afk.done(s.res.name)        # 原来那一局还要接着打的，等回到一局里面再算“走回来了”（路上万一弹“要不要继续”还归它管）
                if resume:
                    # 换日 / 掉线以后走回来的，原来那一局还没打完：有进行中的一局时，点「出发」直接回到地图
                    self.rejoin_taps += 1
                    if self.rejoin_taps > 3:
                        raise Halt("回到迷宫首页以后点了 3 次「出发」都没回到原来那一局，停下")
                    if r.tap(s, BOX["lab_home.go"], "出发（接着打刚才那一局）") != "changed":
                        r.wait_leave(page)
                    last, same = "", 0
                    continue
                if self.departed and self.seen_confirm:
                    r.log.shot(s.img, "lab_home_after", png=True)
                    # 撤退回来：通行证应该不比出发前少。打通结算回来：这一局用掉了 1 张（多出来的是游戏按时间发的，不算错）
                    ok, diff, pass_note, pass_after = self._pass_check(s.img)
                    if pass_note:
                        r.log.say(f"      通行证：{pass_note}。")
                    self.result = {"ok": ok, "cleared": self.cleared, "at_final": self.at_final, "pass_diff": round(diff, 2), "taps": r.taps,
                                   "pass_note": pass_note, "pass_before": self.passes, "pass_after": pass_after,
                                   "retreat_confirmed": self.ended and not self.cleared,
                                   "lineup_restart": self._lineup_retreat is not None,
                                   "moves": list(self.moves), "battles": self.battles,
                                   "why": "打完最终首领，已结算" if self.cleared else self.why_retreat, "restart": self.restart,
                                   "surveys": self.surveys, "seconds": round(time.time() - t_start, 1),
                                   "hud": dict(self.hud), "score_if_cleared": self.final_score, "result_score": self.result_score, "losses": self.losses, "fights": list(self.fights),
                                   "shops": list(self.shops), "settled": self.settled, "took_over": self.took_over}
                    for line in self.damage_lines():
                        r.log.say(line)
                    r.log.event("done", **self.result)
                    return self.result
                self.pass_before = r.book.crop(s.img, "pass_count")
                r.log.shot(s.img, "lab_home_before", png=True)
                self.passes = self._read_passes(s.img)
                if self.passes is not None:
                    r.log.say(f"      通行证：{self.passes} 张。")
                    r.log.event("passes", n=self.passes, keep=self.keep_passes, spending=self.boss == "all")
                    block = None
                    if self.passes <= 0:
                        block = "通行证是 0 张，出发不了，停下"
                    elif self.boss == "all" and self.passes <= self.keep_passes:
                        block = f"通行证只剩 {self.passes} 张，设置里说要留 {self.keep_passes} 张（farm.keep_passes），这一局会用掉 1 张，所以不出发，停下"
                    if block and not self.resume:
                        raise Halt(block)
                    if block:                        # 勾了「接着打进行中的一局」：那一局的通行证早就扣过了，这里的数字不作数。先点「出发」看是不是直接回到那一局
                        self.pass_block = block
                        r.log.say("      通行证不够再开一局；先点「出发」看看是不是有进行中的一局（有就接着打，没有就停下）。")
                if r.tap(s, BOX["lab_home.go"], "出发") != "changed":
                    self.departed = True
                    r.wait_leave(page)
            elif page in ("home", "adventure") and (not self.departed or self.rejoin):
                if same >= 2 and self.afk is not None and self.afk.nudge(s):
                    r.pause(0.8 * self.patience + self.beat)      # 点了没反应：上面多半盖着弹窗，先把它弄掉
                    last, same = "", 0
                elif page == "home":
                    self._tap_wait(s, BOX["home.adventure"], "冒险")
                else:
                    self._tap_wait(s, BOX["adventure.lab"], "黎明界迷宫")
            elif page == "guild_select" and self.rejoin and self.seen_pick3:
                raise Relap("回到迷宫以后点「出发」到了公会选择页，说明原来那一局已经不在了")
            elif page == "guild_select" and self.departed:
                if self.pass_block:                  # 没有进行中的一局，通行证又不够开新的
                    raise Halt("没有进行中的一局可以接着打；" + self.pass_block)
                if self.resume and not self.took_over and not self.resume_said:
                    self.resume_said = True
                    r.log.say("      点了「出发」到了公会选择页：没有进行中的一局，照常开新的一局。")
                self._on_guild_select(s)
            elif page == "dlg_guild_confirm" and self.departed:
                if r.tap(s, BOX["guild_confirm.go"], "出发（会先扣 1 张通行证，撤退时退回）") != "changed":
                    self.seen_confirm = True
                    r.book.opening_dialog_expected = True
                    r.wait_leave(page)
            elif page == "dlg_depart_reward" and self.seen_confirm:
                self.relics.note("出发奖励", s.img, guild=self.guild_name)
                self._tap_wait(s, BOX["depart_reward.close"], "关闭")
            elif page == "dlg_relic_effect" and self.seen_confirm:
                self._on_relic_effect(s)
            elif page == "dlg_pick3" and self.seen_confirm:
                self._on_pick3(s)
            elif page == "join_splash" and self.seen_confirm:
                r.tap(s, BOX["splash.any"], "点一下翻过登场画面")
                r.pause(self.beat)
            elif page in ("dlg_join", "dlg_items") and self.seen_confirm:
                if page == "dlg_join" and not self._learn_join(s):
                    continue
                if page == "dlg_items" and self.cleared and self.loot is not None and not self.loot_done:
                    self._read_loot(s)               # 打通结算后的那张清单：先读完再关
                    last, same = "", 0
                    continue
                if page == "dlg_items" and not self.cleared:
                    self.relics.note("获得道具", s.img)
                self._tap_wait(s, BOX["dialog.outside"], f"点对话框外面关掉「{s.res.name}」")
            elif page == "map" or (page == "dlg_move" and self.seen_pick3):
                try:
                    if page == "map":
                        self._on_map(s)
                    else:
                        self._on_move(s)
                except PageStall as exc:
                    self._recover_stall(s, str(exc))
                    last, same = "", 0
            elif page == "battle_ready" and self.seen_pick3:
                self.team_changed = self.equip_done = self.auto_done = False
                self.team_retry, self.team_expect = 0, None
                self.tb = None
                self.team_empty = 0
                self.sort_tries = self.sort_taps = 0
                if self.want_retreat:                # 打输了决定撤退：从这里回地图
                    self._tap_wait(s, BOX["ready.map"], "查看地图（不打了，回地图撤退）")
                    continue
                # 续打时重开脚下的战斗格会直接进准备页，跳过移动确认。
                if self._resume_battle:
                    self.pending = None
                    self._resume_battle = False
                elif self.pending is not None and self.pending.label in ("normal", "extreme", "boss"):
                    self._enter_tile(self.pending.label)
                self.weak = CD.weak_attr(r.book, s.img)
                if self.weak:
                    r.log.say(f"      敌人的弱点属性：{CD.ATTR_CN[self.weak]}")
                    r.log.event("weak", attr=self.weak)
                if not self._read_enemy(s):          # 名字还没显示全：等一下再看
                    continue
                if self.attempt and self._multi_boss() and self.combined_policy is not None:
                    self._retry_enemy_hp = self._read_retry_enemy_hp(s.img)
                self._check_road_preview()
                self._tap_wait(s, BOX["ready.fight"], "挑战")
            elif page in ("defeat", "defeat_next") and self.seen_pick3:
                attempts = sum(self.report_attempts.values())
                self._on_defeat(s)
                # Reading indexed reports returns to the same result page between teams.
                if sum(self.report_attempts.values()) > attempts:
                    last, same = "", 0
            elif page == "dlg_damage_report" and RP.is_open(to_norm(s.img)):
                self._tap_wait(s, RP.CONFIRM, "确认（关掉伤害报告）")
            elif page == "dlg_team" and self.seen_pick3:
                if self.combined_policy is None or self.advisor is None:
                    raise Halt("未加载 L1/L2 编队输入，保留本局。")
                try:
                    self._on_team(s)
                except LineupBlocked as exc:
                    if not self.batch_restart:
                        raise Halt(f"{exc}，保留本局") from None
                    self._restart_blocked_lineup(exc.page, str(exc))
                    last, same = "", 0
                except PageStall as exc:
                    self._recover_stall(s, str(exc))
                    last, same = "", 0
            elif page == "dlg_sort" and self.seen_pick3:
                self._on_sort(s)
            elif page == "dlg_equip" and self.seen_pick3:
                if not self.auto_done and not auto_equip_disabled(s.img):
                    self._tap_wait(s, BOX["equip.auto"], "自动装备")
                elif self.auto_done and button_lit(s.img, BOX["equip.ok"]):
                    if r.tap(s, BOX["equip.ok"], "装备确定") != "changed":
                        self.equip_done = True
                        r.wait_leave(page)
                else:
                    r.log.event("equip_unchanged" if self.auto_done else "equip_auto_disabled")
                    reason = "装备没有变化" if self.auto_done else "自动装备不可用，跳过本队"
                    if r.tap(s, BOX["equip.cancel"], f"取消（{reason}）") != "changed":
                        self.equip_done = True
                        r.wait_leave(page)
            elif page == "dlg_autoequip" and self.seen_pick3:
                if r.tap(s, BOX["autoequip.ok"], "确认（自动装备）") != "changed":
                    self.auto_done = True
                    r.wait_leave(page)
            elif page == "battle" and self.seen_pick3:
                self._sync_goal("battle")
                self._watch_battle()
            elif page == "win_next" and self.seen_pick3:
                if not self._damage_report(s, "boss" if self.battle_kind == "boss" else "win"):
                    self._settle_tag_attempts()
                    self._tap_wait(s, BOX["win.next"], "下一步")
            elif page == "win" and self.seen_pick3:
                self.win_wait += 1                   # 「下一步」要过一会儿才出来；等了两轮还没有就点它该在的位置
                if self.battle_kind == "boss" and self._damage_report(s, "boss"):
                    pass                             # 首领战的 WIN! 上「伤害报告」在「第 N 战 胜利」那一行：看过了，回主循环重新看画面
                elif self.win_wait >= 3:
                    # Ordinary WIN can advance before a damage-report button appears.
                    if self.battle_kind != "boss" and self._damage_report(s):
                        continue
                    self._settle_tag_attempts()
                    self._tap_wait(s, BOX["win.next"], "下一步（按钮还没显示，点它的位置）")
                else:
                    r.wait_leave(page, 4.0 * self.patience)
            elif page == "recruit_pick" and self.seen_pick3:
                self._on_choice3(s, "角色加入奖励")
            elif page == "relic_pick" and self.seen_pick3:
                self._on_choice3(s, "获得道具的机会")
            elif page == "event" and self.seen_pick3:
                self._on_event(s)
            elif page == "scene" and self.seen_pick3:
                self._tap_wait(s, BOX["scene.skip"], "跳过演出")
            elif page == "result" and self.seen_pick3:
                self._on_result(s)
            elif page == "dlg_chest_result" and self.seen_pick3:
                self._on_chest(s)
            elif page == "dlg_shop" and self.seen_pick3:
                self._on_shop(s)
            elif page == "dlg_buy" and self.seen_pick3:
                self._on_buy(s)
            elif page == "dlg_bought" and self.seen_pick3:
                self._on_bought(s)
            elif page == "dlg_refresh" and self.seen_pick3:
                self._on_refresh(s)
            elif page == "dlg_no_reward" and self.seen_pick3:
                # 标题「确认」、正文只有一句“无法获得报酬。”、下面一个「确认」的提示框（事件里选了“挑战结束”以后弹的）。
                # 两样都对上页面库才会报这个名字；别的叫「确认」的框照旧算不认识的对话框，不走这里
                self._tap_wait(s, BOX["notice.ok"], "确认（提示“无法获得报酬”，只有这一个按钮）")
            elif page == "dlg_shop_exit" and self.seen_pick3:
                if self._tap_wait(s, BOX["shop_exit.ok"], "确认（退出商店）") != "changed":
                    self.shop = None
            elif page == "dlg_status" and self.resume and (self.took_over or not self.seen_confirm):
                self._tap_wait(s, RL.STATUS_CLOSE, "关闭现在的状况，回地图续打")
            elif page == "dlg_monster" and (self.seen_pick3 or self.opening_map):
                self._on_monster(s)
            elif page == "dlg_end":
                self._confirm_retreat(s)
            elif page == "battle_ready" and self.resume and not self.departed:
                # 勾了「接着打进行中的一局」，游戏停在这一局的战斗准备上：先回地图，从地图接手（这一格是什么战斗，回头走上去的时候再认）
                self._tap_wait(s, BOX["ready.map"], "查看地图（接着打进行中的一局：先回地图）")
            elif self.resume and not self.departed and page not in OUTSIDE:
                r.log.shot(s.img, f"takeover_{page}", png=True)
                raise Halt(f"要接着打进行中的一局，得从这一局的地图接手；现在游戏停在「{s.res.name}」上，这一步前面发生了什么我没看到，不敢接。"
                           "请你把这一步点完、回到地图（或者退回迷宫首页、主页），再开始")
            else:
                r.log.shot(s.img, f"unexpected_{page}", png=True)
                raise Halt(f"这一步没想到会出现「{s.res.name}」，停下")
