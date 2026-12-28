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


def releases():
    """A CN notice overrides discovery, including postponements. Never unlock by JP date."""
    now = now_cn()
    # Prefer the newest successful CN snapshot. Removed entries must not
    # reappear through a stale secondary source.
    sources = [read(path, stamp(path)) for path in sorted((WIKI, SYNC), key=lambda p: stamp(p) or (0,0), reverse=True)]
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
    return available


def revision():
    return (stamp(WIKI), stamp(SYNC), stamp(CALENDAR), now_cn().date().isoformat(), sorted(releases()))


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
        if event.get("npc") is not True:
            return None
        if slot:
            stage = "after" if slot == 1 and event.get("npc_unique") == 30 else "before"
    else:
        unique = training.get("unique") or {}
        levels = [observed_level(str(i), unique.get(str(i)) or {}) for i in (1,2)]
        if slot:
            if any((unique.get(str(i)) or {}).get("from_previous_scan") for i in range(1, slot+1)):
                return None
            if None in levels[:slot]:
                return None
            stage = "after" if levels[slot-1] > 0 else "before"
            if event.get("discovered") and (unique.get(str(slot)) or {}).get("released") is not True:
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
    now = now_cn()
    previous = read(SYNC, stamp(SYNC))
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
        import os
        SYNC.parent.mkdir(exist_ok=True, parents=True)
        tmp = SYNC.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(dict(source="satroki", checked=now.timestamp(), chars=selected,
                                        version=info.get("lastModified"), caps=[info.get(k) for k in ("maxLevel","maxRank","maxSlots")]),
                                  ensure_ascii=False), encoding="utf8")
        tmp.replace(SYNC)
    except Exception as exc:
        say(f"  国服预载名单未刷新，沿用本地资料（{type(exc).__name__}）。")
        return
    check()
    new = {n:item for n,item in selected.items() if not cards()[str(item["id"])]["slot"]}
    say(f"  国服名单匹配预载角色 {len(new)} 人、专武 {len(selected)-len(new)} 项，按实际扫描选档。")
    if new:
        try:
            wiki.download_icons({"chars":new}, SYNC.parent/"icons", say, check, get=get)
        except OSError as exc:
            say(f"  预载头像未更新（{exc}）。")
