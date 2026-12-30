"""CN release evidence and immutable monthly L1 variants for the frozen selector."""
from datetime import datetime, timezone, timedelta
from functools import lru_cache
import gzip
import hashlib
import json

from .paths import PROJECT_ROOT
from .unique_equipment import observed_level

CN = timezone(timedelta(hours=8))
PACK = PROJECT_ROOT / "data/unit-preload.json.gz"
CALENDAR = PROJECT_ROOT / "data/unit-releases.json"
WIKI = PROJECT_ROOT / "data/learned/wiki.json"
SYNC = PROJECT_ROOT / "data/learned/unit-cn.json"
MANIFEST = PROJECT_ROOT / "data/unit-preload.meta.json"


def now_cn():
    return datetime.now(CN)


@lru_cache(maxsize=1)
def cards():
    if not PACK.is_file():
        return {}
    try:
        raw = PACK.read_bytes()
    except OSError:
        return {}
    from .journey_combined import RELEASE_SHA256
    meta = read(MANIFEST, stamp(MANIFEST))
    if (meta.get("schema") != 1 or meta.get("model") != RELEASE_SHA256
            or hashlib.sha256(raw).hexdigest() != meta.get("sha256")):
        return {}
    data = json.loads(gzip.decompress(raw))
    return data["cards"] if data["schema"] == 1 else {}


def stamp(path):
    try:
        stat = path.stat()
        return stat.st_mtime_ns, stat.st_size
    except OSError:
        return None


@lru_cache(maxsize=4)
def read(path, version):
    try:
        data = json.loads(path.read_bytes()) if version else {}
        return data if isinstance(data, dict) else {}
    except (ValueError, OSError):
        return {}


def matches(rule, item):
    row = next(iter(rule["variants"].values()))
    element, _, attack = row["actor"][:3]
    return (item.get("pos") == row["panel"]["account"][0][0]
            and item.get("atk") == {1:"phys", 2:"magic"}[attack]
            and item.get("attr") == ("fire","water","wind","light","dark")[element])


def snapshot(path):
    # VMware 共享目录可能允许普通写入却拒绝覆盖式重命名。
    # 只读完整快照，写备用文件中断时仍能使用上一次成功的名单。
    paths = (path, path.with_suffix(".fallback.json"))
    for p in sorted(paths, key=lambda p: stamp(p) or (0, 0), reverse=True):
        version = stamp(p)
        data = read(p, version)
        if data.get("source") == "satroki" and isinstance(data.get("chars"), dict):
            return version, data
    return (0, 0), {}


def save_snapshot(data, say):
    import os
    SYNC.parent.mkdir(exist_ok=True, parents=True)
    tmp = SYNC.with_suffix(f".{os.getpid()}.tmp")
    payload = json.dumps(data, ensure_ascii=False)
    try:
        tmp.write_text(payload, encoding="utf8")
        try:
            tmp.replace(SYNC)
        except PermissionError:
            backup = SYNC.with_suffix(".fallback.json")
            backup.write_text(payload, encoding="utf8")
            if json.loads(backup.read_bytes()) != data:
                raise OSError("备用名单校验失败")
            say("  共享目录不支持替换文件，国服预载名单已保存到备用缓存。")
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def releases():
    """A CN notice overrides discovery, including postponements. Never unlock by JP date."""
    now = now_cn()
    # Prefer the newest successful CN snapshot. Removed entries must not
    # reappear through a stale secondary source.
    version, synced = snapshot(SYNC)
    sources = [read(WIKI, stamp(WIKI)), synced]
    if version > (stamp(WIKI) or (0, 0)):
        sources.reverse()
    calendar = read(CALENDAR, stamp(CALENDAR)).get("events", {})
    available = {}
    for wiki in sources:
        if wiki.get("source") != "satroki" or not isinstance(wiki.get("chars"), dict):
            continue
        for name, item in wiki["chars"].items():
            if not isinstance(item, dict):
                continue
            u = str(item.get("id"))
            rule = cards().get(u)
            if not rule or not rule["variants"] or not matches(rule, item) or not isinstance(item.get("up"), dict):
                continue
            slot = rule["slot"]
            if slot and (item.get("up") or {}).get("ue"+str(slot)) is not True:
                continue
            # A listing can precede release. Require an actual sighting as well.
            available[u] = {"name": name, "discovered": True, "caps": wiki.get("caps")}
        break
    if isinstance(calendar, dict):
        for u, event in calendar.items():
            rule = cards().get(u)
            available.pop(u, None)
            if not rule or not rule["variants"] or not isinstance(event, dict):
                continue
            if event.get("slot") != rule["slot"] or not isinstance(event.get("name"), str) or not event["name"]:
                continue
            try:
                start = datetime.fromisoformat(event["start"])
                if start.tzinfo is None:
                    start = start.replace(tzinfo=CN)
            except (KeyError, ValueError, TypeError):
                continue
            if now >= start:
                available[u] = event
    for uid, event in list(available.items()):
        # A pool offer can be valued with the preloaded loan panel without
        # claiming it is an independently verified MZQ NPC.
        if not cards()[uid]["slot"] and "npc" not in event:
            available[uid] = {"estimate_borrow": True, **event}
    return available


def notice_events():
    """Stable across renames and the transition from feed to confirmed calendar."""
    notices = {}
    for uid, event in releases().items():
        slot = cards()[uid]["slot"]
        key = f"{uid}:{slot}"
        start = event.get("start")
        when = ""
        if start:  # releases() validated the calendar; feed-only entries have no release time.
            date = datetime.fromisoformat(start)
            if date.tzinfo is None:
                date = date.replace(tzinfo=CN)
            when = date.astimezone(CN).strftime("%Y-%m-%d" if len(start) == 10 else "%Y-%m-%d %H:%M")
        notices[key] = dict(id=key, name=event["name"], slot=slot, start=start, time_cn=when)
    return notices


def revision():
    return (stamp(WIKI), snapshot(SYNC)[0], stamp(CALENDAR), now_cn().date().isoformat(), sorted(releases()))


def resolve(inputs, name, live):
    from .mzq_inputs import MZQInputError
    candidates = {int(u) for u, event in live.items() if not cards()[u]["slot"]
                  and name in (event["name"], u)}
    try:
        candidates.add(inputs.unit_id(name))
    except MZQInputError:
        pass
    if len(candidates) != 1:
        raise MZQInputError("team", f"角色版本无法唯一映射：{name}")
    return candidates.pop()


def pool_training(uid, event, rows):
    """Use the current unbroken account panel, never a future or +10 panel."""
    today = now_cn().date().isoformat()
    scanned = [r.get("training") or {} for r in rows]
    ranks = [t["rank"] for t in scanned if type(t.get("rank")) is int]
    levels = [t["level"] for t in scanned if type(t.get("level")) is int]
    for key, row in reversed(sorted(cards()[uid]["variants"].items())):
        phase, day = key.split("@")
        if phase != "account/new" or "+" in day:
            continue
        level, rank, star = row["panel"]["account"][0][1:4]
        if event.get("caps"):
            if [level, rank, len(row["slots"])] != event["caps"]:
                continue
        elif day > today:
            continue
        if ranks and max(ranks) < rank:
            continue
        if levels and max(levels) < level:
            continue
        if star == 5:
            return dict(level=level, rank=rank, star=5, pool_estimate=True)
    return {}


def observations(advisor, mods, names):
    from .mzq_inputs import _read, MZQInputError
    portraits = getattr(advisor, "portraits", None)
    if hasattr(portraits, "sightings"):
        rows = portraits.sightings
    elif portraits is not None:
        try:
            rows = _read(portraits, "portraits").get("sightings", ())
        except MZQInputError:
            rows = ()
    else:
        rows = ()
    result = {name: ({}, None) for name in names}
    owned = getattr(portraits, "pool_owned", {})
    if isinstance(owned, dict) and owned:
        for uid, event in releases().items():
            name = event["name"]
            if name in result and owned.get(name) == int(uid) and not cards()[uid]["slot"]:
                result[name] = (pool_training(uid, event, rows), None)
    for row in rows:
        name = row.get("name")
        if name in result:
            result[name] = (row.get("training") or {}, row.get("ex_slots"))
    for name, (training, ex) in result.items():
        result[name] = ({**training, **((mods.get("observed_training") or {}).get(name) or {})},
                        (mods.get("observed_ex") or {}).get(name, ex))
    return result


def select(u, profile, event, evidence):
    rule = cards()[u]
    training, ex = evidence
    slot = rule["slot"]
    stage = "new"
    if profile == "npc":
        if event.get("npc") is not True and not (
                not slot and event.get("estimate_borrow") and "npc" not in event):
            return None
        if slot:
            stage = "after" if slot == 1 and event.get("npc_unique") == 30 else "before"
    else:
        unique = training.get("unique") or {}
        levels = [observed_level(str(i), unique.get(str(i)) or {}) for i in (1,2)]
        if slot:
            # Only the newly released slot defaults to empty.
            current = unique.get(str(slot)) or {}
            if (current.get("equipped") is None and not current.get("level") and not current.get("stars")
                    and (event.get("slot") == slot or event.get("discovered"))):
                levels[slot-1] = -1
            if any((unique.get(str(i)) or {}).get("from_previous_scan") for i in range(1, slot+1)):
                return None
            if None in levels[:slot]:
                return None
            stage = "after" if levels[slot-1] > 0 else "before"
            if event.get("discovered") and levels[slot-1] > 0 and current.get("released") is not True:
                return None
        if not all(training.get(k) for k in ("level","rank","star")):
            return None
    today = now_cn().date().isoformat()
    for key, row in reversed(sorted(rule["variants"].items())):
        phase, date = key.split("@")
        if phase != profile+"/"+stage or (not event.get("caps") and date[:10] > today):
            continue
        if profile == "account":
            header = row["panel"]["account"][0]
            if caps := event.get("caps"):
                base = header[1] - (10 if key.endswith("+10") else 0)
                if [base, header[2], len(row["slots"])] != caps:
                    continue
            if [training[k] for k in ("level","rank","star")] != header[1:4]:
                continue
            if any(value is not None and value != expected for value, expected in zip(levels, header[4:6])):
                continue
            if ex is not None and (not isinstance(ex, (tuple,list)) or len(ex)!=3 or any(
                    not isinstance(item,dict) or item.get("id") != expected or item.get("enhance_level") != 5
                    or any(item.get("affixes") or ()) for item,expected in zip(ex,row["ex"]))):
                continue
        return key
    return None


def sync_cn(say, check, get=None):
    """Refresh public CN metadata at startup only. Do not send roster information."""
    from . import wiki
    confirmed = [e for e in releases().values() if "slot" in e]
    if confirmed:
        say("  国服公告已开放：" + "、".join(e["name"] + ("专武" + str(e["slot"]) if e["slot"] else "")
                                             for e in confirmed) + "。按实扫练度选档。")
    now = now_cn()
    previous = snapshot(SYNC)[1]
    if isinstance(previous.get("checked"), (float,int)) and 0 <= now.timestamp() - previous["checked"] < 6 * 3600:
        return
    if not cards():
        say("  半年预载包缺失或校验失败，沿用冻结角色库。")
        return
    if get is None:
        def get(url):
            return wiki.fetch(url, timeout=3)
    check()
    try:
        raw = get(wiki.INFO_URL)
        info = json.loads(raw)
        if info.get("server") != "cn":
            raise ValueError("区服不匹配")
        found = wiki.parse_units(get(wiki.UNITS_URL), raw)
        if len(found) < 200 or not any(v.get("attr") and v.get("up") for v in found.values()):
            raise ValueError("国服名单不完整")
        selected = {}
        for name, item in found.items():
            rule = cards().get(str(item["id"]))
            if not rule or not rule["variants"] or not matches(rule, item):
                continue
            if rule["slot"] and not (item.get("up") or {}).get("ue"+str(rule["slot"])):
                continue
            selected[name] = item
        save_snapshot(dict(source="satroki", checked=now.timestamp(), chars=selected,
                           version=info.get("lastModified"), caps=[info.get(k) for k in ("maxLevel","maxRank","maxSlots")]), say)
    except Exception as exc:
        say(f"  国服预载名单未刷新，沿用本地资料（{type(exc).__name__}）。")
        return
    check()
    new = {n:item for n,item in selected.items() if not cards()[str(item["id"])]["slot"]}
    say(f"  资料站匹配预载角色 {len(new)} 人、专武 {len(selected)-len(new)} 项，公告优先，按实际扫描选档。")
    if new:
        try:
            wiki.download_icons({"chars":new}, SYNC.parent/"icons", say, check, get=get)
        except OSError as exc:
            say(f"  预载头像未更新（{exc}）。")
