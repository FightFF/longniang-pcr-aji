"""国服阿尔法节点。只读游戏状态，配置仅写入本地账号档案。"""
from datetime import datetime, timezone
from functools import lru_cache
import hashlib
import json
from pathlib import Path
from tempfile import NamedTemporaryFile

# 练度子进程会覆盖 paths.PROJECT_ROOT，节点目录始终与本模块一起发布。
CATALOG_PATH = Path(__file__).resolve().parents[1] / "docs" / "alpha-cn-v1.json"


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode()).hexdigest()


@lru_cache(maxsize=1)
def catalog():
    data = json.loads(CATALOG_PATH.read_bytes())
    rows = [{k: v for k, v in row.items() if k not in ("feature", "consumer", "v53_delta")}
            for row in data["nodes"]]
    if digest(rows) != data["catalog_hash"]:
        raise ValueError("阿尔法节点目录校验失败")
    return data


def node_ids():
    return {row["node_id"] for row in catalog()["nodes"]}


def normalize(ids):
    if (not isinstance(ids, list) or any(type(i) is not int for i in ids)
            or len(set(ids)) != len(ids) or not set(ids) <= node_ids()):
        raise ValueError("阿尔法节点必须是国服目录中不重复的整数编号")
    return sorted(ids)


def record(ids, source, *, locked=False, unknown=None, account_key="cn/local"):
    active = normalize(ids)
    missing = normalize([] if unknown is None else unknown)
    if set(active).intersection(missing) or type(locked) is not bool:
        raise ValueError("阿尔法节点状态冲突")
    status = "complete" if not missing else ("unknown" if len(missing) == len(node_ids()) else "partial")
    return dict(schema=1, account_key=account_key, catalog_hash=catalog()["catalog_hash"],
                active_ids=active, unknown_ids=missing, source=source, status=status, locked=locked,
                observed_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))


def resolve(growth, account_key="cn/local"):
    """旧版全满可能来自自动扫描，空数组也可能来自导入缺字段。"""
    raw = growth.get("alpha")
    fallback = record([], "unset", unknown=sorted(node_ids()), account_key=account_key)
    fallback["observed_at"] = None
    try:
        if "alpha" not in growth:
            if "alpha_activated_node_ids" in growth:
                ids = normalize(growth["alpha_activated_node_ids"])
                if ids:
                    next_nodes(ids)
                    row = record(ids, "legacy", account_key=account_key)
                    row["observed_at"] = None
                    return row
            return fallback
        if (not isinstance(raw, dict) or raw.get("schema") != 1 or raw.get("account_key") != account_key
                or raw.get("catalog_hash") != catalog()["catalog_hash"]
                or raw.get("source") not in ("manual", "scan", "import", "legacy", "unset")):
            raise ValueError
        row = record(raw["active_ids"], raw["source"], locked=raw["locked"],
                     unknown=normalize(raw["unknown_ids"]), account_key=account_key)
        if row["status"] != raw["status"]:
            raise ValueError
        if row["status"] == "complete":
            next_nodes(row["active_ids"])
        row["observed_at"] = raw.get("observed_at")
        return row
    except (ValueError, KeyError, TypeError):
        return dict(fallback, status="conflict")


def freeze(growth, account_key="cn/local"):
    row = resolve(growth, account_key)
    row["snapshot_id"] = digest([row[k] for k in ("schema", "account_key", "catalog_hash", "status",
                                                 "active_ids", "unknown_ids")])
    return row


def for_run(growth):
    """无完整记录时仅在运行内默认全满。冲突状态留待用户核对。"""
    snap = freeze(growth)
    if snap["status"] in ("complete", "conflict"):
        return snap
    default = freeze({"alpha": record(sorted(node_ids()), "manual")})
    default.update(source="default_full", input_status=snap["status"], observed_at=None)
    return default


def write_fields(growth, row):
    result = dict(growth, alpha=row)
    for k in ("alpha_tree_full", "alpha_activated_node_ids"):
        result.pop(k, None)
    if row["status"] == "complete":
        next_nodes(row["active_ids"])
        result.update(alpha_activated_node_ids=row["active_ids"], alpha_tree_full=set(row["active_ids"]) == node_ids())
    return result


def read(path):
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError("账号练度文件格式错误")
    return data


def fields(root):
    data = read(root / "data/learned/account_growth.json")
    return dict(snapshot=freeze(data), version=digest(data), nodes=catalog()["nodes"])


def _write_shared(path, temp, previous, *, rolling=False):
    """VMware shared folders may allow writes but reject replace-existing."""
    payload = temp.read_bytes()
    with path.open("r+b") as dest:
        original = dest.read()
        if json.loads(original.decode("utf-8-sig")) != previous:
            raise ValueError("账号数据已经更新，请重新读取")
        if rolling:
            backup_path = path.with_suffix(".checkpoint.bak")
            backup_path.write_bytes(original)
        else:
            with NamedTemporaryFile(dir=path.parent, prefix=path.stem+"-", suffix=".bak",
                                    delete=False) as backup:
                backup.write(original)
                backup_path = Path(backup.name)
        if backup_path.read_bytes() != original or path.read_bytes() != original:
            raise ValueError("账号数据已变化或备份校验失败，请重新读取")

        def write_checked(data):
            dest.seek(0)
            if dest.write(data) != len(data):
                raise OSError("写入未完成")
            dest.truncate(len(data))
            dest.flush()
            dest.seek(0)
            if dest.read() != data:
                raise OSError("写入校验失败")

        try:
            write_checked(payload)
        except OSError as exc:
            try:
                write_checked(original)
            except OSError as rollback:
                raise ValueError(f"写入和回滚失败，请从 {backup_path} 恢复") from rollback
            raise ValueError("写入失败，已恢复原档") from exc


def save(root, body, *, scan=False):
    path = root / "data/learned/account_growth.json"
    previous = read(path)
    if not isinstance(body, dict) or body.get("version") != digest(previous):
        raise ValueError("账号练度已变化，请重试")
    if scan:
        old = resolve(previous)
        if old["locked"] or old["status"] == "conflict":
            raise ValueError("原阿尔法记录锁定或冲突，已保留原档")
        row = record(body["ids"], "scan")
    elif body.get("clear") is True:
        row = record([], "unset", unknown=sorted(node_ids()))
    else:
        row = record(body.get("ids"), "manual", locked=body.get("locked", True))
    updated = write_fields(previous, row)
    save_growth(path, previous, updated)
    return freeze(updated)


def save_growth(path, previous, updated):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(json.dumps(updated, ensure_ascii=False, indent=2).encode())
    temp = Path(tmp.name)
    try:
        if read(path) != previous:
            raise ValueError("账号练度已经更新，请重新读取")
        try:
            temp.replace(path)
        except PermissionError:
            if not path.is_file():
                raise
            _write_shared(path, temp, previous)
    except PermissionError as exc:
        raise ValueError("账号练度文件无法写入，请检查共享目录写权限或文件占用") from exc
    finally:
        temp.unlink(missing_ok=True)


@lru_cache(maxsize=1)
def prerequisites():
    """All three slots matter, including the third branch of each junction."""
    from types import MappingProxyType
    return MappingProxyType({
        row["node_id"]: frozenset(row[f"pre_node_{i}"] for i in (1, 2, 3) if row[f"pre_node_{i}"])
        for row in catalog()["nodes"]
    })


def next_nodes(ids):
    """三路全部点满才能合流。只校验，不自动补点。"""
    active = set(normalize(ids))
    graph = prerequisites()

    def ready(node):
        deps = graph[node]
        return deps <= active

    blocked = sorted(n for n in active if not ready(n))
    if blocked:
        missing = sorted(set().union(*(graph[n] for n in blocked)) - active)
        raise ValueError(f"阿尔法节点 {blocked} 缺少前置 {missing}，合流前须点满三路")
    return sorted(n for n in graph.keys() - active if ready(n))


def training_states():
    """Enumerate reachable states, deduplicating alternate build orders."""
    todo = [()]
    seen = {()}
    for state in todo:
        children = next_nodes(list(state))
        yield state
        for node in children:
            child = tuple(sorted((*state, node)))
            if child not in seen:
                seen.add(child)
                todo.append(child)
