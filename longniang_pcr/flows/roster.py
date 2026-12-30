"""读角色：到游戏的「角色」页，把账号里每个角色现在显示的头像和名字读一遍，记进头像库（chars.py 的 sightings）。

同时读取账号当前的专武状态。新角色上线、练度变化或换过头像以后可以重新扫描。

走法：角色一览（列表）→ 点第一张卡 → 「角色强化」页：
      上面蓝色横条里是名字，左下角是这个角色现在显示的方头像（和黎明界里的卡片是同一张图）；
      读完点右边的 ▶ 换下一个角色，一直点到又回到第一个角色为止。
只点列表里的第一张卡、角色页的查看页签和右边的 ▶。
「角色强化」页上的 品级提升、自动强化、装备、★变更、显示切换里的选项 一律不碰——每次点 ▶ 之前都要先确认名字横条在；不在就停下。

真机上学到的（2026-11-17）：
  - 横条上**只有本名，不带版本**：凯露（夏日）、凯露（新年）的横条上都只写“凯露”。所以这里读到的是“本名 + 头像”，
    版本由 chars.resolve_sightings 结合头像、属性、职能和已确认的版本统一判断。
  - 横条的宽度跟着名字长短变（“未奏希＆美美＆镜华”的横条比“斑比”的宽一倍），所以先量横条的左右两头再去读里面的字。
  - 名字读不出来、或者读出来的字名单里没有（“碧”读成了“珀”）：不停，头像照记，等头像去认。连续 6 个都这样才停。
  - 是不是换了人、是不是转完一圈回到了第一个：看头像，不看名字（不同版本的名字是一样的）。
"""
from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import cv2
import numpy as np

from .. import chars as CH
from .. import ocr
from .. import ex_scan
from .. import unique_equipment
from ..runner import Halt
from ..vision import account_growth as growth
from ..vision import cards as CD
from ..vision.pages import NORM_H, NORM_W, PageBook, to_norm
from . import roster_seek

TITLE_BOX = (76, 14, 180, 48)            # 左上角的页面标题（“角色一览” / “角色强化”）
BANNER_Y = (100, 128)                    # 名字横条里面的上下范围（真机上量的：横条 y 96～131）
BANNER_MID = 331                         # 横条左右居中在这（“斑比”的横条 x 234～427，“未奏希＆美美＆镜华”的 173～488）
ICON = (98, 568, 0.76)                   # 左下角方头像：中心 x、y，相对黎明界名单卡片的缩放
NEXT_BOX = (1238, 344, 26, 32)           # 右边的 ▶（真机上量的：箭头 x 1232～1268、y 330～390，中心约 (1250, 360)）
FIRST_CARD = (110, 160, 230, 70)         # 列表里第一张卡的中间一块（避开右上角的收藏星和右下角的徽章）
BASE_EQUIPMENT_TAB = (650, 95, 35, 12)
UNIQUE_TAB = (1071, 94, 27, 13)
MAX_CHARS = 600
UNREAD_RUN = 6                           # 连续这么多个角色的名字都读不出来：不是个别字的问题，停下


def banner_extent(norm: np.ndarray) -> tuple[int, int] | None:
    """名字的蓝色横条从哪到哪（x0, x1）。横条不在（被对话框盖住、变暗、不是这一页）返回 None。"""
    band = norm[BANNER_Y[0]:BANNER_Y[1]].astype(np.int16)
    b, r = band[..., 0], band[..., 2]
    on = ((r < 125) & (b > 140) & (b - r > 70)).mean(axis=0) >= 0.12        # 这一列有没有横条的蓝色（字盖住的地方蓝的少，但上下还露着一点）
    if not on[BANNER_MID - 30:BANNER_MID + 30].any():
        return None
    xs = np.where(on)[0]
    x0 = x1 = int(xs[np.abs(xs - BANNER_MID).argmin()])
    while True:                                   # 从中间往两边长，字盖住的窄缝（8 像素以内）跨过去
        left = xs[(xs < x0) & (xs >= x0 - 9)]
        right = xs[(xs > x1) & (xs <= x1 + 9)]
        if not len(left) and not len(right):
            break
        x0 = int(left.min()) if len(left) else x0
        x1 = int(right.max()) if len(right) else x1
    if x1 - x0 < 120 or not (x0 <= BANNER_MID <= x1) or abs((x0 + x1) / 2 - BANNER_MID) > 25:
        return None
    return x0, x1


def banner_visible(norm: np.ndarray) -> bool:
    return banner_extent(norm) is not None


def name_box(extent: tuple[int, int]) -> tuple[int, int, int, int]:
    """横条里面读名字的那一块（两头的圆角各让开几个像素）。"""
    return (extent[0] + 6, BANNER_Y[0], extent[1] - extent[0] - 12, BANNER_Y[1] - BANNER_Y[0])


def equipment_tab(norm: np.ndarray) -> str | None:
    if ex_scan.normal_page(norm):
        return "ex"
    if growth.active_tab(norm, [(1035, 1126)], 91) == 0:
        return "unique"
    return None


class RosterScan:
    def __init__(self, dev: Any, book: PageBook, human: Any, log: Any, stop: Any, chars: CH.CharBook,
                 max_chars: int = MAX_CHARS, patience: float = 1.0):
        self.dev, self.book, self.human, self.log, self.stop, self.chars = dev, book, human, log, stop, chars
        self.max_chars = max_chars
        self.patience = patience
        self.taps = 0
        self.raw: list[str] = []                 # 最近一次读名字时每种读法读到的字（写进记录）
        self.text = ""                           # 最近一次横条上读到的字（对没对上名单都记着，名单更新以后可以重对）
        self.how: str | None = None              # 上一个名字是哪种读法读对的：下一个先试它
        self.count = 0                           # 这一趟看了多少个角色
        self.seen: list[str] = []                # 每个角色横条上读到的本名（没读出来的是空串）
        self.new = 0                             # 其中头像是第一次见的
        self.unread: list[int] = []              # 第几个角色的名字没读出来（头像照记）
        self.unique_pending = []

    # ---- 小工具 ----
    def _shot(self) -> np.ndarray:
        self.stop.check()
        img = self.dev.screenshot()
        self.log.keep(img)
        return img

    def _tap(self, box: tuple[float, float, float, float], label: str, *, fast: bool = False) -> None:
        w, h = self.dev.size
        sx, sy = w / NORM_W, h / NORM_H
        if not (fast and box == NEXT_BOX):
            delay = self.human.react_delay()
            self.human.wait(min(delay, .08) if fast else delay)
        self.human.tap((box[0] * sx, box[1] * sy, box[2] * sx, box[3] * sy), label)
        self.taps += 1
        self.log.event("tap", label=label, box=list(box))

    def _wait(self, seconds: float) -> None:
        self.stop.sleep(seconds * self.patience)

    def _until(self, check, timeout=1.7, interval=.12):
        deadline = time.monotonic() + timeout
        while True:
            img = self._shot()
            norm = to_norm(img)
            if check(img, norm):
                return img, norm
            if time.monotonic() > deadline:
                return None
            self._wait(interval)

    def _tap_scan_step(self, box, label, ready, can_retry):
        self._tap(box, label, fast=True)
        result = self._until(ready, timeout=1.1, interval=.035 if box == NEXT_BOX else .065)
        if result is not None:
            return result
        img = self._shot()
        frame = to_norm(img)
        if ready(img, frame):
            return img, frame
        if not can_retry(frame):
            return None
        self.log.event("roster_retry", n=self.count, label=label)
        self._tap(box, label, fast=True)
        return self._until(ready, timeout=1.7, interval=.08)

    def _wait_for_title(self, title):
        # OCR on the pre-transition frame can take longer than the whole wait.
        def matches_title(image, _norm):
            return growth.page_title(image, title, allow_ocr=False)
        result = self._until(matches_title, timeout=7.0)
        if result is not None:
            return result
        img = self._shot()
        if self.book.recognize(img).page in {"loading", "black", "busy"}:
            self.log.event("roster_waiting_for_load", page=title)
            result = self._until(matches_title, timeout=50.0)
            if result is not None:
                return result
            img = self._shot()
        if growth.page_title(img, title):
            return img, to_norm(img)
        return None

    def account(self, *, standalone: bool = False) -> None:
        img = self._shot()
        frame = to_norm(img)
        if standalone and growth.page_title(img, "公主骑士强化", allow_ocr=False):
            knight = img, frame
        else:
            if standalone and growth.page_title(img, "强化任务", allow_ocr=False):
                self._tap((23,30,44,33), "退出强化任务")
            elif (banner_visible(frame) or equipment_tab(frame)
                  or (standalone and "览" in self._title(img))):
                self._tap((393,676,33,23), "打开公主骑士强化")
            else:
                self._halt(img, "请打开「角色一览」或「公主骑士强化」后再采集账号强化")
            knight = self._wait_for_title("公主骑士强化")
            if knight is None:
                self._halt(self._shot(), "未确认公主骑士强化页")
        img, frame = knight
        tabs = [(440+i*203, 585+i*203) for i in range(4)]
        def active(norm):
            return growth.active_tab(norm, tabs, 84)
        if active(frame) != 0:
            self._tap((475,92,70,16), "属性等级")
        result = self._until(lambda _img,norm: active(norm)==0)
        if result is None:
            self._halt(img, "未确认属性等级页")
        data = {"scanned_at":time.time(), "levels":growth.element_levels(result[0])}
        self._tap((1057,20,28,30), "强化任务")
        tasks = self._wait_for_title("强化任务")
        if tasks is None:
            self._halt(self._shot(), "未确认强化任务页")
        progress = self._mission_counts(tasks[1])
        data.update({key: count for key, (exact, count) in progress.items() if exact})
        self._tap((23,30,44,33), "退出强化任务")
        if self._wait_for_title("公主骑士强化") is None:
            self._halt(self._shot(), "未确认已回到公主骑士强化")
        self._tap((680,90,68,19), "查看属性技能页码")
        tree = self._until(lambda _img,norm: active(norm)==1)
        page = growth.element_page(tree[1]) if tree else None
        if page:
            data["element_visible_page"] = page
            self.log.event("growth_element_page", **page)
        if "element_nodes" in data:
            stage = growth.element_stage(data["element_nodes"])
            if stage:
                location = (self._element_skill_progress(tree[1], page, stage, active) if tree
                            else growth.element_progress(stage, {})[0])
                data["element_skill_progress"] = location
                ranks = growth.element_node_levels(stage, location)
                if ranks is not None:
                    data["talent_skill_node_levels"] = {str(k): v for k, v in ranks.items()}
                labels = []
                for label, branch in zip(("左", "中", "右"), location["branches"].values()):
                    completed = branch["completed"]
                    current = branch.get("in_progress")
                    if current:
                        labels.append(f"{label}第 {current['node']} 个 {current['level']}/{current['max']}")
                    else:
                        labels.append(f"{label}已满 {completed} 个" if completed is not None else f"{label}未读全")
                merge = location["merge"]
                anchor = f"第 {merge} 个合流点" if merge else "起点"
                detail = "本页已点满" if location["page_complete"] else "，".join(labels)
                if partial := location.get("merge_in_progress"):
                    detail += f"，下一合流点 {partial['level']}/{partial['max']}"
                self.log.say(f"  属性技能 第 {location['page']} 页 / {anchor} / {detail}")
                self.log.event("growth_element_progress", **location)
        if "talent_skill_node_levels" not in data:
            self.log.event("element_scan_incomplete", count=data.pop("element_nodes", None),
                           progress=data.pop("element_skill_progress", None))
            self.log.say("  属性技能节点未核齐，保留上次属性树记录，请续扫强化。")
            self.log.dump_recent("halt_element")
        self._tap((1092,92,70,16), "职能精通")
        if not self._until(lambda _img,norm: active(norm)==3):
            self._halt(self._shot(), "未确认职能精通页")
        role_tabs = [(414+104*i,486+104*i) for i in range(8)]
        roles = {}
        for index,key in enumerate(growth.ROLE_KEYS):
            def ready(_img,norm):
                return active(norm)==3 and growth.active_tab(norm,role_tabs,163)==index
            frame = self._shot()
            norm = to_norm(frame)
            result = frame,norm
            if not ready(frame,norm):
                self._tap((436+104*index,172,30,13), "查看职能精通")
                result = self._until(ready)
            if result:
                slots = growth.mastery_slots(*result)
                if slots:
                    roles[key] = slots
        path = self.chars.path.with_name("account_growth.json")
        path.parent.mkdir(parents=True,exist_ok=True)
        from .. import alpha
        previous = alpha.read(path)
        # 普通角色扫描没有打开阿尔法页，不能据此推断全满。
        for key in ("alpha", "alpha_activated_node_ids", "alpha_tree_full"):
            if key in previous:
                data[key] = previous[key]
        coverage = {"elements":len(data["levels"]), "roles":len(roles),
                    "mastery_cards":sum(map(len,roles.values())),
                    "node_counts":[key for key in ("element_nodes","master_nodes") if key in data]}
        data["scan_coverage"] = coverage
        data["levels"] = {**previous.get("levels",{}), **data["levels"]}
        data["mastery_slots"] = {key: dict(value) for key, value in previous.get("mastery_slots",{}).items()}
        for key, slots in roles.items():
            data["mastery_slots"].setdefault(key,{}).update(slots)
        if "element_nodes" not in data:
            for key in ("element_nodes", "element_skill_progress", "talent_skill_node_levels",
                        "element_merge_estimate"):
                if key in previous:
                    data[key] = previous[key]
        if "master_nodes" not in data and "master_nodes" in previous:
            data["master_nodes"] = previous["master_nodes"]
        try:
            alpha.save_growth(path, previous, data)
        except ValueError as exc:
            raise Halt(str(exc)) from exc
        self.log.event("account_growth", **data)
        self.log.say(f"  账号练度已保存到 {path.name}。这次读到 {coverage['elements']}/5 个属性、"
                     f"{coverage['mastery_cards']}/32 张职能卡、{len(coverage['node_counts'])}/2 个技能节点数。")
        if not standalone:
            self.log.say("  保留已有阿尔法记录，未确认时默认全满。")
            frame = self._shot()
            if active(to_norm(frame))!=3:
                self._halt(frame, "未确认角色导航所在页面")
            self._tap((232,666,57,38), "角色一览")

    def open_alpha_lobby(self):
        """完整练度扫描收尾。只从已确认的强化页经冒险进入迷宫首页。"""
        from .retreat_drill import BOX
        from ..vision import alpha_scan

        def adventure(img, _norm):
            result = self.book.recognize(img)
            return result.page == "adventure" and not result.busy and not result.wait

        def lobby(img, _norm):
            return alpha_scan.lobby(cv2.resize(img, (1360, 765)))

        img = self._shot()
        if not growth.page_title(img, "公主骑士强化", allow_ocr=False):
            raise Halt("未确认公主骑士强化页，未点击导航。")
        self._tap(BOX["home.adventure"], "冒险")
        if self._until(adventure, timeout=10, interval=.35) is None:
            raise Halt("未确认冒险页，未点击迷宫入口。")
        self._tap(BOX["adventure.lab"], "黎明界迷宫")
        if self._until(lobby, timeout=12, interval=.35) is None:
            raise Halt("未确认迷宫首页，未进入阿尔法强化。")

    def _element_skill_progress(self, frame, visible_page, stage, active):
        ranks = {}
        progress, targets = growth.element_progress(stage, ranks)
        page = stage[0]
        if not targets:
            return progress
        if not visible_page or visible_page["page"] != page:
            self._tap((1110,548,60,49), "前往属性技能强化地点", fast=True)
            self._wait(.6)
            frame = to_norm(self._shot())
            visible_page = growth.element_page(frame) if active(frame) == 1 else None
            if not visible_page or visible_page["page"] != page:
                return progress
        width, height = self.dev.size
        visited = set()
        for _ in range(8):
            knob = growth.element_scroll_knob(frame)
            if knob is None:
                break
            new = growth.element_tree_ranks(frame, page, knob)
            if any(key in ranks and ranks[key] != value for key, value in new.items()):
                return dict(progress, verified=False)
            proposed = {**ranks, **new}
            measured, pending = growth.element_progress(stage, proposed)
            if measured is None:
                return dict(progress, verified=False)
            progress, targets, ranks = measured, pending, proposed
            if not targets:
                break
            destinations = [growth.element_scroll_target(row, knob) for row in dict.fromkeys(targets)]
            desired = next((y for y in destinations if round(y) not in visited and abs(y - knob) >= 2), None)
            if desired is None:
                break
            visited.add(round(desired))
            x = 1208 * width / NORM_W
            self.human.swipe((x, knob * height / NORM_H), (x, desired * height / NORM_H),
                             duration=.30, hold_end=.14)
            self._wait(.28)
            frame = to_norm(self._shot())
            visible_page = growth.element_page(frame) if active(frame) == 1 else None
            if not visible_page or visible_page["page"] != page:
                break
        return progress

    def _mission_counts(self, frame):
        width, height = self.dev.size
        thumb = growth.mission_scroll_thumb(frame)
        if thumb and thumb[1] > 108:
            x, top, bottom = thumb
            sx, sy = width / NORM_W, height / NORM_H
            self.human.swipe((x*sx, (top+bottom)/2*sy), (x*sx, 92*sy), duration=.36, hold_end=.16)
            self._wait(.34)
            frame = to_norm(self._shot())
        progress = {}
        last_page = None
        stalled = 0
        for step in range(48):
            current = frame[88:474, 430:1210]
            if last_page is not None and np.mean(cv2.absdiff(current, last_page)) < .6:
                stalled += 1
                if stalled >= 2:
                    break
            else:
                stalled = 0
                found_items = growth.read_missions(frame)
                for key, found in found_items.items():
                    progress[key] = max(progress.get(key, (False, 0)), found)
                self.log.event("growth_mission_page", step=step, found=found_items)
                if not found_items and step in (2, 3, 4):
                    self.log.shot(frame, f"growth_mission_{step}", png=True)
                if all(progress.get(key, (False, 0))[0] for key in growth.MISSION_CAPS):
                    break
            last_page = current
            self.human.swipe((625*width/NORM_W, 449*height/NORM_H),
                             (625*width/NORM_W, 230*height/NORM_H), duration=.32, hold_end=.16)
            self._wait(.34)
            frame = to_norm(self._shot())
        self.log.event("growth_missions", progress=progress)
        return progress

    def _title(self, img: np.ndarray) -> str:
        seen = []
        for _how, text in ocr.label_reads(img, TITLE_BOX, ink=None):
            if "览" in text or "强化" in text:
                return text
            if text:
                seen.append(text)
        return " / ".join(seen)

    def _halt(self, img: np.ndarray, why: str) -> None:
        self.log.shot(img, "roster_stop", png=True)
        raise Halt(why)

    def _read_base(self, img: np.ndarray, extent: tuple[int, int]) -> str:
        """读蓝色横条上的本名。描边白字用几种 OCR 读法轮着试。"""
        got = self.chars.read_base(img, name_box(extent), prefer=self.how)
        self.raw, self.text = got["raw"], got["text"]
        if got["base"]:
            self.how = got["how"]
        return got["base"]

    def _note(self, g_name: str | None, base: str) -> str:
        """这一个角色后面跟的说明：全名定下来了没有。"""
        if not base:
            return f"（读到的是“{self.text}”，名单里没有：头像先记着，等更新名单）" if self.text else "（名字没读出来，头像先记着）"
        n = len(self.chars.bases().get(base, []))
        if g_name:
            return "" if g_name == base and n <= 1 else f"→ {g_name}"
        if n <= 1:
            return "（名单里只有 1 个版本，可已经看到不止一张头像：名单不全，等更新名单）"
        return f"（同名共 {n} 个版本，暂未确定，扫描结束后会统一复核）"

    def _is_member(self, frame: np.ndarray, fp: np.ndarray) -> bool:
        icon = CD.locate_card(self.book, frame, *ICON)
        return bool(icon and CD.same_card(fp, icon["fp"]) >= CH.SAME_SIGHT)

    def _next_character(self, fp):
        def avatar(frame):
            if equipment_tab(frame) or banner_visible(frame):
                return CD.locate_card(self.book, frame, *ICON)
            return None

        def changed(_img, frame):
            icon = avatar(frame)
            return bool(icon and icon["fp"] is not None and CD.same_card(fp, icon["fp"]) < .9)

        def same(frame):
            icon = avatar(frame)
            return bool(icon and CD.same_card(fp, icon["fp"]) >= .9)

        result = self._tap_scan_step(NEXT_BOX, "▶ 下一个角色", changed, same)
        if result is not None:
            return result
        img = self._shot()
        frame = to_norm(img)
        if changed(img, frame):
            return img, frame
        if not same(frame):
            self._halt(img, "换人后未确认角色页面")
        return None

    def _read_training(self, g, img, norm, fp, star, current_tab):
        training = g.setdefault("training", {})
        if star is not None:
            training["star"] = star
        started = time.monotonic()
        stats = {}
        training.update(growth.character_panel(img, self._panel_cache, stats))
        panel_done = time.monotonic()
        name = g.get("name")
        uid = self.chars.ids.get(name)
        released = unique_equipment.availability(uid, self.chars.wiki_upgrades.get(name, {}))
        previous = training.get("unique") or {}
        training["unique"] = unique_equipment.loadout(previous, released, {})
        if current_tab != "unique":
            def can_retry(frame):
                old_tab = equipment_tab(frame)
                return (old_tab == current_tab and (old_tab or banner_visible(frame))
                        and self._is_member(frame, fp))

            result = self._tap_scan_step(
                UNIQUE_TAB, "专用装备页签",
                lambda _img, frame: equipment_tab(frame) == "unique" and self._is_member(frame, fp),
                can_retry,
            )
            if result is not None:
                img, norm = result
                current_tab = "unique"
            else:
                img = self._shot()
                norm = to_norm(img)
                current_tab = equipment_tab(norm)
                if not (current_tab or banner_visible(norm)) or not self._is_member(norm, fp):
                    self._halt(img, "未确认当前角色的专用装备页签")
                if current_tab != "unique":
                    self.log.event("roster_training_tab_missed", n=self.count, tab="unique")
        if current_tab == "unique":
            equipment = growth.unique_equipment_slots(img, norm, uid, released)
            training["unique"] = unique_equipment.loadout(previous, released, equipment)
        return dict(**stats, panel_ms=round((panel_done - started) * 1000),
                    equipment_ms=round((time.monotonic() - panel_done) * 1000))

    # ---- 主流程 ----
    def _avatar(self, frame):
        if banner_visible(frame) or equipment_tab(frame):
            icon = CD.locate_card(self.book, frame, *ICON)
            if icon:
                return icon["fp"]
        return None

    def _seek(self, index, position):
        target = self.chars.sightings[index]
        self.log.say(f"  正在查找第 {position+1} 个角色，{target.get('name') or '按头像确认'}。")
        roster_seek.seek(self, position, target["fp"], self._avatar)
        return target["fp"]

    def run(self, mode="full") -> dict[str, Any]:
        self._panel_cache = []
        try:
            with ThreadPoolExecutor(max_workers=1, thread_name_prefix="roster-ocr") as worker:
                return self._run(mode, worker)
        finally:
            self._panel_cache.clear()

    def _run(self, mode, worker):
        t0 = time.time()
        if not ocr.available():
            raise Halt("这台电脑上的文字识别（OCR）没装好，读不了名字：" + ocr.why_missing())
        self.log.event("ocr", line=ocr.line_mode())
        entered = tapped_first = False
        done = False                                  # 转了一圈回到第一个角色（或者名单到头了）= 读完了
        # 以前完整读过一遍的（老的库没有这个记号、但读到的不少，也算）：这一次中途停下也不作废——读到的头像是攒着的，只会多不会少。
        # 从来没读完过的：先记成“没读完”，中途停下的话，这份名单不拿来判断“有没有这个角色”
        repair = mode == "repair"
        if mode == "full" and not (self.chars.scan.get("done") or (not self.chars.scan and len(self.chars.roster) >= 30)):
            self.chars.scan = {"done": False, "count": 0}
        first: np.ndarray | None = None               # 第一个角色的头像：转一圈回到它就算读完
        prev: np.ndarray | None = None
        last_read: tuple[str, np.ndarray] | None = None
        early_star: tuple[np.ndarray, int] | None = None
        next_frame = None
        order = []
        targets = []
        expected = None
        if mode == "resume":
            order = roster_seek.checkpoint(self.chars)
            first = self.chars.sightings[order[0]]["fp"]
            anchor = self._seek(order[-1], len(order)-1)
            next_frame = self._next_character(anchor)
            if next_frame is None:
                raise Halt("断点后未能切换到下一人，保留断点，请重试")
            entered = True
            self.log.say(f"  上次已采集 {len(order)} 人，从下一人继续。")
        elif repair:
            targets = roster_seek.pending(self.chars)
            if not targets:
                raise Halt("没有待补采的角色或专武。")
            positions = {i: n for n, i in enumerate(self.chars.scan.get("order", []))}
            expected = self._seek(targets[0], positions.get(targets[0], targets[0]))
            entered = True
        bad = noname = unread_run = 0
        while True:
            prefetched = False
            switched = next_frame is not None
            if next_frame is None:
                img = self._shot()
                norm = to_norm(img)
            else:
                img, norm = next_frame
                next_frame = None
            # 「角色强化」页的记号：名字的蓝色横条在（被别的东西盖住就不在了）。横条不在时才去读左上角的标题，看是不是还在列表上
            extent = banner_extent(norm)
            current_tab = equipment_tab(norm)
            icon = None
            if extent is not None or current_tab:
                icon = CD.locate_card(self.book, norm, *ICON)
            if icon:
                early_fp = icon["fp"]
                if (early_fp is not None and CD.same_card(prev, early_fp) < .9
                        and (early_star is None or CD.same_card(early_star[0], early_fp) < .9)):
                    star = growth.character_star(img)
                    if star is not None:
                        early_star = (early_fp, star)
            if extent is None and not (current_tab and icon):
                title = self._title(img)
                if "览" in title and not entered and not tapped_first:
                    self.log.say("  现在是：角色一览。点第一张卡进去。")
                    self._tap(FIRST_CARD, "列表里的第一张角色卡", fast=True)
                    self._wait(.12)
                    tapped_first, bad = True, 0       # 只点这一次；之后等它切过去
                    continue
                bad += 1
                if bad <= 6:                          # 页面还在切换
                    self._wait(0.5)
                    continue
                if "览" in title and entered:
                    where = "扫描中途回到了角色列表"
                elif "角色强化" in title:
                    where = "已读到「角色强化」标题，但未找到名字横条，也未能同时确认装备页签和角色头像"
                else:
                    where = f"未能确认角色强化页，左上角读到“{title or '空白'}”"
                self._halt(img, f"{where}。请等待画面稳定、关闭遮挡窗口，再从角色一览或角色强化页扫描")
            entered = True
            base = ""
            known = None
            if icon and icon["fp"] is not None:
                known = next((g for g in self.chars.sightings
                              if CD.same_card(g["fp"], icon["fp"]) >= CH.SAME_SIGHT), None)
                if known:
                    base = CH.base_of(known.get("name")) or self.chars.base_of_sighting(known)
                if not base:
                    base = CH.base_of(self.chars.reference_portrait_name(icon["fp"], icon["attr"]))
            if repair and not self.chars.sightings[targets[0]].get("name"):
                base = ""
            if base:
                self.text, self.raw = "", []
                read = "头像"
            elif current_tab and icon:
                bad += 1
                if bad > 4:
                    self._halt(img, "新头像无法切回装备页核对名字")
                self._tap(BASE_EQUIPMENT_TAB, "装备页签，核对新头像的名字")
                self._wait(0.5)
                last_read = None
                continue
            else:
                base = self._read_base(img, extent)
                read = self.how if base else None
            if icon is None or icon["fp"] is None:
                bad += 1
                if bad <= 4:
                    self._wait(0.4)
                    continue
                self._halt(img, "「角色强化」页上左下角的头像没找到，停下（画面已存下来）")
            fp = icon["fp"]
            if not base and noname < 3:               # 名字没读出来：多半是换角色的过渡还没完，等一下再读几次
                noname += 1
                last_read = None
                self._wait(0.35)
                continue
            # 侧箭头换人时数据先于立绘更新。专武页已切到已知头像，直接读这一帧。
            ready = (switched and current_tab == "unique" and known and base
                     and CD.same_card(known["fp"], fp) >= .9)
            if not ready and (last_read is None or last_read[0] != base or CD.same_card(last_read[1], fp) < .9):
                last_read = (base, fp)
                self._wait(.20)
                continue
            bad = noname = 0
            if repair and CD.same_card(expected, fp) < CH.SAME_SIGHT:
                self._halt(img, "头像与待补采目标不一致，取消写入")
            if prev is None or CD.same_card(prev, fp) < .9:
                if first is not None and CD.same_card(first, fp) >= 0.9:
                    self.log.say("  又回到了第一个角色：全部读完。")
                    done = True
                    break
                if repair:
                    matches = [i for i, g in enumerate(self.chars.sightings)
                               if CD.same_card(g["fp"], fp) >= CH.SAME_SIGHT]
                    if matches != targets[:1]:
                        raise Halt("存在相似头像，无法唯一确认补采对象")
                elif order and any(CD.same_card(fp, self.chars.sightings[i]["fp"]) >= CH.SAME_SIGHT
                                   for i in order):
                    raise Halt("本轮提前遇到已采集角色，排序可能发生变化。请恢复原排序后继续扫描。")
                how = self.chars.add_sighting(base, fp, icon["role"], icon["attr"], text=self.text)
                index = next(i for i,x in enumerate(self.chars.sightings) if CD.same_card(x["fp"], fp) >= CH.SAME_SIGHT)
                g = self.chars.sightings[index]
                self.count += 1
                star = early_star[1] if early_star and CD.same_card(early_star[0], fp) >= .9 else None
                pending = dict(g, training=dict(g.get("training") or {}))
                # 仅专武页可离线识别。设备、日志和断点仍由主线程操作，最多提前一人。
                prefetched = bool(ready and not repair and self.count < self.max_chars)
                if prefetched:
                    task = worker.submit(self._read_training, pending, img.copy(), norm.copy(),
                                         fp, star, current_tab)
                    next_frame = self._next_character(fp)
                    timing = task.result()
                else:
                    timing = self._read_training(pending, img, norm, fp, star, current_tab)
                self.log.event("character_growth", n=self.count, star=star, training=pending["training"],
                               prefetched=prefetched, **(timing or {}))
                g["training"] = pending["training"]
                if not repair:
                    if first is None:
                        first = fp
                    roster_seek.record(self.chars, order, index)
                self.seen.append(base)
                self.new += how == "new"
                what = f"{CD.ROLE_CN[icon['role']]}/{CD.ATTR_CN[icon['attr']]}"
                if star is not None:
                    what += f"　{star}星"
                slots = g["training"]["unique"]
                what += "　" + unique_equipment.describe(slots)
                if missing := unique_equipment.pending(slots):
                    self.unique_pending.append({"character": g.get("name") or base or f"第 {self.count} 个角色", "slots": missing})
                self.log.say(f"  [{self.count:3d}] {base or self.text or '？'}　{what}　{self._note(g.get('name'), base)}".rstrip())
                self.log.event("roster", n=self.count, base=base, name=g.get("name"), via=g.get("via"), role=icon["role"], attr=icon["attr"],
                               how=how, star=star, read=read, raw=self.raw,
                               box=list(name_box(extent)) if extent else None)
                if extent:
                    self.log.shot(ocr.cut(img, (extent[0] - 4, BANNER_Y[0] - 6, extent[1] - extent[0] + 8, BANNER_Y[1] - BANNER_Y[0] + 12)),
                                  f"name_{self.count:03d}")
                if base:
                    unread_run = 0
                else:
                    unread_run += 1
                    self.unread.append(self.count)
                    if len(self.unread) <= 3:
                        self.log.shot(img, f"roster_unread_{self.count}", png=True)
                    if unread_run >= UNREAD_RUN:
                        self._halt(img, f"连续 {UNREAD_RUN} 个角色的名字都没读出来（最后一次读到的是 {self.raw}），不像是个别字的问题，停下")
                if repair or self.count == 1 or self.count % 10 == 0:
                    if not self.chars.save():
                        raise Halt(f"保存角色进度失败：{self.chars.error}")
                if repair:
                    targets.pop(0)
                    if not targets:
                        done = True
                        break
                    if self.count >= self.max_chars:
                        break
                    if not self._is_member(to_norm(self._shot()), fp):
                        raise Halt("补采后角色页已变化，已停止")
                    self._tap((23,30,40,26), "返回角色一览")
                    if not self._until(lambda img, frame: roster_seek.thumb(frame) is not None
                                       and "览" in self._title(img), timeout=3):
                        raise Halt("未返回角色一览，已保存已补采的角色")
                    expected = self._seek(targets[0], positions.get(targets[0], targets[0]))
                    last_read = early_star = None
                    continue
                if self.count >= self.max_chars:
                    self.log.say(f"  已经读了 {self.count} 个，到上限了，结束。")
                    break
            prev = fp
            last_read = None
            early_star = None
            if not prefetched:
                next_frame = self._next_character(fp)
            if next_frame is None:
                self.log.say("  连续点击后未能换人，已保留断点。")
                break
        # 读完一圈了才算数：编队时要靠这份名单分“玩家自己有的角色”和“黎明界借的角色”，只读了一半的话没读到的会被当成没有
        if done and not repair:
            from .. import unit_preload
            self.chars.scan = {"done": True, "count": len(order), "order": order,
                               "roster_revision": time.time_ns(),
                               "unit_notices": sorted(unit_preload.notice_events())}
            self.chars.pool_owned.clear()
        st = self.chars.resolve_sightings()
        self.chars.save()
        res = {"ok": True, "done": bool(done), "count": self.count, "read": sum(1 for b in self.seen if b), "new": self.new, "unread": len(self.unread),
               "named": st["named"], "split": st["split"], "library": st["total"], "taps": self.taps, "seconds": round(time.time() - t0, 1),
               "unique_pending": self.unique_pending}
        self.log.event("done", **res)
        return res
