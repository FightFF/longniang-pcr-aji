"""Account-wide elemental and master skill enhancements."""

import json
from collections import defaultdict
from functools import lru_cache

from . import config
from .paths import PROJECT_ROOT


ELEMENTS = {"fire": "火", "water": "水", "wind": "风", "light": "光", "dark": "暗"}
PERCENT_STATS = ("hp", "atk", "matk", "pdef", "mdef", "crit", "mcrit")


@lru_cache(maxsize=1)
def _data():
    path = PROJECT_ROOT / "data" / "knight_growth.json"
    return json.loads(path.read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def element_layout():
    """CN node IDs are one-based, in page, row and left-to-right order."""
    layout = {}
    for page, (_, rows) in enumerate(_data()["element_tree"], 1):
        for row, line in enumerate(rows, 1):
            for lane, limit in enumerate(line):
                if limit:
                    layout[page, row, lane] = len(layout) + 1, limit
    return layout


def node_levels(scan):
    """Validate a sparse tree, including split, join and page prerequisites."""
    raw = scan.get("talent_skill_node_levels")
    if not isinstance(raw, dict):
        return None
    levels = {}
    for key, rank in raw.items():
        if not str(key).isascii() or not str(key).isdecimal() or type(rank) is not int:
            raise ValueError("属性技能编号或等级无效")
        node = int(key)
        if node in levels or not 1 <= node <= len(element_layout()):
            raise ValueError("属性技能编号重复或越界")
        levels[node] = rank
    completed = 0
    previous = [True] * 3
    tree = _data()["element_tree"]
    for (page, row, lane), (node, limit) in element_layout().items():
        rank = levels.get(node, 0)
        if not 0 <= rank <= limit:
            raise ValueError(f"属性技能节点 {node} 等级越界")
        # A centre-only row is the root or a three-way merge.
        join = tree[page-1][1][row-1][0] == 0
        if rank and not (all(previous) if join else previous[lane]):
            raise ValueError(f"属性技能节点 {node} 缺少满级前置")
        previous[lane] = rank == limit
        if join:
            previous = [rank == limit] * 3
        completed += rank == limit
    if scan.get("element_nodes", completed) != completed:
        raise ValueError("已满级的属性技能节点数与任务进度冲突")
    return {k: v for k, v in levels.items() if v}


@lru_cache(maxsize=1)
def limits():
    data = _data()
    rows = [0] * (max(page for page, *_ in data["element_skills"]) + 1)
    for page, row, *_ in data["element_skills"]:
        rows[page] = max(rows[page], row)
    return {"element_level": len(data["element_attack"]) - 1,
            "page_rows": rows, "master_nodes": max(row[0] for row in data["master_skills"])}


def profile(value, *, strict=False):
    if not isinstance(value, dict):
        if strict:
            raise ValueError("公主骑士强化设置不正确。")
        value = {}
    cap = limits()

    def bounded(source, key, maximum):
        n = source.get(key, 0)
        if type(n) is int and 0 <= n <= maximum:
            return n
        if strict:
            raise ValueError(f"公主骑士强化数值须为 0 至 {maximum} 的整数。")
        return 0

    elements = value.get("levels", {})
    if not isinstance(elements, dict):
        if strict:
            raise ValueError("属性等级设置不正确。")
        elements = {}
    page = bounded(value, "skill_page", len(cap["page_rows"]) - 1)
    return {
        "levels": {attr: bounded(elements, attr, cap["element_level"]) for attr in ELEMENTS},
        "skill_page": page,
        "skill_row": bounded(value, "skill_row", cap["page_rows"][page]),
        "master_nodes": bounded(value, "master_nodes", cap["master_nodes"]),
        "alpha_tree_full": value.get("alpha_tree_full") is True,
    }


@lru_cache(maxsize=1)
def settings():
    value = profile(config.load().get("knight"))
    active = (any(value["levels"].values()) or value["master_nodes"] or value["skill_page"]
              or value["alpha_tree_full"])
    return value if active else {}


@lru_cache(maxsize=1)
def manual_update_times():
    saved = config.load()
    return saved.get("knight_manual_at", 0), saved.get("mastery_manual_at", {})


@lru_cache(maxsize=4)
def _read_scan(path, modified):
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def observed_settings(path):
    """Use confirmed scan fields and keep configured values for unread fields."""
    configured = profile(settings())
    try:
        scan = _read_scan(path, path.stat().st_mtime_ns)
    except OSError:
        return settings(), {}
    scanned = scan.get("scanned_at", 0)
    if type(scanned) not in (int, float):
        return settings(), {}
    alpha_default = scan.get("alpha_tree_full") is True
    if alpha_default:
        configured["alpha_tree_full"] = True
    knight_manual, mastery_manual = manual_update_times()
    slots = scan.get("mastery_slots")
    if not isinstance(slots, dict):
        slots = {}
    if isinstance(mastery_manual, dict):
        slots = {role: cards for role, cards in slots.items()
                 if type(mastery_manual.get(role)) not in (int, float) or mastery_manual[role] < scanned}
    if type(knight_manual) in (int, float) and knight_manual > 0 and knight_manual >= scanned:
        return (configured if alpha_default else settings()), slots
    cap = limits()
    levels = scan.get("levels")
    if isinstance(levels, dict):
        configured["levels"].update({key: value for key, value in levels.items()
                                     if key in ELEMENTS and type(value) is int
                                     and 0 <= value <= cap["element_level"]})
    master = scan.get("master_nodes")
    if type(master) is int and 0 <= master <= cap["master_nodes"]:
        configured["master_nodes"] = master
    try:
        ranks = node_levels(scan)
    except ValueError:
        ranks = None
    if ranks is not None:
        configured["talent_skill_node_levels"] = ranks
        configured.update(skill_page=0, skill_row=0)
    page, row = max((p, r) for p, r, *_ in _data()["element_skills"])
    measured = scan.get("element_skill_progress")
    legacy = scan.get("element_merge_estimate")
    full = (isinstance(measured, dict) and measured.get("page") == page and measured.get("page_complete")
            or isinstance(legacy, dict) and (legacy.get("page"), legacy.get("row")) == (page, row))
    if scan.get("element_nodes") == len(_data()["element_skills"]) and full:
        configured.update(skill_page=page, skill_row=row)
    return configured, slots


def bonuses(value):
    if not value:
        return {}
    p = profile(value)
    ranks = value.get("talent_skill_node_levels") if isinstance(value, dict) else None
    return _bonuses(tuple(p["levels"].values()), p["skill_page"], p["skill_row"], p["master_nodes"],
                    tuple(sorted(ranks.items())) if ranks is not None else None)


@lru_cache(maxsize=32)
def _bonuses(levels, page, row, master_nodes, ranks=None):
    data = _data()
    if ranks is None:
        effects = [(stat, targets, amount) for p, r, stat, targets, amount in data["element_skills"]
                   if (p, r) <= (page, row)]
    else:
        # CN per-rank effects are linear and the catalog stores the final value.
        active = {int(node): level for node, level in ranks}
        effects = [(stat, targets, amount * active[node] // limit)
                   for (node, limit), (_, _, stat, targets, amount) in
                   zip(element_layout().values(), data["element_skills"], strict=True) if node in active]
    effects.extend((stat, targets, amount) for node, stat, targets, amount in data["master_skills"]
                   if node <= master_nodes)
    result = {}
    for idx, (attr, level) in enumerate(zip(ELEMENTS, levels), 1):
        totals = defaultdict(int)
        for stat, targets, amount in effects:
            if idx in targets:
                totals[stat] += amount
        totals["flat_attack"] = data["element_attack"][level]
        result[attr] = dict(totals)
    return result
