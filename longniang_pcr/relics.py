"""本局实得遗物账本。数据仅用于观察。"""
from __future__ import annotations

import json
import re
import unicodedata
from difflib import SequenceMatcher
from uuid import uuid4
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=1)
def catalog():
    path = Path(__file__).resolve().parents[1] / "data" / "relics.json"
    return json.loads(path.read_text(encoding="utf-8"))


def clean(text):
    return "".join(unicodedata.normalize("NFKC", text).split())


def normalized_name(text):
    return re.sub(r"[·・•.\-—–]", "", clean(text))


def identify(text):
    text = normalized_name(text)
    matches = [(normalized_name(item["name"]), key) for key, item in catalog()["items"].items()
               if normalized_name(item["name"]) in text]
    # 短名称可能包含在另一件遗物的完整名称里。
    return [key for name, key in matches
            if not any(name != other and name in other for other, _ in matches)]


def read_screen(img, crop=None):
    from . import ocr
    from .vision.pages import to_norm
    screen = to_norm(img)
    if crop:
        x, y, w, h = crop
        screen = screen[y:y+h, x:x+w]
    return " ".join(text for text, _, confidence in ocr.read_items(screen) if confidence >= .65)


def card(text):
    ids = identify(text)
    key = ids[0] if len(ids) == 1 else None
    series, delta, current = _card_points(text)
    if key and series:
        item = catalog()["items"][key]
        if (series, delta) != (item["series"], item["points"]):
            key = None
    return key, series, delta, current


def _card_points(text):
    match = re.search(r"(加速|削弱|暴击|强化|守备)\+([01235])(?!\d)(?:[】\]]?\(?当前:(\d+))?", clean(text))
    if not match:
        return None, None, None
    series, delta, current = match.groups()
    current = int(current) if current is not None else None
    return series, int(delta), current if current is not None and current <= 150 else None


def _fuzzy_card(names, effects, candidates):
    names = {normalized_name(name) for name in names}
    effects = normalized_name(effects)
    ranked = []
    for key, item in candidates.items():
        name = normalized_name(item["name"])
        similarity = max((SequenceMatcher(None, name, seen, autojunk=False).ratio()
                          for seen in names if abs(len(name) - len(seen)) <= 1), default=0.)
        effect = normalized_name(item["effect"])
        other_effects = [normalized_name(other["effect"]) for other_key, other in candidates.items()
                         if other_key != key]
        length = min(5, len(effect))
        fragments = (effect[start:start + length] for start in range(len(effect) - length + 1))
        distinctive = length >= 4 and any(
            fragment in effects and all(fragment not in other for other in other_effects)
            for fragment in fragments
        )
        ranked.append((similarity, distinctive, key))
    ranked.sort(reverse=True)
    if not ranked:
        return None, "no_candidates"
    similarity, distinctive, key = ranked[0]
    if similarity < .82:
        return None, "low_name_similarity"
    if len(ranked) > 1 and similarity - ranked[1][0] < .15:
        return None, "ambiguous_name"
    if not distinctive or any(other[1] for other in ranked[1:]):
        return None, "effect_unconfirmed"
    return key, "fuzzy_name_and_effect"


def reward_ids(img, options, *, diagnostics=None):
    """Local name OCR for all three reward cards before the tap."""
    from . import ocr
    from .vision.pages import to_norm

    panels = [[] for _ in options]
    screen = to_norm(img)
    crop = screen[212:515, 98:1181]
    for word, (x, y, width, height), confidence in ocr.read_items(crop):
        i = int((x + width/2)//370)
        if 0 <= i < len(options):
            panels[i].append((word, (x, y + 212, width, height), float(confidence)))
    data = catalog()["items"]
    ids = []
    for i, (rows, (series, stars)) in enumerate(zip(panels, options, strict=True)):
        text = " ".join(word for word, _, confidence in rows if confidence >= .65)
        x = 106 + i * 370
        # The third card sits lower. Prefer the detected points row when available.
        points_y = next((y for word, (_, y, _, _), confidence in rows
                         if confidence >= .65 and _card_points(word)[0] == series), (436, 443, 466)[i])
        name_y = points_y - 58
        narrow, focused = [], []
        candidates = {key: item for key, item in data.items()
                      if (item["series"], item["stars"]) == (series, stars)}
        read_series, delta, current = _card_points(text)
        if read_series == series:
            candidates = {key: item for key, item in candidates.items() if item["points"] == delta}
        else:
            delta, current = None, None
        exact = set(identify(text)) & candidates.keys()
        key, reason = None, "ambiguous_exact_name"
        if len(exact) == 1:
            key, reason = next(iter(exact)), "card_exact"
        else:
            strip = screen[name_y:points_y, x:x + 320]
            narrow = ocr.read_items(ocr.on_canvas(strip, 27))
            names = [word for word, _, confidence in narrow if confidence >= .65]
            retry = set(identify(" ".join(names))) & candidates.keys()
            if len(retry) == 1 and (not exact or retry <= exact):
                key, reason = next(iter(retry)), "name_exact"
            elif not exact and not retry:
                # The original crop may cut off the bottom of the effect text.
                effect_y = points_y + 40
                effects = [word for word, (_, y, _, _), confidence in rows if confidence >= .70 and y >= effect_y]
                names.extend(word for word, (_, y, _, _), confidence in rows
                             if confidence >= .65 and name_y <= y < points_y)
                key, reason = _fuzzy_card(names, "".join(effects), candidates)
                if key is None and names and candidates:
                    focused = ocr.read_items(ocr.on_canvas(screen[effect_y:points_y + 128, x:x + 320], 21))
                    effects.extend(word for word, _, confidence in focused if confidence >= .70)
                    key, reason = _fuzzy_card(names, "".join(effects), candidates)
        observed_stars = stars
        if key is None and not candidates and delta is not None:
            # 星级与点数冲突。仅接受单独名称行的精确匹配，拒绝两次读数互相矛盾。
            labels = {normalized_name(word) for word, _, confidence in (*rows, *narrow) if confidence >= .90}
            matches = identify(" ".join(word for word, _, score in (*rows, *narrow) if score >= .65))
            if len(matches) == 1:
                uid = matches[0]
                item = data[uid]
                if (normalized_name(item["name"]) in labels and item["stars"] != stars
                        and (item["series"], item["points"]) == (series, delta)):
                    key, stars, reason = uid, item["stars"], "corrected_stars"
        ids.append(key)
        if diagnostics is not None:
            diagnostics.append(dict(slot=i+1, series=series, stars=stars, delta=delta, current=current, id=key,
                                    candidates=list(candidates), reason=reason, observed_stars=observed_stars,
                                    card_ocr=[(word, confidence) for word, _, confidence in rows],
                                    name_ocr=[(word, float(confidence)) for word, _, confidence in narrow],
                                    effect_ocr=[(word, float(confidence)) for word, _, confidence in focused]))
    return ids


def recognition_failure(read, fallback):
    reasons = {"no_candidates": "系列、星级与点数没有匹配条目", "low_name_similarity": "名称相似度不足",
               "ambiguous_name": "名称候选接近", "ambiguous_exact_name": "精确名称未唯一匹配",
               "effect_unconfirmed": "效果文字未能复核"}
    words = dict.fromkeys((*read.get("name_ocr", ()), *read.get("card_ocr", ()), *read.get("effect_ocr", ())))
    sample = "、".join(f"「{word}」{confidence:.0%}" for word, confidence in list(words)[:4]) or "未读到文字"
    reason = reasons.get(read["reason"], read["reason"])
    return f"      遗物第 {read['slot']} 格未识别。OCR {sample}。{reason}。{fallback}。"


def reward_points(book, series, read, estimate):
    if read["current"] is not None:
        return read["current"], True
    if book is not None and series in book.points:
        return book.points[series], series in book.exact
    return estimate, None


def reward_preview(option, slot):
    before, after = option["points_before"], option["points_after"]
    exact, estimated = option["points_exact"], option["delta_estimated"]
    prefix = "" if exact else "至少 " if exact is False else "估计 "
    end = f"估计 {after}" if exact and estimated else f"按估算增量 {after}" if estimated else f"{prefix}{after}"
    steps = "、".join(map(str, option["thresholds"]))
    if steps:
        status = "预计达到" if estimated or exact is None else "跨过" if exact else "已确认下限达到"
        tiers = f"，{status} {steps} 点档"
    else:
        tiers = "，按以上点数无新增档位"
    return (f"      遗物第 {slot} 格 {option['series']} ★{option['stars']} {option['name'] or '名称待确认'}。"
            f"{prefix}{before} → {end} 点{tiers}。")


class Ledger:
    def __init__(self, log):
        self.log = log
        self.entries = []
        self.points = dict.fromkeys(catalog()["tiers"], 0)
        self.exact = set(self.points)
        self.seen = set()

    def summary(self):
        return {s: {"points": n, "exact": s in self.exact,
                    "effects": [text for k, text in catalog()["tiers"][s].items() if n >= int(k)]}
                for s, n in self.points.items()}

    def report(self, why):
        totals = self.summary()
        self.log.say("      遗物套装（" + why + "）：" + "、".join(
            f"{s}{v['points']}" if v["exact"] else (f"{s}至少{v['points']}" if v["points"] else s+"未知")
            for s, v in totals.items()))
        self.log.event("relic_summary", reason=why, series=totals)

    def gain(self, token, source, key=None, series=None, delta=None, current=None, quantity=1):
        if token in self.seen:
            return
        self.seen.add(token)
        item = catalog()["items"].get(key, {})
        if item:
            series, delta = item["series"], item["points"]
        if not item and delta is None:
            if series:
                self.exact.discard(series)
            else:
                self.exact.clear()
        old = self.points.get(series)
        if current is not None and series:
            self.points[series] = current
            self.exact.add(series)
        before = self.points.get(series)
        if series and delta is not None:
            self.points[series] += delta * quantity
        after = self.points.get(series)
        unlocked = [text for n, text in catalog()["tiers"].get(series, {}).items()
                    if before < int(n) <= after]
        entry = dict(source=source, id=key, name=item.get("name","未知遗物"), quantity=quantity,
                     effect=item.get("effect"), series=series, delta=delta, previous=old,
                     screen_current=current, points=after, points_exact=series in self.exact, unlocked=unlocked)
        self.entries.append(entry)
        self.log.event("relic_gain", **entry)
        amount = "" if before is None else f"；{series}{'' if series in self.exact else '至少'}{before} → {after}"
        if series in self.exact:
            next_step = next((n for n in (4, 9, 15) if n > after), None)
            if next_step:
                amount += f"（距{next_step}点还差{next_step-after}）"
        milestone = "跨档，达到 " if series in self.exact else "已确认下限达到 "
        self.log.say(f"      {source}：{entry['name']} ×{quantity}，{entry['effect'] or '效果待确认'}"
                     + amount + ("；" + milestone + "、".join(unlocked) if unlocked else ""))


STATUS_CLOSE = (560, 620, 160, 40)


class Observer:
    def __init__(self, log):
        self.log = log
        self.book = None
        self.last = ""
        self.seq = 0
        self.echo = None
        self.sync_due = False
        self.used = set()
        self.lap_id = uuid4().hex

    def page(self, page):
        if page != self.last:
            self.seq += 1
            self.last = page
            if page not in ("dlg_items", "loading", "unknown", "dlg_bought", "relic_pick"):
                self.echo = None

    def inspect_inventory(self, runner, seen):
        from . import ocr
        from .vision.hud import read_hud
        from .vision.pages import to_norm
        opened = False
        try:
            rows = ocr.read_items(to_norm(seen.img))
            button = next((box for text, box, conf in rows if conf >= .7
                           and "迷宫遗物" in clean(text) and box[0] < 220 and box[1] > 630), None)
            if button is None:
                self.log.event("relic_inventory_unread", reason="地图未读到迷宫遗物入口")
                return False
            hud = read_hud(runner.book, seen.img)
            total = hud.relics
            if runner.tap(seen, button, "续打核对迷宫遗物") != "tapped":
                return False
            opened = True
            runner.wait_leave("map", 3)
            visible = set()
            for _ in range(12):
                panel = runner.observe()
                if panel.page != "dlg_status":
                    break
                rows = ocr.read_items(to_norm(panel.img))
                title = any(conf >= .65 and "遗物" in text and y < 170 and 240 < x < 960
                            for text, (x,y,w,h), conf in rows)
                close = next((box for text, box, conf in rows if conf >= .7 and clean(text) in ("关闭","返回")
                              and box[1] > 450), STATUS_CLOSE)
                ids = set()
                if title:
                    for text, (x,y,w,h), conf in rows:
                        if conf >= .7 and 130 < y < close[1] and clean(text) in self.names:
                            ids.update(identify(text))
                new = ids - visible
                visible.update(ids)
                if not new or len(visible) >= (total if total is not None else 0) or _ == 11:
                    label = "返回地图（遗物核对完毕）" if title else "关闭遗物核对窗口"
                    if runner.tap(panel, close, label) != "changed":
                        runner.wait_leave(panel.page)
                    break
                runner.swipe(panel, (760,485), (760,270), "继续核对持有遗物", duration=.4)
                runner.pause(.4)
            prior = dict(self.book.points)
            counts = dict.fromkeys(prior, 0)
            for key in sorted(visible):
                item = catalog()["items"][key]
                if item["series"]:
                    counts[item["series"]] += item["points"]
                if not any(entry["id"] == key for entry in self.book.entries):
                    self.book.gain(("inventory",key), "续打持有", key)
            if total is not None and len(visible) == total:
                self.book.points.update(counts)
                self.book.exact.update(counts)
            else:
                for series in counts:
                    self.book.points[series] = max(prior[series], counts[series])
            self.log.event("relic_inventory", ids=sorted(visible), hud_total=total)
            self.book.report("续打补读")
            self.save()
        except Exception as exc:
            self.log.event("relic_read_error", source="续打持有", error=str(exc))
        return opened

    @property
    def names(self):
        return {clean(item["name"]) for item in catalog()["items"].values()}

    def note(self, source, img=None, **args):
        try:
            if self.book is None:
                self.book = Ledger(self.log)
                self.log.event("relic_start", catalog=catalog()["version"], lap_id=self.lap_id)
            self.record(source, img, **args)
            self.save()
        except Exception as exc:
            self.log.event("relic_read_error", source=source, error=str(exc))

    def save(self):
        folder = getattr(self.log, "dir", None)
        if isinstance(folder, Path):
            target = folder / f"relics-{self.lap_id}.json"
            tmp = target.with_suffix(".tmp")
            tmp.write_text(json.dumps(dict(lap_id=self.lap_id, entries=self.book.entries,
                                series=self.book.summary(), used=sorted(self.used)),
                                ensure_ascii=False), encoding="utf-8")
            tmp.replace(target)

    def record(self, source, img, pick=None, text=None, guild=None, series=None, reward=None):
        book = self.book
        token = (self.seq, source)
        if token in book.seen:
            return
        if source == "三选一":
            if reward is None:
                screen = read_screen(img, (98 + pick * 370, 212, 343, 303))
                book.gain(token, source, *card(screen))
            else:
                book.gain(token, source, reward["id"], reward["series"], reward["delta"], reward["current"])
            self.echo = book.entries[-1]
            return
        if source == "购买":
            ids = identify(read_screen(img, (350, 235, 580, 108)))
            if not ids:
                # 压缩回执偶尔漏字，扩大上下留白再读一次，仅接受同系列的唯一匹配。
                retry = identify(read_screen(img, (350, 225, 580, 135)))
                if len(retry) == 1 and catalog()["items"][retry[0]]["series"] == series:
                    ids = retry
            book.gain(token, source, ids[0] if len(ids) == 1 else None, series=series)
            self.echo = book.entries[-1]
            return
        book.seen.add(token)
        if source in ("续打", "结算"):
            if source == "续打":
                book.exact.clear()
                self.sync_due = True
            book.report(source)
            return
        if text is None:
            text = read_screen(img, (335, 94, 612, 462))
        ids = identify(text)
        if source == "出发奖励":
            fixed, extra = catalog()["guilds"].get(guild, (None, None))
            if fixed and fixed not in ids and not any(i.startswith("40") for i in ids):
                ids.append(fixed)
            if extra and extra not in ids:
                book.exact.discard(catalog()["items"][extra]["series"])
        if source == "遗物效果":
            match = re.search(r"凭借(.+?)的效果(.*)",clean(text))
            for key in identify(match[1]) if match else []:
                self.log.event("relic_trigger", id=key, text=text)
                if key.startswith("50") and not any(e["id"] == key for e in book.entries):
                    book.gain((token,key,"trigger"), "已确认持有", key)
                if key == "50002":
                    self.used.add(key)
            ids = identify(match[2]) if match else []
            if match and not ids and "以下道具" in match[2] and "50005" in identify(match[1]):
                book.gain((token,"unknown"), source)
        for key in ids:
            if source == "获得道具" and self.echo:
                if key == self.echo["id"]:
                    continue
                if self.echo["id"] is None and len(ids) == 1:
                    item = catalog()["items"][key]
                    if self.echo["series"] in (None, item["series"]):
                        series = item["series"]
                        before = book.points.get(series)
                        if self.echo["delta"] is None and item["series"]:
                            book.points[series] += item["points"]
                            self.echo.update(points=book.points[series], unlocked=[
                                effect for threshold, effect in catalog()["tiers"][series].items()
                                if before < int(threshold) <= book.points[series]
                            ])
                        self.echo.update(id=key,name=item["name"],effect=item["effect"],
                                         delta=item["points"],series=item["series"])
                        self.log.event("relic_identified", **self.echo)
                        prefix = "" if series in book.exact else "至少 "
                        change = (f"。{series} {prefix}{before} → {prefix}{book.points[series]} 点"
                                  if before is not None else "")
                        milestone = "跨档，达到" if series in book.exact else "已确认下限达到"
                        unlocked = self.echo["unlocked"]
                        steps = f"。{milestone} {'、'.join(unlocked)}" if unlocked and before != book.points.get(series) else ""
                        self.log.say(f"      获得道具补认。{item['name']}，{item['effect']}，确认增加 {item['points']} 点"
                                     f"{change}{steps}。")
                        continue
            name = catalog()["items"][key]["name"]
            amount = re.search(re.escape(normalized_name(name)) + r"[×xX*](\d{1,2})(?!\d)", normalized_name(text))
            book.gain((token,key), source, key, quantity=int(amount[1]) if amount else 1)
        if source == "出发奖励":
            book.report(source)
