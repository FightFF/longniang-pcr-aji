"""只解析当前可见的一层。退票动作是建议，执行权留给 Walk。"""
from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum

import numpy as np

from . import afk, ocr


class GoalKind(str, Enum):
    PROGRESS_RUN = "progress_run"
    RETREAT_REFUND = "retreat_refund"
    RECOVER_TO_LAB = "recover_to_lab"
    REJOIN_RUN = "rejoin_run"


@dataclass(frozen=True)
class TaskGoal:
    kind: GoalKind
    reason: str = ""
    allow_refund_retreat: bool = False
    retreat_stage: str | None = None
    battle_phase: str | None = None


@dataclass(frozen=True)
class DialogButton:
    role: str
    text: str
    box: afk.NBox


@dataclass(frozen=True)
class DialogView:
    title: str
    body: str
    buttons: tuple[DialogButton, ...]
    has_refund_hint: bool
    has_pay_risk: bool
    has_block_risk: bool
    overlay_kind: str | None
    blocked_word: str = ""
    refund_denied: bool = False

    def button(self, *roles):
        for role in roles:
            for button in self.buttons:
                if button.role == role:
                    return button
        return None


_ROLES = {
    "confirm": afk.OKAY + ("返回标题画面",),
    "cancel": ("取消", "否", "不了", "返回", "不继续", "稍后"),
    "close": ("关闭",),
    "skip": ("跳过", "SKIP"),
    "retry": afk.RETRY,
    "download": ("下载", "开始下载"),
    "resume": ("继续", "再开", "继续探索", "继续挑战"),
    "settle": ("结算", "获得报酬", "领取报酬", "带报酬", "结束探索"),
}


def _role(text):
    compact = re.sub(r"[()（）]", "", text)
    if re.fullmatch(r"(撤退|放弃)无报酬|无报酬(撤退|放弃)", compact):
        return "retreat_no_reward"
    if compact == "返回有报酬":
        return "settle"
    if len(compact) <= 12 and any(w in compact for w in ("结算", "带报酬", "获得报酬")):
        return "settle"
    return next((role for role, words in _ROLES.items() if text.upper() in words), None)


_END_CUES = ("通行证", "退票", "撤退", "结算", "放弃", "报酬", "结束探索", "结束确认")


def _overlay(faint, text, roles, pay):
    if any(w in faint for w in afk.MAINT_WORDS) and "close" not in roles:
        return "maint"
    if ("应用商店" in faint or "版本更新" in faint or
            (any(w in faint for w in ("下载", "更新", "升级")) and any(w in faint for w in afk.CLIENT_CUES))):
        return "client_update"
    if pay:
        return None
    if "日期" in text and "变更" in text:
        return "daychange"
    if any(w in text for w in ("网络", "连接", "通信", "超时", "通讯", "下载失败", "下载出错")):
        if "retry" in roles:
            return "net_retry"
        if roles == {"confirm"} and any(w in text for w in ("错误", "出错", "失败", "超时", "中断", "异常", "断开", "返回标题", "无法连接")):
            return "net_reset"
    if "下载" in faint:
        return "data_download" if "下载" in text and any(w in text.upper() for w in afk.DOWNLOAD_CUES) else None
    # “是否继续撤退”也含有续局关键词。结束类弹窗只能交给 Walk。
    ending = any(w in faint for w in _END_CUES)
    if not ending and any(w in text for w in afk.RESUME_CUES):
        return "resume_prompt"
    if roles and roles <= {"close", "skip"}:
        return "notice"
    if roles == {"confirm"} and not ending and not any(w in faint for w in ("取消", "否", "不了", "返回")):
        return "notice"
    return None


def _join_reward_labels(layer):
    """战败按钮分两行。仅合并同列紧邻、两行均明确的标签。"""
    result = list(layer)
    for first in layer:
        raw, (x, y, w, h), score = first
        label = afk._clean(raw)
        if label not in ("撤退", "返回") or score < .5 or y < 360:
            continue
        expected = "无报酬" if label == "撤退" else "有报酬"
        matches = []
        for second in result:
            text, (u, v, a, b), confidence = second
            if (confidence >= .5 and afk._clean(text).strip("()（）") == expected
                    and abs(x + w / 2 - u - a / 2) <= 16 and 10 <= v + b / 2 - y - h / 2 <= 38):
                matches.append(second)
        if len(matches) == 1:
            second = matches[0]
            _, (u, v, a, b), confidence = second
            left, top = min(x, u), min(y, v)
            box = (left, top, max(x + w, u + a) - left, max(y + h, v + b) - top)
            result.remove(first)
            result.remove(second)
            result.append((label + expected, box, min(score, confidence)))
    return result


def parse_top_dialog(items, bar_y=None) -> DialogView:
    full = afk.guard_text(items)
    blocked = next((w for w in afk.BLOCK if w in full), "")
    top, bottom = (0, 720) if bar_y is None else (bar_y - 10, 730 - bar_y)
    layer = [i for i in items if top <= i[1][1] + i[1][3] / 2 <= bottom]
    faint = afk.guard_text(layer)
    if "撤退" in faint and "报酬" in faint:
        layer = _join_reward_labels(layer)
    risk_text = re.sub(r"消耗(?:约?[\d.]+[KMG]B的?)?流量", "", faint, flags=re.I) if "下载" in faint else faint
    pay = any(w in risk_text for w in afk.PAY_WORDS)
    titles, lines, buttons = [], [], []
    for raw, (x, y, w, h), score in sorted(layer, key=lambda i: (i[1][1], i[1][0])):
        text = afk._clean(raw)
        if score < 0.5 or not text:
            continue
        cy = y + h / 2
        if bar_y is not None and cy <= bar_y + 48:
            titles.append(text)
            continue
        role = _role(text)
        if role and 0 <= x < x + w <= 1280 and 0 <= y < y + h <= 720:
            left, up = max(0, x - 6), max(0, top, y - 4)
            box = (left, up, min(1280, x + w + 6) - left, min(720, bottom, y + h + 4) - up)
            buttons.append(DialogButton(role, text, box))
        else:
            lines.append((cy, text))
    buttons.sort(key=lambda b: b.box[1] + b.box[3] / 2, reverse=True)
    # 同行还有没读准的选项时，不能把它当成单按钮公告或明确的退票确认。
    if buttons:
        row = buttons[0].box
        for raw, box, score in layer:
            text = afk._clean(raw)
            if (text and abs(box[1] + box[3] / 2 - row[1] - row[3] / 2) <= 20
                    and (score < 0.5 or not _role(text))):
                buttons.append(DialogButton("other", text, box))
    roles = {b.role for b in buttons}
    cutoff = min((b.box[1] + b.box[3] / 2 for b in buttons), default=bottom + 1)
    title = "".join(titles)
    body = "".join(t for cy, t in lines if cy < cutoff)
    text = title + "".join(t for _, t in lines) + "".join(b.text for b in buttons)
    denied = _denies_refund(faint)
    refund = not denied and bool(_REFUND_PROMISE.search(body))
    kind = _overlay(faint, text, roles, pay)
    return DialogView(title, body, tuple(buttons), refund, pay, bool(blocked), kind, blocked, denied)


# 要求返还动作直接指向通行证，避免把“返还金币”和另一句的“通行证”拼在一起。
_REFUND_PROMISE = re.compile(
    r"(?:返还|退还|退回)(?:相应的|本次(?:使用|消耗)的)?(?:[一\d]+张)?(?:迷宫)?通行证"
    r"|通行证(?:将会?|会|可|已)?(?:被|全额|自动)*(?:返还|退还|退回)"
    r"|(?:将会?|会|可|自动|撤退后)退票(?!次数|规则|额度|上限)"
)


def _denies_refund(text):
    # OCR 偶尔漏掉“无法获得报酬，但会返还…”中间的逗号。否定只针对报酬。
    text = text.replace("无法获得报酬但会返还", "无法获得报酬，但会返还")
    return bool(re.search(
        r"(?:不|没|无法|无权|未|禁止).{0,6}(?:返还|退还|退回|退票)"
        r"|扣票|(?:扣除|消耗|扣取).{0,10}通行证|通行证.{0,6}(?:扣除|扣取|扣掉)"
        r"|退票.{0,8}(?:用尽|耗尽|用完|不足|上限|为0|剩余0|失败)", text))


def retreat_dialog_action(view: DialogView) -> afk.Act | None:
    if view.has_block_risk or view.has_pay_risk or not view.has_refund_hint or view.overlay_kind:
        return None
    choose = view.button("retreat_no_reward")
    button = choose or view.button("confirm")
    if not button or (not choose and (view.button("settle") or button.text not in ("确认", "确定"))):
        return None
    if sum(b.role == button.role for b in view.buttons) != 1:
        return None
    allowed = {"retreat_no_reward", "settle", "cancel"} if choose else {"confirm", "cancel"}
    if any(b.role not in allowed for b in view.buttons):
        return None
    x, y, w, h = button.box
    if not (120 <= x + w / 2 <= 1160 and 360 <= y + h / 2 <= 650 and w <= 340 and h <= 90):
        return None
    return afk.Act("choose" if choose else "confirm", button.text, button.box)


def same_button(a, b):
    """允许 OCR 框边缘抖动，原点击中心必须仍在新按钮内部。"""
    return all(abs(a[i] + a[i + 2] / 2 - b[i] - b[i + 2] / 2) <= min(a[i + 2], b[i + 2]) / 4
               for i in (0, 1))


def semantic_refund_layout(img, bar_y):
    if bar_y is None or not isinstance(img, np.ndarray) or not ocr.available():
        return None
    items = afk.read_screen(img)
    if items:
        act = retreat_dialog_action(parse_top_dialog(items, bar_y))
        if act:
            return act.kind, act.box
    return None


def template_safe(seen, layout):
    """模板能独立工作，但不能覆盖 OCR 明确读出的风险或相反布局。"""
    bar = getattr(seen.res, "bar_y", None)
    if bar is None or not isinstance(seen.img, np.ndarray) or not ocr.available():
        return True
    items = afk.read_screen(seen.img)
    if not items:
        return True
    view = parse_top_dialog(items, bar)
    if view.has_block_risk or view.has_pay_risk or view.overlay_kind or view.refund_denied:
        return False
    if layout == "confirm":
        return not view.button("retreat_no_reward", "settle")
    return not view.button("confirm")


def daychange_box(seen, fallback):
    from .runner import Halt
    items = afk.read_screen(seen.img) if isinstance(seen.img, np.ndarray) else None
    if items:
        view = parse_top_dialog(items, getattr(seen.res, "bar_y", None))
        if view.has_block_risk or view.has_pay_risk or view.overlay_kind not in (None, "daychange", "notice"):
            raise Halt("日期变更画面存在风险或其他弹窗，停止点击")
        button = view.button("confirm")
        if button and button.box[1] >= 340:
            return button.box
    return fallback


def decide_for_goal(items, dialog, goal: TaskGoal, poke_ok=False, generic_ok=False, bar_y=None):
    view = parse_top_dialog(items, bar_y)
    recovering = goal.kind in (GoalKind.RECOVER_TO_LAB, GoalKind.REJOIN_RUN)
    kind = view.overlay_kind
    if view.has_block_risk:
        return afk.Block(f"画面上有「{view.blocked_word}」")
    if kind == "maint":
        return afk.Block("游戏在维护")
    if kind == "client_update":
        return afk.Block("游戏要更新客户端")
    if not dialog:
        return afk._outside(items, recovering, poke_ok)

    def action(name, *roles):
        b = view.button(*roles)
        return afk.Act(name, b.text, b.box) if b else None

    if view.has_pay_risk:
        return action("cancel", "cancel", "close") if recovering else None
    if kind == "daychange":
        return action("daychange", "confirm")
    if kind == "net_retry":
        return action("retry", "retry")
    if kind == "net_reset":
        return action("neterr", "confirm")
    if recovering and kind == "data_download":
        return action("download", "download", "confirm")
    if recovering and kind == "resume_prompt":
        return action("resume", "resume", "confirm")
    if kind == "notice" and (recovering or generic_ok):
        dismiss = view.button("close", "skip")
        if dismiss:
            return afk.Act(dismiss.role, dismiss.text, dismiss.box)
        if goal.kind != GoalKind.RETREAT_REFUND and len(view.buttons) == 1:
            return action("info", "confirm")
    if goal.kind == GoalKind.RETREAT_REFUND and goal.allow_refund_retreat and bar_y is not None:
        act = retreat_dialog_action(view)
        if act and goal.retreat_stage in (None, "choose_or_confirm", act.kind):
            return act
    return None
