"""Account-wide elemental and master skill enhancements."""

import json
from collections import defaultdict
from functools import lru_cache

from . import config
from .engine_data import ENGINE_DATA


ELEMENTS = {"fire": "火", "water": "水", "wind": "风", "light": "光", "dark": "暗"}
PERCENT_STATS = ("hp", "atk", "matk", "pdef", "mdef", "crit", "mcrit")


@lru_cache(maxsize=1)
def _data():
    path = ENGINE_DATA / "knight_growth.json"
    return json.loads(path.read_text(encoding="utf-8"))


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
    return merge_settings(scan, configured)


def merge_settings(scan, configured):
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
    # A partial tree can have points scattered across the page. Only replace
    # the configured page when the scan proves all available nodes are complete.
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
    return _bonuses(tuple(p["levels"].values()), p["skill_page"], p["skill_row"], p["master_nodes"])


@lru_cache(maxsize=32)
def _bonuses(levels, page, row, master_nodes):
    data = _data()
    effects = [(stat, targets, amount) for p, r, stat, targets, amount in data["element_skills"]
               if (p, r) <= (page, row)]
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
