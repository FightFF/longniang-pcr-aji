"""读角色：把账号里所有角色的名字、头像和专武练度读一遍，记进头像库。

先把游戏停在主界面底部的「角色」页（角色一览），再运行。新角色上线、或者给角色换过头像以后，再跑一次就行。
扫描只查看角色列表、强化页页签和翻页箭头。
"""
from __future__ import annotations

import argparse
import os
import sys

import _common  # noqa: F401

from longniang_pcr import chars as CH
from longniang_pcr import config, console, ocr, paths, wiki
from longniang_pcr.device.device import Device, DeviceError
from longniang_pcr.flows.roster import RosterScan
from longniang_pcr.human import Human, HumanParams
from longniang_pcr.runlog import RunLog
from longniang_pcr.runner import Halt
from longniang_pcr.stop import HotkeyWatcher, StopFlag, Stopped
from longniang_pcr.vision.pages import PageBook

ALPHA_INCOMPLETE = 3


def book_path():
    return paths.PROJECT_ROOT / "data" / "learned" / "portraits.json"


def show(log: RunLog, chars: CH.CharBook) -> None:
    names = chars.names()
    st = chars.resolve_sightings()
    log.say(f"  头像库里现在认得出 {len(names)} 个角色（全名）。「扫描练度」看到过 {st['total']} 张头像："
            f"{st['named']} 张定下了全名，{st['split']} 张只知道本名，{st['unread']} 张名字没读出来。")
    if names:
        for i in range(0, len(names), 8):
            log.say("    " + "、".join(names[i:i + 8]))


def main() -> int:
    console.setup()
    ap = argparse.ArgumentParser()
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--list", action="store_true", help="只看头像库里已经认识哪些角色，不连模拟器")
    mode.add_argument("--alpha-only", action="store_true", help="只读阿尔法节点进度")
    ap.add_argument("--from-growth", action="store_true", help="从公主骑士强化页导航到迷宫首页")
    mode.add_argument("--resume", action="store_true", help="继续上次角色扫描")
    mode.add_argument("--repair", action="store_true", help="补采未确认项")
    mode.add_argument("--growth-only", action="store_true", help="单独采集公主骑士强化信息")
    ap.add_argument("--max", type=int, default=600, help="最多读多少个角色")
    ap.add_argument("--yes", action="store_true", help="不问“准备好了吗”，直接开始（图形界面用）")
    args = ap.parse_args()
    cfg = config.load()
    key = str(cfg.get("stop_key", "F12"))
    account_only = args.growth_only or args.alpha_only
    log = RunLog("account_growth" if account_only else "roster")
    log.say("")
    if account_only:
        chars = CH.CharBook()
        chars.path = book_path()
    else:
        if not args.list:
            from longniang_pcr import unit_preload
            unit_preload.sync_cn(log.say, lambda: None)
        chars = CH.CharBook(book_path(), CH.load_table(paths.PROJECT_ROOT / "data"))
        wiki.attach(chars, book_path().parent)
    if args.list:
        show(log, chars)
        log.close()
        return 0
    if args.alpha_only:
        log.say("  正从公主骑士强化页前往迷宫首页。" if args.from_growth else
                "  采集阿尔法，请停在黎明界迷宫首页或阿尔法页面。自动拖动查看，不解锁节点。")
    elif args.growth_only:
        log.say("  单独采集强化：请在游戏里打开「角色一览」或「公主骑士强化」。")
    elif args.resume or args.repair:
        from longniang_pcr.flows import roster_seek
        try:
            if args.resume:
                order = roster_seek.checkpoint(chars)
                log.say(f"  继续上次角色扫描，已完成 {len(order)} 人。")
            else:
                targets = roster_seek.pending(chars)
                if not targets:
                    log.say("  没有待补采的角色或专武。")
                    log.close()
                    return 0
                log.say(f"  补采 {len(targets)} 人：" + "、".join(chars.sightings[i].get("name") or f"第{i+1}人" for i in targets))
        except Halt as exc:
            log.say(str(exc))
            log.close()
            return 1
        log.say("  请打开三列角色一览，选择全部并保持上次排序。")
        if args.repair:
            log.say("  只补采角色，账号强化可单独采集。")
    else:
        log.say("  扫描角色：读取账号角色的名字、头像，以及一专、二专的开放情况和当前练度。")
        log.say("  请先把游戏停在主界面底部的「角色」页（角色一览）。扫描只查看角色和相关页签。")
        if chars.reset_note:
            log.say("  " + chars.reset_note)
        log.say(f"  已有 {len(chars.sightings)} 张账号头像。扫描耗时取决于角色数量和模拟器响应速度。")
        log.say("  优先匹配头像，再结合本名、属性、职能和已确认的同名版本判断。")
    if not account_only:
        import cv2
        cv2.setNumThreads(1)
    if not args.alpha_only and not ocr.available(low_cpu=not account_only):
        log.say(f"  × 文字识别（OCR）没装好：{ocr.why_missing()}")
        log.close()
        return 1
    if not args.yes and not console.yes("  准备好了吗？", True):
        log.close()
        return 0
    try:
        dev = Device.open(log)
    except DeviceError as e:
        log.say(f"  × 连不上模拟器：{e}")
        log.close()
        return 1
    d = dev.describe()
    log.say(f"  已连接 {d['serial']}（{d['size'][0]}×{d['size'][1]}），截图：{d['screenshot']}，触摸：{d['touch']}")
    log.event("device", **d)
    if not dev.can_touch:
        log.say("  × MuMu 触摸接口连接失败。请确认模拟器已启动、设备选择正确，再重试。")
        dev.close()
        log.close()
        return 1
    stop = StopFlag()
    watcher = HotkeyWatcher(stop, key).start()
    log.say(f"  紧急停止：{'随时按 ' + key + '（在哪个窗口按都行），或' if watcher.active else ''}{'点界面上的「停止」' if os.environ.get('LNPCR_GUI') else '在这个窗口按 Ctrl+C'}。")
    log.say("")
    book = PageBook(paths.PROJECT_ROOT / "assets" / "pages")
    human = Human(dev, HumanParams.from_dict(cfg.get("human")), stop, idle=False)
    flow = RosterScan(dev, book, human, log, stop, chars, max_chars=max(1, args.max))
    code = 0
    try:
        if args.alpha_only:
            from longniang_pcr.vision import alpha_scan
            if args.from_growth:
                flow.open_alpha_lobby()
            try:
                result = alpha_scan.collect(paths.PROJECT_ROOT, flow)
            except ValueError as exc:
                raise Halt(str(exc)) from exc
            log.say(f"  已采集阿尔法，点亮 {len(result['active_ids'])} 个节点。")
        elif args.growth_only:
            flow.account(standalone=True)
        else:
            res = flow.run("resume" if args.resume else "repair" if args.repair else "full")
            log.say("")
            log.say(f"  ✓ 看了 {res['count']} 个角色：读出本名 {res['read']} 个，头像第一次见的 {res['new']} 个。用时 {res['seconds'] / 60:.1f} 分钟，点了 {res['taps']} 下。")
            if not res["done"]:
                code = 1
                log.say("  补采未完成，请重试。" if args.repair else "  本轮尚未完成，可选择「继续上次扫描」。")
            if res["unread"]:
                log.say(f"  有 {res['unread']} 个角色的名字没读出来、或者读出来的字名单里没有（第 {'、'.join(str(n) for n in flow.unread[:20])} 个）：已保留头像，最终识别结果见下方汇总。")
            if pending := res["unique_pending"]:
                log.say(f"  {len(pending)} 个角色的专武状态或等级未完全核实，可选择「补采未确认项」。")
                for entry in pending:
                    which = "、".join("一专" if slot == "1" else "二专" for slot in entry["slots"])
                    log.say(f"    {entry['character']}　{which}")
            log.say("  游戏停在最后一个角色的强化页，按左上角的返回就回到列表。")
            got = wiki.apply_icons(chars, book_path().parent, log.say)      # 资料站的头像已经下过的话，马上拿来分版本
            log.event("wiki_icons", **{k: v for k, v in got.items() if k != "sight"}, sight=got["sight"])
            if not got["calibrated"]:
                st = chars.resolve_sightings()
                log.say(f"  现在头像库里 {st['total']} 张头像：{st['named']} 张已经定下全名，"
                        f"{st['split']} 张只知道本名，{st['unread']} 张未识别。")
                if st["split"] or st["unread"]:
                    log.say("  可在「其他 → 更新角色资料」补充名单和头像，再用「重新解析角色版本」复核已有记录。")
    except Stopped as e:
        code = 1
        log.say(f"\n  已停止：{e}。")
        if not account_only:
            log.say("  已停止，可再次补采。" if args.repair else "  已停止，保存后可选择「继续上次扫描」。")
        log.event("stopped", why=str(e), read=flow.count)
    except Halt as e:
        log.say(f"\n  停下了：{e}")
        if not account_only:
            log.say(f"  本次已查看 {flow.count} 个角色，扫描中断。请检查当前画面和下方记录中的截图。")
        log.event("halt", why=str(e), read=flow.count)
        log.dump_recent("halt")
        code = ALPHA_INCOMPLETE if args.alpha_only else 1
    except KeyboardInterrupt:
        code = 1
        log.say("\n  已停止（Ctrl+C）。")
    except DeviceError as e:
        log.say(f"\n  × 设备出错：{e}")
        code = 1
    except Exception as e:  # noqa: BLE001
        log.crash(e, read=flow.count)
        code = 1
    finally:
        if not account_only and not chars.save():
            log.say(f"  角色记录保存失败。{chars.error}")
            code = 1
        watcher.close()
        dev.close()
    log.say(f"  记录和截图在：{log.dir}")
    log.close()
    return code


if __name__ == "__main__":
    sys.exit(main())
