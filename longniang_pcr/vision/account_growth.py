"""Read-only OCR for the private account-growth scan (1280 px reference width)."""
import base64
import re
import unicodedata
from functools import lru_cache
from itertools import product

import cv2
import numpy as np

from .. import knight, ocr, unique_equipment as unique_data
from ..paths import PROJECT_ROOT

ROLE_KEYS = ("attack", "break", "buff", "debuff", "support", "heal", "tank", "jam")
ELEMENT_LANES = ("left", "middle", "right")
TREE_KNOB_TOP = 205.5
TREE_ROW_GAP = 150
TREE_TOP_COUNTER = 292
TREE_SCROLL_SCALE = 16
ELEMENT_TARGETS = set(range(10, 211, 10)) | {222,250,275,300,325,350,375,400,430,500,550,600,638}
MASTER_TARGETS = {5,10,15,20,25,33,40,50,60,66,80,90,96,110,126}
MISSION_CAPS = {"element_nodes": max(ELEMENT_TARGETS), "master_nodes": max(MASTER_TARGETS)}
MISSION_BOX = (432, 80, 502, 396)
TITLE_TEMPLATES = {
    "强化任务": ("growth_mission_title.png", (74, 10, 158, 65)),
    "公主骑士强化": ("growth_knight_title.png", (60, 0, 295, 78)),
}


def clean(text):
    return "".join(unicodedata.normalize("NFKC", text).split())


@lru_cache(maxsize=2)
def _title_template(filename):
    path = PROJECT_ROOT / "data" / filename
    return cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv2.IMREAD_GRAYSCALE) if path.exists() else None


def page_title(img, expected, *, allow_ocr=True):
    filename, search = TITLE_TEMPLATES[expected]
    template = _title_template(filename)
    if template is not None:
        width = img.shape[1]
        norm = cv2.resize(img, (1280, round(img.shape[0]*1280/width)), interpolation=cv2.INTER_AREA)
        region = cv2.cvtColor(ocr.cut(norm, search), cv2.COLOR_BGR2GRAY)
        if min(region.shape[0]-template.shape[0],region.shape[1]-template.shape[1]) >= 0:
            score = cv2.matchTemplate(region, template, cv2.TM_CCOEFF_NORMED).max()
            if score >= .82:
                return True
    if not allow_ocr:
        return False
    box = (82, 22, 150, 42) if expected == "强化任务" else (0, 8, 353, 65)
    if any(expected in clean(text) for _, text in ocr.label_reads(img, box, ink="dark")):
        return True
    labels = ocr.read_texts(ocr.cut(img, (72, 12, 185, 57) if expected == "强化任务" else box))
    return expected in clean("".join(labels))


def number(img, box, pattern, ink=None):
    for _, text in ocr.label_reads(img, box, ink=ink):
        match = re.fullmatch(pattern, clean(text))
        if match:
            return int(match[1])
    return None


def element_levels(img):
    values = {}
    attack = knight._data()["element_attack"]
    for i, attr in enumerate(knight.ELEMENTS):
        x = round(398 + 171 * i)
        row = (x + 9, 250, 148, 32)
        level = number(img, row, r"(\d{1,4})/1000")
        if level is not None and level < len(attack):
            values[attr] = level
    return values


def element_page(img):
    for _, text in ocr.label_reads(img, (426, 568, 96, 53), ink=None):
        if match := re.fullmatch(r"([1-9]\d?)/([1-9]\d?)", clean(text)):
            page, total = map(int, match.groups())
            if page <= total:
                return {"page": page, "total": total}
    return None


def visible_skill_levels(img):
    """Read the counters on a piece of the tree, independent of notification dots."""
    levels = []
    for text, (x,y,w,h), confidence in ocr.read_items(img):
        match = re.fullmatch(r"([0-5])/([1-5])", clean(text))
        if confidence >= .65 and match:
            level, maximum = map(int, match.groups())
            if level <= maximum:
                levels.append({"level":level,"max":maximum,"center":[x+w//2,y+h//2]})
    return levels


def mission_progress(items):
    """Associate progress fractions with the description/category above the same row."""
    result = {}
    titles = []
    counts = []
    for text, (x, y, w, h), confidence in items:
        text = clean(text)
        if confidence < 0.50:
            continue
        if match := re.fullmatch(r"(\d{1,4})/(\d{1,4})", text):
            if 105 < x < 275:
                counts.append((y, *map(int,match.groups())))
        elif "个节点" in text or "属性技" in text or "大师" in text:
            titles.append((y, text))
    for y, done, target in counts:
        if done > target:
            continue
        nearby = [title for top, title in titles if 22 <= y-top <= 65]
        targets = [int(value) for title in nearby if (match := re.search(r"(\d+)个节点", title))
                   for value in match.groups()]
        if targets and target not in targets:
            continue
        if not targets and not any("属性技" in title or "大师" in title for title in nearby):
            continue
        keys = []
        if target in ELEMENT_TARGETS:
            keys.append("element_nodes")
        if target in MASTER_TARGETS:
            keys.append("master_nodes")
        for title, key in (("属性技","element_nodes"),("大师","master_nodes")):
            if key in keys and any(title in s for s in nearby):
                keys = [key]
                break
        if len(keys) == 1:
            key = keys[0]
            # A completed earlier tier is only a lower bound. A pending tier
            # (or the last tier completed) reports the actual current count.
            exact = done < target or target == MISSION_CAPS[key]
            result[key] = max(result.get(key, (False, 0)), (exact, done))
    return result


def read_missions(norm):
    roi = ocr.cut(norm, MISSION_BOX)
    return mission_progress(ocr.read_items(roi))


def mission_scroll_thumb(norm):
    band = norm[88:477, 1233:1248].astype(np.int16)
    b, g, r = np.moveaxis(band, -1, 0)
    blue = (b > 170) & (b - r > 84) & (g - r > 32)
    ys, xs = np.where(blue)
    if len(ys) >= 30 and np.ptp(ys) < 125:
        return 1233 + float(np.median(xs)), 88 + int(ys.min()), 88 + int(ys.max())
    return None


def element_stage(count):
    """Locate the interval gated by the last fully enhanced merge."""
    remaining = count
    for page, (merges, rows) in enumerate(knight._data()["element_tree"], 1):
        start = 0
        for merge, end in enumerate(merges):
            lanes = [[(row, rows[row - 1][lane]) for row in range(start + 1, end)
                      if rows[row - 1][lane]] for lane in range(3)]
            size = sum(map(len, lanes))
            if 0 <= remaining <= size:
                return page, merge, remaining, lanes
            remaining -= size + 1  # the three branches and their next merge
            start = end
        if remaining == 0 and page == len(knight._data()["element_tree"]):
            return page, len(merges), 0, [[], [], []]
    return None


def element_progress(stage, ranks):
    """Resolve each lane only when all layouts consistent with the evidence agree."""
    page, merge, count, lanes = stage
    limits = []
    for lane, nodes in enumerate(lanes):
        lower, upper = 0, len(nodes)
        if page == 1 and merge == 0:
            # The very first centre node gates all three branches.
            if count == 0:
                upper = 0
            elif lane == 1:
                lower = 1
        for position, (row, maximum) in enumerate(nodes, 1):
            level = ranks.get((row, lane))
            if level is None:
                continue
            if level == maximum:
                lower = max(lower, position)
            else:
                upper = min(upper, position - 1)
                if level > 0:
                    lower = max(lower, position - 1)
        limits.append(range(lower, upper + 1))
    options = [lengths for lengths in product(*limits) if sum(lengths) == count]
    if not options:
        return None, []
    branches, targets = {}, []
    for lane, (key, nodes, possible) in enumerate(zip(ELEMENT_LANES, lanes, zip(*options))):
        lo, hi = min(possible), max(possible)
        branches[key] = {"completed": lo if lo == hi else None}
        if lo < hi:
            targets.append(nodes[(lo + hi) // 2][0])
        elif lo < len(nodes):
            row, maximum = nodes[lo]
            level = ranks.get((row, lane))
            if level:
                branches[key]["in_progress"] = {"node": lo + 1, "level": level, "max": maximum}
            elif level is None and maximum > 1 and not (page == 1 and merge == count == 0 and lane != 1):
                targets.append(row)
    progress = {"page": page, "merge": merge, "page_complete": not any(lanes), "branches": branches}
    if any(lanes) and count == sum(map(len, lanes)):
        row = knight._data()["element_tree"][page-1][0][merge]
        level = ranks.get((row, 1))
        maximum = knight.element_layout()[page, row, 1][1]
        if level is None:
            targets.append(row)
        elif level >= maximum:
            return None, []
        elif level:
            progress["merge_in_progress"] = {"level": level, "max": maximum}
    progress["verified"] = not targets
    return progress, targets


def element_node_levels(stage, progress):
    """Expand only resolved lanes. Earlier pages and completed merges are prerequisites."""
    if not progress or not progress.get("verified"):
        return None
    page, merge, count, lanes = stage
    merges = knight._data()["element_tree"][page-1][0]
    through = merges[merge-1] if merge else 0
    layout = knight.element_layout()
    result = {node: limit for (p, row, lane), (node, limit) in layout.items()
              if (p, row) <= (page, through)}
    completed = len(result) + count
    for lane, nodes in enumerate(lanes):
        branch = progress["branches"][ELEMENT_LANES[lane]]
        for row, limit in nodes[:branch["completed"]]:
            result[layout[page, row, lane][0]] = limit
        if partial := branch.get("in_progress"):
            row = nodes[branch["completed"]][0]
            result[layout[page, row, lane][0]] = partial["level"]
    if partial := progress.get("merge_in_progress"):
        result[layout[page, merges[merge], 1][0]] = partial["level"]
    return knight.node_levels(dict(talent_skill_node_levels=result, element_nodes=completed))


def element_scroll_knob(norm):
    band = norm[177:605, 1189:1242]
    white = np.flatnonzero((band.min(axis=2) > 228).mean(axis=1) > .55)
    if 19 <= white.size <= 32 and white[-1] - white[0] <= 32:
        return 177 + (int(white[0]) + int(white[-1])) / 2
    return None


def element_scroll_target(row, knob):
    # Keep all three counters above the buttons in the lower-right corner.
    ideal = TREE_KNOB_TOP + ((40 - row) * TREE_ROW_GAP + TREE_TOP_COUNTER - 330) / TREE_SCROLL_SCALE
    if abs(knob - ideal) < 2:
        ideal += 4  # a second view shifts a clipped or misread counter
    return min(588, max(TREE_KNOB_TOP, ideal))


def element_tree_ranks(norm, page, knob):
    rows = knight._data()["element_tree"][page - 1][1]
    offset = (knob - TREE_KNOB_TOP) * TREE_SCROLL_SCALE
    measured = {}
    for node in visible_skill_levels(norm[152:615, 535:1055]):
        x, y = node["center"]
        lane = round((x + 535 - 582) / 217)
        relative = (y + 152 - TREE_TOP_COUNTER + offset) / TREE_ROW_GAP
        row = 40 - round(relative)
        if not (0 <= lane < 3 and abs(x + 535 - (582 + 217 * lane)) < 19
                and 1 <= row <= len(rows) and abs(relative - round(relative)) < .23):
            continue
        if rows[row - 1][lane] == node["max"]:
            measured[row, lane] = node["level"]
    return measured


def active_tab(norm, ranges, y):
    marks = []
    for i, (x0, x1) in enumerate(ranges):
        band = norm[y:y+6, x0:x1].astype(np.int16)
        b, g, r = np.moveaxis(band, -1, 0)
        if ((b > 125) & (b-r > 55) & (g-r > 15)).mean() > .55:
            marks.append(i)
    return marks[0] if len(marks) == 1 else None


def mastery_slots(img, norm):
    """Return the individual mastery cards in reading order."""
    out = {}
    for slot, (x,y) in enumerate(((454,286),(599,286),(454,419),(599,419)),1):
        level = number(img, (x+7,y-3,51,25), r"(?:[Ll][Vv])?(\d{1,2})")
        stars = []
        for offset in (46,58,70,82,94):
            bottom = y + 92
            band = norm[bottom-5:bottom,x+offset-2:x+offset+3].astype(np.int16)
            b,g,r = np.moveaxis(band,-1,0)
            stars.append(bool(((r > 170) & (g > 108) & (r-b > 72)).mean() > .45))
        if level is not None and 1 <= level <= 5 and stars == sorted(stars,reverse=True):
            out[str(slot)] = {"level": level, "stars": sum(stars)}
    return out


def character_star(img):
    patch = ocr.cut(img, (63,591,15,15))
    # The badge can be replaced by other icons before the second roster frame.
    b,g,r = np.moveaxis(patch.astype(np.int16),-1,0)
    gold = (r > 175) & (g > 120) & (r-b > 65)
    pink = (r > 190) & (b > 125) & (r-g > 45) & (b-g > 22)
    if (gold | pink).mean() < .12:
        return None
    large = cv2.resize(patch,None,fx=5,fy=5,interpolation=cv2.INTER_CUBIC)
    value = clean(ocr.read_line(large))
    if value == "6" and pink[:5].mean() >= .13:
        return 6
    if value in ("1","2","3","4","5") and gold[6:].mean() >= .30:
        return int(value)
    return None


_UNIQUE_LEVEL = r"(?:等级|等級|[Ll][Vv]\.?)([1-9]\d{0,2})"
_UNIQUE_MAX = re.compile(r"(?:等级|等級|LV\.?)?MAX", re.I)
_UNIQUE_STAR = r"(?:[★☆](\d)|(\d)[星★☆])"


def _first_level(img, x, y, *, unreleased=False):
    # 两种宽度都先试单行识别，避免窄框截字就启动整套检测。
    reads = [ocr.label_reads(img, box, ink=None) for box in
             ((x-25, y+27, 75, 25), (x-47, y+28, 95, 24))]
    for _ in range(2):
        for reader in reads:
            item = next(reader, None)
            if not item:
                continue
            label = clean(item[1])
            if _UNIQUE_MAX.fullmatch(label):
                return unique_data.FIRST_LEVEL_CAP
            if match := re.fullmatch(_UNIQUE_LEVEL, label):
                return int(match[1])
        # 未开放且没有匹配专武图标时，直接交给右侧面板确认。
        if unreleased:
            break
    return None


@lru_cache(maxsize=384)
def _unique_art(encoded):
    rgb = np.frombuffer(base64.b64decode(encoded), np.uint8).reshape((32, 32, 3))
    return rgb[:, :, ::-1].copy()


def _unique_chroma(patch):
    # Unequipped artwork keeps a blue-gray tint. Ignore uniform tint and the
    # orange plus or notification badge painted over the bottom of the icon.
    core = patch[:len(patch)//2, 8:-8].astype(np.float32)
    return float((core[:, :, (0, 2)] - core[:, :, 1:2]).std(axis=(0, 1)).max())


def _unique_icon(norm, x, encoded, *, y_range=(83, 288), sizes=(96, 100, 104)):
    """Match artwork in its expected column, including the game's monochrome variant."""
    art = _unique_art(encoded)
    top_edge, bottom_edge = y_range
    region = norm[top_edge:bottom_edge, x-57:x+57]
    gray = cv2.cvtColor(region, cv2.COLOR_BGR2GRAY)
    best = None
    for size in sizes:
        pad = round(size * .20)
        # Skip the frame, status overlay at bottom right, and selection corners.
        sample = cv2.resize(art, (size, size), interpolation=cv2.INTER_LINEAR)[pad:-pad, pad:-pad]
        template = cv2.cvtColor(sample[:2*len(sample)//3], cv2.COLOR_BGR2GRAY)
        _, score, _, (left, top) = cv2.minMaxLoc(cv2.matchTemplate(gray, template, cv2.TM_CCOEFF_NORMED))
        if score < .73 or top + len(sample) > len(region) or (best and score <= best[0]):
            continue
        patch = region[top:top+len(sample), left:left+sample.shape[1]]
        center = (x - 57 + left + sample.shape[1] // 2, top_edge + top + len(sample) // 2)
        actual = _unique_chroma(patch)
        reference = _unique_chroma(sample)
        equipped = False if actual <= 10.5 and reference >= 14 and actual < reference * .50 else None
        if actual >= max(12, reference * .60):
            equipped = True
        best = score, center, patch, equipped
    return best


def _unique_icon_fp(patch):
    rgb = cv2.resize(patch, (16, 16), interpolation=cv2.INTER_AREA)[:, :, ::-1]
    return base64.b64encode(rgb.tobytes()).decode("ascii")


def _unique_stars(norm, center):
    x, y = center
    counts = set()
    for dy in (0, -2, 2):
        stars = []
        for offset in (-37, -25, -13, -1, 11):
            patch = norm[y+34+dy:y+41+dy, x+offset-2:x+offset+3]
            b, g, r = np.moveaxis(patch.astype(np.int16), -1, 0)
            gold = (r > 171) & (g > 119) & (r-b > 68)
            gray = (b >= 151) & (b <= 216) & (g >= 120) & (g <= 184) & (r >= 103) & (r <= 166)
            gray &= (b-r > 24) & (b-r < 67) & (g-r > 5) & (g-r < 36)
            if gold.mean() >= .63:
                stars.append(1)
            elif gray.mean() >= .60:
                stars.append(0)
        if len(stars) == 5 and stars == sorted(stars, reverse=True):
            counts.add(sum(stars))
    return counts.pop() if len(counts) == 1 else None


def unique_equipment_slots(img, norm, uid=None, released=None):
    """Read slots above the character and use the panel only when its slot is known."""
    released = released or {}
    catalog = unique_data.catalog()
    refs = catalog["units"].get(str(uid), {})
    placeholder = catalog.get("placeholder", {}).get("fingerprint")
    matches = {}
    for slot, centers in (("1", (232, 332)), ("2", (432,))):
        _, encoded = refs.get(slot, (None, None))
        if encoded:
            choices = [_unique_icon(norm, x, encoded) for x in centers]
            matches[slot] = max((hit for hit in choices if hit), default=None, key=lambda hit: hit[0])

    def border(x):
        edge = norm[123:170, x-4:x+5].max(axis=2)
        return (edge < 155).mean(axis=0).max() >= .7

    first, second = matches.get("1"), matches.get("2")
    if first and second and abs(first[1][1] - second[1][1]) > 12:
        matches.pop("2")
        second = None
    dual = bool(second or (first and first[1][0] < 280) or all(border(x) for x in (182, 281, 382, 481)))
    centers = {"1": (232 if dual else 332, 151), "2": (432, 151)}
    slots = {}
    for slot in ("1", "2") if dual else ("1",):
        match = matches.get(slot)
        x, y = match[1] if match else centers[slot]
        if not match and released.get(slot) is False and placeholder:
            empty = _unique_icon(norm, x, placeholder)
            if empty and empty[0] >= .83:
                slots[slot] = {"released": False, "icon_fps": {"unreleased": _unique_icon_fp(empty[2])}}
                continue
        if match:
            equipped = match[3]
            slots[slot] = {"released": True, "equipped": equipped}
            if equipped is not None:
                state = "equipped" if equipped else "unequipped"
                slots[slot]["icon_fps"] = {state: _unique_icon_fp(match[2])}
            if equipped is False:
                continue
        if slot == "1" and (match or (dual or all(border(z) for z in (282, 381)))):
            level = _first_level(img, x, y, unreleased=not match and released.get(slot) is False)
            if level:
                slots.setdefault(slot, {}).update(released=True, equipped=True, level=level)
        elif slot == "2" and (stars := _unique_stars(norm, (x, y))) is not None and (stars or match):
            slots.setdefault(slot, {}).update(released=True, equipped=True, stars=stars)

    need_panel = [(slot, key) for slot, key in (("1", "level"), ("2", "stars")) if slot == "1" or dual]
    if all(slots.get(slot, {}).get("released") is False or slots.get(slot, {}).get("equipped") is False
           or key in slots.get(slot, {}) for slot, key in need_panel):
        return slots

    items = ocr.read_items(ocr.cut(img, (640, 130, 585, 540)))
    labels = [clean(label) for label, _, confidence in items if confidence >= .55]
    headings = {match[1] for label in labels if (match := re.fullmatch(r"(?:角色)?专用装备([12])", label))}
    selected = next(iter(headings)) if len(headings) == 1 else None
    if not selected and dual:
        details = []
        for slot, (_, encoded) in refs.items():
            if encoded and (hit := _unique_icon(norm, 933, encoded, y_range=(190, 370), sizes=(126, 130, 134))):
                details.append((hit[0], slot))
        details.sort(reverse=True)
        if details and details[0][0] >= .80 and (len(details) == 1 or details[0][0] - details[1][0] >= .08):
            selected = details[0][1]
    if not selected and not dual and released.get("2") is not True:
        selected = "1"
    if not selected:
        return slots
    record = slots.setdefault(selected, {})
    if released.get(selected) is not False and any(
        re.fullmatch(r"(?:尚未装备|未装备|装备|装備する)", label) for label in labels
    ):
        record.update(released=True, equipped=False)
        record.pop("stars", None)
        record.pop("level", None)
        if record.get("icon_fps", {}).get("equipped"):
            patch = matches[selected][2]
            record["icon_fps"] = {"unequipped": _unique_icon_fp(patch)}
    elif any(re.search(r"(?:未开放|未实装|尚未追加|未解放|之后登场)", label)
             and "专用装备" in label for label in labels) and record.get("released") is not True:
        record.update(released=False)
        x, y = centers[selected]
        if all(border(edge) for edge in (x - 50, x + 49)):
            record["icon_fps"] = {"unreleased": _unique_icon_fp(norm[y-30:y+30, x-30:x+30])}
    elif selected == "1" and record.get("equipped") is not False:
        levels = {int(match[1]) for label in labels if (match := re.fullmatch(_UNIQUE_LEVEL, label))}
        caps = {int(match[1]) for label in labels if (match := re.search(r"上限(\d{1,3})$", label))}
        # 面板还可能显示其他 MAX，只有明确的等级标签才算一专满级。
        if not levels and len(caps) <= 1 and any(
            _UNIQUE_MAX.fullmatch(label) and label.upper() != "MAX" for label in labels
        ):
            levels.add(next(iter(caps), unique_data.FIRST_LEVEL_CAP))
        if len(levels) == 1 and (not caps or next(iter(levels)) <= min(caps)):
            record.update(released=True, equipped=True, level=levels.pop())
            if len(caps) == 1:
                record["cap"] = caps.pop()
    elif selected == "2" and record.get("equipped") is True:
        stars = {int(match[1] or match[2]) for label in labels if (match := re.fullmatch(_UNIQUE_STAR, label))}
        if len(stars) == 1 and next(iter(stars)) <= 5:
            record["stars"] = stars.pop()
    return slots


def _confirm_panel(roi, fields):
    # 仅在数字达到最大位数时复核旧框，避免窄框漏掉新增的首位或末位。
    if len(fields) != 2:
        return False
    for (x, y, w, h), expected in fields:
        patch = roi[max(0, y-2):y+h+2, max(0, x-2):x+w+2]
        if clean(ocr.read_line(ocr._tall_enough(patch))) != expected:
            return False
    return True


def character_panel(img, cache=None, stats=None):
    roi = ocr.cut(img, (153,505,426,116))
    # 只比较本轮完整识别过的两组标签和数值，角色名、战力和立绘不参与。
    if cache is not None:
        for shape, patches, values, fields in cache:
            if shape == roi.shape and all(np.array_equal(roi[ys, xs], pixels)
                                          for ys, xs, pixels in patches):
                if stats is not None:
                    stats["panel_read"] = "pixels"
                return values.copy()
        if cache:
            shape, _, values, fields = cache[0]
            if shape == roi.shape and _confirm_panel(roi, fields):
                if stats is not None:
                    stats["panel_read"] = "line"
                return values.copy()
    if stats is not None:
        stats["panel_read"] = "full"
    items = ocr.read_items(roi)
    panel = {}
    boxes = []
    fields = []
    for label, box, conf in items:
        x0, y, _, h = box
        if conf < .55:
            continue
        label = clean(label)
        if match := re.fullmatch(r"品级(\d{1,2})",label):
            panel["rank"] = int(match[1])
            boxes.append(box)
            fields.append((box, label))
        elif label in ("品级", "等级"):
            rank = label == "品级"
            nearby = [(int(text), rect) for text, rect, score in items
                      if score >= .55 and rect[0] > (x0+15 if rank else 130)
                      and re.fullmatch(r"[0-9]{1,2}" if rank else r"[0-9]{1,3}", text)
                      and abs((rect[1]+rect[3]/2)-(y+h/2)) < 10]
            if len(nearby) == 1 and (rank or nearby[0][0] > 0):
                panel["rank" if rank else "level"] = nearby[0][0]
                boxes.extend((box, nearby[0][1]))
                fields.append((nearby[0][1], str(nearby[0][0])))
    if cache is not None and len(panel) == 2:
        patches = []
        for x, y, w, h in boxes:
            if w <= 0 or h <= 0 or x < 0 or y < 0 or x+w > roi.shape[1] or y+h > roi.shape[0]:
                return panel
            # 数字左右多留一位，避免 37 和 374 等前缀相同的数值误命中。
            ys, xs = slice(max(0, y-2), y+h+2), slice(max(0, x-h), x+w+h)
            patches.append((ys, xs, roi[ys, xs].copy()))
        if not (10 <= panel["rank"] <= 99 and 100 <= panel["level"] <= 999):
            fields = []
        cache.insert(0, (roi.shape, patches, panel.copy(), fields))
        del cache[8:]
    return panel
