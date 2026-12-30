"""从游戏内离线扫描角色，并保存头像指纹和角色资料。"""
from __future__ import annotations

import argparse
import json
import sys

import _common  # noqa: F401
from longniang_pcr import chars, console, paths, wiki

import roster


def reparse():
    """保留原始扫描和练度，只更新每张头像的全名及判定依据。"""
    path = roster.book_path()
    if not path.is_file():
        print("  没有本地角色扫描记录，请先扫描角色。")
        return 1
    raw = path.read_bytes()
    data = json.loads(raw)
    rows = data.get("sightings")
    if not rows or data.get("version") != chars.VERSION:
        print("  没有可解析的当前格式扫描记录，原文件未改动。")
        return 1
    book = chars.CharBook(path, chars.load_table(paths.PROJECT_ROOT / "data"))
    if book.error or len(book.sightings) != len(rows) or not book.known_names:
        print("  头像库或角色表读取不完整，原文件未改动。", book.error)
        return 1
    wiki.attach(book, path.parent)
    before = sum(bool(row.get("name")) for row in rows)
    changed = False
    for row, g in zip(rows, book.sightings):
        if row.get("name") != g["name"]:
            print(f"  {row.get('name') or book.base_of_sighting(g) or '未知'} → {g['name'] or '待确认'}")
        if (row.get("name"), row.get("via")) != (g["name"], g["via"]):
            row.update(name=g["name"], via=g["via"])
            changed = True
    if changed:
        if path.read_bytes() != raw:
            print("  解析期间头像库有更新，请稍后重试。")
            return 1
        backup = path.with_suffix(".before-reparse.json")
        backup.write_bytes(raw)
        tmp = path.with_suffix(".reparse.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        try:
            tmp.replace(path)
        except PermissionError:
            from longniang_pcr.alpha import _write_shared
            _write_shared(path, tmp, json.loads(raw), rolling=True)
            tmp.unlink(missing_ok=True)
        print(f"  原记录已备份到 {backup}")
    remaining = [book.base_of_sighting(g) or "未知" for g in book.sightings if not g["name"]]
    print(f"  共 {len(rows)} 张头像，已确定全名 {before} → {len(rows)-len(remaining)} 张。")
    if remaining:
        print(f"  仍待确认 {len(remaining)} 张：{'、'.join(remaining)}")
        print("  可在「其他 → 更新角色资料」补充名单和头像。重新解析不会采集新的练度。")
    if book.scan.get("done") is False:
        print("  原扫描未完成，重新解析不能补齐未扫描的角色。请在「其他 → 扫描练度」完成一轮扫描。")
    return 0


def growth_complete(data):
    coverage = data.get("scan_coverage") or {}
    return (coverage.get("elements") == 5 and coverage.get("roles") == 8
            and coverage.get("mastery_cards") == 32
            and set(coverage.get("node_counts") or []) == {"element_nodes", "master_nodes"})


def _alpha_stage(marker, *, navigate):
    marker.write_bytes(b"alpha")
    print("  最后检查阿尔法强化，只查看节点，不解锁。")
    sys.argv = [sys.argv[0], "--yes", "--alpha-only"]
    if navigate:
        sys.argv.append("--from-growth")
    try:
        code = roster.main()
    except (Exception, KeyboardInterrupt) as exc:
        print(f"  阿尔法检查中断（{exc}）。")
        code = 1
    if code:
        print("  前两阶段已保存。请打开迷宫首页或阿尔法页，选择「继续上次扫描」即可单独重试。")
        if navigate and code == roster.ALPHA_INCOMPLETE:
            print("  扫描练度完成，阿尔法强化未更新，已保留原档和续扫断点。")
            return 0
    else:
        marker.write_bytes(b"")
    return code


def main(*, growth_only: bool = False, no_growth: bool = False, resume: bool = False) -> int:
    console.setup()
    learned = paths.PROJECT_ROOT / "data" / "learned"
    marker = learned / "roster-growth.pending"
    growth_path = learned / "account_growth.json"
    full_scan = not growth_only
    saved = marker.read_bytes().strip() if marker.is_file() else b""
    stage = saved if resume else b""
    if stage in (b"growth", b"growth-only", b"alpha"):
        portraits = learned / "portraits.json"
        scan = json.loads(portraits.read_bytes()).get("scan", {}) if portraits.is_file() else {}
        # 用户可能在旧练度断点之后主动开始了新一轮角色扫描。
        if scan.get("progress"):
            stage = b""
        elif stage in (b"growth", b"growth-only"):
            growth_only = True
            full_scan = stage == b"growth"
            print("  已找到练度断点，跳过角色扫描，直接采集公主骑士强化。")
    argv = sys.argv
    try:
        if stage == b"alpha":
            return _alpha_stage(marker, navigate=False)
        if not growth_only:
            sys.argv = [argv[0], "--yes"]
            if resume:
                sys.argv.append("--resume")
            else:
                print("  扫描角色：请先打开游戏底部的「角色」页（角色一览）。")
            code = roster.main()
            if code != 0 or no_growth:
                return code
            print("  角色扫描阶段已结束，继续采集公主骑士强化与职能精通……")
        # 不依赖 VMware 共享目录的覆盖重命名。进入设备操作前先落盘。
        sys.argv = [argv[0], "--yes", "--growth-only"]
        try:
            learned.mkdir(parents=True, exist_ok=True)
            # 单项采集不能覆盖完整扫描留下的阿尔法断点。
            pending = b"growth" if full_scan else (saved if saved in (b"growth", b"alpha") else b"growth-only")
            if saved != pending:
                marker.write_bytes(pending)
            previous = json.loads(growth_path.read_bytes()) if growth_path.is_file() else {}
            code = roster.main()
            if code == 0:
                current = json.loads(growth_path.read_bytes()) if growth_path.is_file() else {}
                if not current.get("scanned_at") or current["scanned_at"] == previous.get("scanned_at"):
                    print("  未检测到本次练度采集结果。")
                    code = 1
                elif not growth_complete(current):
                    print("  本次属性、职能卡或技能节点数未读齐，保留练度断点。")
                    code = 1
                elif not full_scan and pending != b"alpha":
                    marker.write_bytes(b"alpha" if pending == b"growth" else b"")
        except (Exception, KeyboardInterrupt) as exc:  # noqa: BLE001
            print(f"  强化采集已中断或出错（{type(exc).__name__}：{exc}）。")
            code = 1
        if code != 0:
            if not growth_only:
                print("  角色名单已保存。")
            print("  账号强化未完成。请打开角色一览或公主骑士强化，点「继续上次扫描」或「其他 → 单独采集强化」。")
        elif full_scan:
            return _alpha_stage(marker, navigate=True)
        return code
    finally:
        sys.argv = argv


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--alpha-only", action="store_true", help="只读阿尔法节点进度")
    mode.add_argument("--growth-only", action="store_true", help="只采集账号强化")
    mode.add_argument("--no-growth", action="store_true", help="只扫描角色列表")
    mode.add_argument("--reparse", action="store_true", help="离线重新解析已有角色扫描记录")
    mode.add_argument("--resume", action="store_true", help="从上次的角色或练度阶段继续")
    mode.add_argument("--repair", action="store_true", help="补采未确认项")
    args = parser.parse_args()
    if args.repair:
        console.setup()
        sys.argv = [sys.argv[0], "--yes", "--repair"]
        code = roster.main()
    elif args.alpha_only:
        console.setup()
        sys.argv = [sys.argv[0], "--yes", "--alpha-only"]
        code = roster.main()
        marker = paths.PROJECT_ROOT / "data" / "learned" / "roster-growth.pending"
        if code == 0 and marker.is_file() and marker.read_bytes().strip() == b"alpha":
            marker.write_bytes(b"")
    elif args.reparse:
        console.setup()
        code = reparse()
    else:
        code = main(growth_only=args.growth_only, no_growth=args.no_growth, resume=args.resume)
    console.pause()
    sys.exit(code)
