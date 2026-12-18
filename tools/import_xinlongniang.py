"""把一份新龙娘账号导入龙娘 PCR 的角色库和账号强化记录。"""

from __future__ import annotations

import argparse
from contextlib import ExitStack
import json
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile
import time


if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from longniang_pcr import alpha as alpha_input
from longniang_pcr.chars import base_of, load_table
from longniang_pcr.knight import ELEMENTS
from longniang_pcr.mzq_inputs import MZQInputs, ROLES
from longniang_pcr.paths import PORTRAIT_FORMAT_VERSION, PROJECT_ROOT


SOURCE = "xinlongniang_import"


def _object(raw, label):
    try:
        value = json.loads(raw.decode("utf-8-sig"))
    except ValueError as exc:
        raise ValueError(f"{label} 不是有效的 UTF-8 JSON（{exc}）") from exc
    if not isinstance(value, dict):
        raise ValueError(f"{label} 必须是 JSON 对象。")
    return value


def _read_account(path):
    account = _object(path.read_bytes(), f"新龙娘账号 {path.name}")
    if type(account.get("format")) is not int or account["format"] != 1 or not isinstance(account.get("units"), list):
        raise ValueError(f"新龙娘账号 {path.name} 格式不正确，须包含 format 为 1 和 units 列表。")
    return account


def _find_account(source, import_dir):
    if source is not None:
        path = Path(source)
        if path.is_dir():
            path = next((p for p in (path / "account.json", path / "data" / "account.json")
                         if p.is_file()), None)
            if path is None:
                raise ValueError(f"目录 {source} 中没有 account.json 或 data/account.json。")
        if not path.is_file():
            raise ValueError(f"找不到新龙娘账号文件 {path}。")
        return path, _read_account(path)

    matches = []
    for path in sorted(import_dir.rglob("*.json")):
        try:
            account = _read_account(path)
        except ValueError:
            continue
        matches.append((path, account))
    if not matches:
        raise ValueError(f"在 {import_dir} 中找不到 format 为 1 且带有 units 列表的新龙娘账号 JSON。")
    if len(matches) > 1:
        names = "、".join(str(path.relative_to(import_dir)) for path, _ in matches)
        raise ValueError(f"找到多份新龙娘账号（{names}），请指定要导入的文件。")
    return matches[0]


def _integer(value, field, minimum=0, maximum=None):
    if type(value) is not int or value < minimum or (maximum is not None and value > maximum):
        bounds = f"{minimum} 至 {maximum}" if maximum is not None else f"至少 {minimum} 的"
        raise ValueError(f"新龙娘账号的 {field} 须为 {bounds}整数。")
    return value


def _mapping(account, field):
    value = account.get(field, {})
    if not isinstance(value, dict):
        raise ValueError(f"新龙娘账号的 {field} 须为 JSON 对象。")
    return value


def _training(unit, name, table, previous):
    training = {
        **previous,
        "level": _integer(unit.get("level"), f"{name} level", 1),
        "rank": _integer(unit.get("rank"), f"{name} rank", 1),
        "star": _integer(unit.get("rarity"), f"{name} rarity", 1, 6),
        "unique": {},
    }
    for slot, source_key, measure, absent, minimum, maximum in (
        ("1", "uniqueEqLv", "level", 0, 1, None),
        ("2", "uniqueEq2Lv", "stars", -1, 0, 5),
    ):
        value = _integer(unit.get(source_key, absent), f"{name} {source_key}", -1, maximum)
        equipped = value >= minimum
        released = equipped or name in table.get("ue" + slot, ())
        record = {"slot": int(slot), "released": released, "equipped": equipped if released else None}
        if equipped:
            record[measure] = value
        if fps := ((previous.get("unique") or {}).get(slot) or {}).get("icon_fps"):
            record["icon_fps"] = fps
        training["unique"][slot] = record
    if training["unique"]["2"]["released"]:
        first = training["unique"]["1"]
        first.update(released=True, equipped=first["equipped"] is True)
    return training


def _merge_portraits(account, portraits, table, official_roles, now):
    if portraits.get("version", PORTRAIT_FORMAT_VERSION) != PORTRAIT_FORMAT_VERSION:
        raise ValueError("现有头像库版本不兼容，无法安全合并。")
    portraits.setdefault("portraits", [])
    portraits.setdefault("stats", {})
    if not isinstance(portraits["portraits"], list) or not isinstance(portraits["stats"], dict):
        raise ValueError("现有头像库的 portraits 或 stats 格式不正确。")
    sightings = portraits.setdefault("sightings", [])
    if not isinstance(sightings, list) or any(not isinstance(row, dict) for row in sightings):
        raise ValueError("现有头像库的 sightings 格式不正确。")

    ids = {int(uid): name for name, uid in table["ids"].items()}
    existing = {}
    for row in sightings:
        if isinstance(row.get("name"), str):
            existing.setdefault(row["name"], []).append(row)
    seen, unknown = set(), []
    for unit in account["units"]:
        if not isinstance(unit, dict):
            raise ValueError("新龙娘账号的 units 每项须为角色对象。")
        uid = _integer(unit.get("unitId"), "unitId", 1)
        if uid in seen:
            raise ValueError(f"新龙娘账号存在重复角色编号 {uid}。")
        seen.add(uid)
        name = ids.get(uid)
        if name is None:
            unknown.append(uid)
            continue
        variants = table["portrait_fingerprints"].get(str(uid), {})
        base = base_of(name)
        role = (table.get("roles_as", {}).get(name) or {}).get("as") or official_roles.get(name)
        rows = existing.get(name)
        if not rows:
            rows = [{}]
            sightings.extend(rows)
        for row in rows:
            if not row.get("fp"):
                if not variants:
                    raise ValueError(f"角色 {name}（{uid}）缺少可供头像库加载的参考指纹。")
                # 高星版本可区分部分低星头像相近的角色，例如环奈的两个版本。
                row.update(base=base, name=name, via=SOURCE, bases={base: 1}, texts={base: 1},
                           role=role, attr=table.get("attrs", {}).get(name), fp=variants[max(variants)])
            row.pop("ex_slots", None)  # 旧账号的 EX 装备不能作为本次实测值
            row["training"] = _training(unit, name, table, row.get("training") or {})
    # sightings 决定自有名单。保留基础头像库，不把旧账号独有的角色算作本次持有。
    imported_names = {ids[uid] for uid in seen if uid in ids}
    sightings[:] = [row for row in sightings if row.get("name") in imported_names]
    scan = dict(portraits.get("scan") or {})
    scan.update(done=True, count=len(sightings), source=SOURCE, scanned_at=now)
    portraits.update(version=PORTRAIT_FORMAT_VERSION, scan=scan)
    return len(seen) - len(unknown), unknown


def _node_levels(account, field):
    nodes = {}
    for key, value in _mapping(account, field).items():
        if not key.isascii() or not key.isdecimal() or int(key) < 1:
            raise ValueError(f"新龙娘账号的 {field} 含无效节点编号 {key}。")
        nodes[str(int(key))] = _integer(value, f"{field}.{key}")
    return nodes


def _growth(account, now, knight_data):
    raw_levels = _mapping(account, "talent_levels")
    levels = {element: _integer(raw_levels[str(i)], f"talent_levels.{i}")
              for i, element in enumerate(ELEMENTS, 1) if str(i) in raw_levels}
    talent = _node_levels(account, "talent_nodes")
    master = _node_levels(account, "master_nodes")
    mastery = {}
    for key, value in _mapping(account, "role_mastery").items():
        role, slot = divmod(int(key) - 10000, 100) if key.isascii() and key.isdecimal() else (0, 0)
        if not (1 <= role <= len(ROLES) and 1 <= slot <= 4):
            raise ValueError(f"新龙娘账号的职能精通编号 {key} 无法映射到本项目槽位。")
        if not isinstance(value, list) or len(value) != 2:
            raise ValueError(f"新龙娘账号的职能精通 {key} 须包含槽位等级和强化星数。")
        mastery.setdefault(ROLES[role - 1], {})[str(slot)] = {
            "level": _integer(value[0], f"role_mastery.{key} 等级"),
            "stars": _integer(value[1], f"role_mastery.{key} 星数", 0, 5),
        }
    growth = {
        "source": SOURCE, "scanned_at": now, "levels": levels,
        "element_nodes": sum(level > 0 for level in talent.values()),
        "talent_skill_node_levels": talent,
        "master_nodes": sum(level > 0 for level in master.values()),
        "master_skill_node_levels": master,
        "mastery_slots": mastery,
    }
    if "alpha_nodes" in account:
        growth = alpha_input.write_fields(growth, alpha_input.record(account["alpha_nodes"], "import"))
    # 国服属性节点按页、行、列编号，空格不占编号。
    tree = knight_data["element_tree"]
    caps = (cap for _, rows in tree for row in rows for cap in row if cap)
    if talent == {str(node): cap for node, cap in enumerate(caps, 1)}:
        growth["element_skill_progress"] = {"page": len(tree), "page_complete": True}
    return growth


def _validate_inputs(account, portraits, growth, unknown):
    """Use the battle input converters before creating either backup or output."""
    if not account["units"]:
        raise ValueError("角色列表为空。")
    if unknown:
        raise ValueError("存在无法识别的角色编号：" + "、".join(map(str, unknown)))
    for field in ("talent_nodes", "master_nodes"):
        if field not in account:
            raise ValueError(f"缺少 {field}，无法确认节点进度。")
    snapshot = alpha_input.resolve(growth)
    if snapshot["status"] != "complete":
        raise ValueError("阿尔法强化未确认，请在强化设置中核对。")
    inputs = MZQInputs.load(PROJECT_ROOT / "data")
    converted = inputs._account(growth, {"alpha_snapshot": snapshot})
    master = growth["master_skill_node_levels"]
    if (any(int(key) not in inputs.cn["master_nodes"] for key in master)
            or {int(k): v for k, v in master.items() if v} != converted["MasterSkillNodeLevels"]):
        raise ValueError("大师节点与模型可读取的进度不一致。")
    ids = []
    for unit in account["units"]:
        uid = unit["unitId"]
        if not inputs.knows(uid):
            raise ValueError(f"国服模型无法识别角色 {uid}。")
        if uid not in inputs.cn["npc"]:  # 不参加黎明界的角色只保留头像和练度
            continue
        for field in ("uniqueEqLv", "uniqueEq2Lv"):
            if field not in unit:
                raise ValueError(f"角色 {uid} 缺少专武字段 {field}。")
        ids.append(uid)
    if not ids:
        raise ValueError("导入资料中没有可用于黎明界的角色。")
    sources = {}
    inputs.player_panels(ids, {}, portraits, sources, maximum=len(ids))
    for uid in ids:
        source = sources.get(uid)
        if not source or source.get("ownership") != "owned" or source.get("reference_fields") != []:
            raise ValueError(f"角色 {uid} 的自有练度无法读取。")


def _stage(stack, target, content):
    with NamedTemporaryFile(dir=target.parent, prefix=target.name + ".", suffix=".tmp", delete=False) as stream:
        path = Path(stream.name)
        stack.callback(path.unlink, missing_ok=True)
        stream.write(content)
    return path


def _write_outputs(outputs):
    backups = []
    with ExitStack() as stack:
        pending = []
        for path, value, original in outputs:
            path.parent.mkdir(parents=True, exist_ok=True)
            content = (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
            staged = _stage(stack, path, content)
            restore = None
            if original is not None:
                backup = path.with_name(path.name + ".before_import.bak")
                _stage(stack, backup, original).replace(backup)
                backups.append(backup)
                restore = _stage(stack, path, original)
            pending.append((path, staged, restore))
        replaced = []
        try:
            for path, staged, restore in pending:
                staged.replace(path)
                replaced.append((path, restore))
        except OSError:
            for path, restore in reversed(replaced):
                if restore is None:
                    path.unlink()
                else:
                    restore.replace(path)
            raise
    return backups


def _read_existing(path):
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def import_account(source=None, *, data_dir=PROJECT_ROOT / "data"):
    """转换一份账号并返回摘要。data_dir 可指向隔离的数据目录。"""
    data_dir = Path(data_dir)
    source_path, account = _find_account(source, data_dir.parent / "导入")
    table = load_table(data_dir)
    if not table.get("ids") or not table.get("portrait_fingerprints"):
        raise ValueError(f"{data_dir} 缺少角色编号或参考头像资料。")
    roles_path = data_dir / "ability_tags.json"
    official_roles = _object(roles_path.read_bytes(), roles_path.name).get("official_roles", {}) if roles_path.is_file() else {}
    portraits_path = data_dir / "learned" / "portraits.json"
    growth_path = portraits_path.with_name("account_growth.json")
    original_portraits = _read_existing(portraits_path)
    original_growth = _read_existing(growth_path)
    portraits = _object(original_portraits, "现有头像库") if original_portraits is not None else {}
    now = time.time()
    count, unknown = _merge_portraits(account, portraits, table, official_roles, now)
    knight_path = data_dir / "knight_growth.json"
    growth = _growth(account, now, _object(knight_path.read_bytes(), knight_path.name))
    previous = _object(original_growth, "现有强化档案") if original_growth else {}
    locked = alpha_input.resolve(previous)["locked"]
    if locked:
        for key in ("alpha", "alpha_activated_node_ids", "alpha_tree_full"):
            if key in previous:
                growth[key] = previous[key]
    _validate_inputs(account, portraits, growth, unknown)
    backups = _write_outputs(((portraits_path, portraits, original_portraits),
                             (growth_path, growth, original_growth)))
    return {
        "source": source_path, "imported_count": count, "unknown_unit_ids": unknown,
        "levels": growth["levels"], "element_nodes": growth["element_nodes"], "master_nodes": growth["master_nodes"],
        "mastery_slot_count": sum(map(len, growth["mastery_slots"].values())),
        "alpha_node_count": len(growth.get("alpha_activated_node_ids", [])) if alpha_input.resolve(growth)["status"] == "complete" else None,
        "alpha_locked": locked, "backups": backups,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", nargs="?", type=Path, help="新龙娘账号文件或目录，省略时搜索项目的「导入」目录")
    args = parser.parse_args(argv)
    try:
        report = import_account(args.source)
    except (ValueError, OSError) as exc:
        parser.exit(1, f"导入失败：{exc}\n请在本工具运行「扫描角色」并核对账号强化，通常需要十几分钟。\n")
    print(f"已读取 {report['source']}")
    print("账号练度已通过模型输入校验。")
    unknown = report["unknown_unit_ids"]
    print(f"导入角色 {report['imported_count']} 名，未识别 {len(unknown)} 名。")
    if unknown:
        print("未识别的角色编号：" + "、".join(map(str, unknown)))
    levels = "、".join(f"{ELEMENTS[key]} {level}" for key, level in report["levels"].items())
    print("属性等级：" + (levels or "无记录"))
    print(f"属性节点 {report['element_nodes']} 个，大师节点 {report['master_nodes']} 个，"
          f"职能精通 {report['mastery_slot_count']} 槽，阿尔法节点 "
          + ("未确认。" if report["alpha_node_count"] is None else f"{report['alpha_node_count']} 个。")
          + ("手动锁定，已保留原设置。" if report["alpha_locked"] else ""))
    if report["backups"]:
        print("备份文件：")
        for path in report["backups"]:
            print(f"  {path}")
    else:
        print("首次写入，无旧文件需要备份。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
