"""国服专武开放名单与账号装备记录。"""

import json
from functools import lru_cache

from .paths import PROJECT_ROOT

SLOTS = ("1", "2")
# 国服一专满级标记 MAX 对应的等级，随国服上限调整。
FIRST_LEVEL_CAP = 370


@lru_cache(maxsize=1)
def catalog():
    path = PROJECT_ROOT / "data" / "unique_equipment_icons.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {"units": {}}


def availability(uid, published):
    release = catalog()["units"].get(str(uid))
    result = {}
    for slot in SLOTS:
        wiki = published.get("ue" + slot)
        result[slot] = True if wiki is True else (slot in release if release is not None else wiki)
    if result["2"] is True:
        result["1"] = True
    return result


def loadout(previous, released, observed):
    """Merge a scan with earlier evidence without turning an unknown into unequipped."""
    result = {}
    for slot in SLOTS:
        old = previous.get(slot) or {}
        new = observed.get(slot) or {}
        available = released.get(slot)
        if new.get("released") is True or (available is None and old.get("released") is True):
            available = True
        elif available is None:
            available = new.get("released", old.get("released"))

        evidence = new if new.get("equipped") is not None else old
        equipped = evidence.get("equipped")
        if equipped is not None and available is not False:
            available = True
        else:
            equipped = None
        record = {"slot": int(slot), "released": available, "equipped": equipped}
        used_previous = equipped is not None and evidence is old
        if equipped is True:
            level_key = "level" if slot == "1" else "stars"
            level = evidence.get(level_key, evidence.get("level"))
            if level is None and old.get("equipped") is True:
                level = old.get(level_key, old.get("level"))
                used_previous = used_previous or level is not None
            if type(level) is int and (1 <= level <= 999 if slot == "1" else 0 <= level <= 5):
                record[level_key] = level
            if slot == "1" and type(evidence.get("cap")) is int:
                record["cap"] = evidence["cap"]
        if fps := {**old.get("icon_fps", {}), **new.get("icon_fps", {})}:
            record["icon_fps"] = fps
        if used_previous:
            record["from_previous_scan"] = True
        result[slot] = record

    first, second = (result[slot] for slot in SLOTS)
    if second["released"] is True:
        first["released"] = True
    elif first["released"] is False:
        second["released"] = False
    if second["equipped"] is True:
        if first["equipped"] is False:
            # Contradictory screen evidence leaves both equipment states unresolved.
            first["equipped"] = None
            second["equipped"] = None
            first.pop("from_previous_scan", None)
            second.pop("from_previous_scan", None)
            second.pop("stars", None)
            if "icon_fps" in first:
                first["icon_fps"].pop("unequipped", None)
            if "icon_fps" in second:
                second["icon_fps"].pop("equipped", None)
        else:
            first["equipped"] = True
    elif second["released"] is True and first["equipped"] is False:
        second["equipped"] = False
        if not first.get("from_previous_scan"):
            second.pop("from_previous_scan", None)
    return result


def observed_level(slot, record):
    """Return -1 for a known empty slot, None for unread training, or its measured value."""
    if record.get("released") is False or record.get("equipped") is False:
        return -1
    if record.get("equipped") is True:
        value = record.get("stars", record.get("level")) if slot == "2" else record.get("level")
        if type(value) is int and (0 <= value <= 5 if slot == "2" else value > 0):
            return value
    return None


def describe(slots):
    parts = []
    for slot, title in zip(SLOTS, ("一专", "二专")):
        record = slots[slot]
        measured = observed_level(slot, record)
        if record["released"] is False:
            state = "未开放"
        elif record["released"] is None:
            state = "开放情况未确认"
        elif measured == -1:
            state = "未装备"
        elif measured is not None:
            state = f"Lv{measured}" if slot == "1" else f"{measured}星"
        elif record["equipped"] is True:
            state = "已装备，练度未读到"
        else:
            state = "已开放，装备未确认"
        if record.get("from_previous_scan"):
            state += "（上次扫描）"
        parts.append(f"{title} {state}")
    return " / ".join(parts)


def pending(slots):
    return [slot for slot, record in slots.items() if record.get("from_previous_scan")
            or observed_level(slot, record) is None]
