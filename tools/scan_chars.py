"""从游戏内离线扫描角色，并保存头像指纹和角色资料。"""
from __future__ import annotations

import argparse
import sys

import _common  # noqa: F401
from longniang_pcr import console, paths

import roster


def main(*, growth_only: bool = False, no_growth: bool = False) -> int:
    console.setup()
    if not growth_only:
        print("")
        print("  扫描角色：从游戏中读取你已拥有的角色，结果保存在本地。")
        print("  请先把游戏停在主界面底部的「角色」页（角色一览）。")
    argv = sys.argv
    try:
        sys.argv = [argv[0], "--yes"]
        if growth_only:
            sys.argv.append("--growth-only")
            return roster.main()
        code = roster.main()
        if code != 0 or no_growth:
            return code

        print("  角色扫描完成，继续采集公主骑士强化与职能精通……")
        sys.argv.append("--growth-only")
        try:
            growth_path = paths.PROJECT_ROOT / "data" / "learned" / "account_growth.json"
            previous = growth_path.read_bytes() if growth_path.is_file() else None
            code = roster.main()
            # roster 在停止键或 Ctrl+C 中断时也可能返回 0，核对本次是否写入了结果。
            if code == 0 and (not growth_path.is_file() or growth_path.read_bytes() == previous):
                code = 1
        except (Exception, KeyboardInterrupt) as exc:  # noqa: BLE001
            print(f"  强化采集已中断或出错（{type(exc).__name__}：{exc}）。")
            code = 1
        if code != 0:
            print("  账号强化未采集完成。角色名单已保存，之后可点「其他 → 单独采集强化」补扫。")
        return code
    finally:
        sys.argv = argv


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--growth-only", action="store_true", help="只采集账号强化")
    mode.add_argument("--no-growth", action="store_true", help="只扫描角色列表")
    args = parser.parse_args()
    code = main(growth_only=args.growth_only, no_growth=args.no_growth)
    console.pause()
    sys.exit(code)
