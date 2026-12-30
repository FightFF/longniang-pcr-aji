"""首次设置：第一次用的时候做一遍——看运行环境、模拟器、挂机要用的几样行不行，最后扫描一次角色。

把原来散着的几项合在这里（2026-11-17 晚用户定的“一次性但必要的内容写到一起，下载好后一次解决”；2026-11-24 深夜做的）：
中文路径测试、连接测试、触摸测试、挂机体检 → 这里的 ①②③，只留“能不能用”，哪项不行直接说怎么改，不写长报告；
本地读角色 → ④（也就是界面上的「扫描练度」）。
前三步不点游戏，④ 扫描角色和账号强化。做完在 data/learned/first_run.json 记一笔，界面上就不再显示这一项；
想重做：龙娘pcr.exe setup。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np

import _common  # noqa: F401
from longniang_pcr import afk as AFK, config, console, imgio, notify as NT, ocr, paths
from longniang_pcr.device.device import Device, DeviceError
from longniang_pcr.runlog import RunLog
from longniang_pcr.vision.pages import PageBook, to_norm

WANT_SIZE = (1920, 1080)
MODEL_ARCHIVE = Path("data/learned/journey-independent.zip")
# 游戏里要玩家自己改的一项设置（2026-11-26 用户让加的提醒；工具不去碰游戏的设置）
JOIN_ANIM_TIP = ("游戏里有一项设置请你自己改一下（只用改一次，游戏会记住）：",
                 "  黎明界迷宫的「角色加入动画」设成「不播放」——进到迷宫的地图以后，点右上角的「菜单」→「设定」→ 选「不播放」→「关闭」。",
                 "  开着的话每加入一名角色都要多播一段动画，既慢，那段画面工具也不一定认得出来。")


def flag_path():
    return paths.PROJECT_ROOT / "data" / "learned" / "first_run.json"


def done() -> bool:
    try:
        return bool(json.loads(flag_path().read_text(encoding="utf-8")).get("done"))
    except Exception:  # noqa: BLE001
        return False


def mark_done(checks: dict[str, Any], how: str = "ran") -> None:
    p = flag_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"done": True, "when": time.strftime("%Y-%m-%d %H:%M:%S"), "how": how, "checks": checks}, ensure_ascii=False, indent=1), encoding="utf-8")


def retry_optional() -> bool:
    """重试安装缺失的依赖，再用新的 Python 进程检查 OCR 是否可用。"""
    import subprocess

    try:
        import setup_env

        setup_env.ensure(retry_optional=True)
        code = "import sys; sys.path.insert(0, sys.argv[1]); from longniang_pcr import ocr; raise SystemExit(0 if ocr.available() else 1)"
        return subprocess.call([sys.executable, "-c", code, str(paths.PROJECT_ROOT)]) == 0
    except Exception:  # noqa: BLE001
        return False


def check_env(say: Any, work: Any) -> dict[str, Any]:
    """① 运行环境：检查中文路径读写、OCR 与本地资源。"""
    out: dict[str, Any] = {}
    try:
        f = work / "中文路径测试.png"
        img = np.full((40, 60, 3), 200, np.uint8)
        imgio.imwrite(f, img)
        back = imgio.imread(f)
        out["path"] = back is not None and back.shape == img.shape
    except Exception as e:  # noqa: BLE001
        out["path"], out["path_err"] = False, f"{type(e).__name__}: {e}"
    say("      " + ("✓ 项目文件夹（路径里有中文）读写图片正常。" if out["path"] else
                    f"× 在项目文件夹里读写图片出错（{out.get('path_err', '读回来的不对')}）：把整个文件夹挪到路径短一点、没有特殊符号的地方再试。"))
    out["ocr"] = ocr.available()
    if not out["ocr"]:                               # 第一次装的时候没装上（多半是网络）：这里再试着装一次
        say("      读字的组件（OCR）没装好，再试着装一次（要联网，一两分钟）……")
        out["ocr"] = retry_optional()
    say("      " + ("✓ 读字的组件（OCR）可用。" if out["ocr"] else
                    f"× 读字的组件还是没装上（{ocr.why_missing()}）：认不了角色和敌人的名字。检查网络（需要的话开着代理），"
                    "然后在这个文件夹里打开命令行运行 龙娘pcr.exe setup 再做一遍。"))

    missing_models = [] if (paths.PROJECT_ROOT / MODEL_ARCHIVE).is_file() else [MODEL_ARCHIVE.as_posix()]
    out["models"], out["missing_models"] = not missing_models, missing_models
    if missing_models:
        say(f"      × L1/L2 模型缺失（{'、'.join(missing_models)}），请确认安装包完整。")
    else:
        say("      ✓ L1/L2 模型文件齐备。")

    out["portraits"] = (paths.PROJECT_ROOT / "data" / "learned" / "portraits.json").is_file()
    say("      " + ("✓ 本地头像库已就绪。" if out["portraits"] else
                    "· 尚未建立本地头像库，建议点「更新角色资料」或扫描角色补齐"))

    out["growth"] = (paths.PROJECT_ROOT / "data" / "learned" / "account_growth.json").is_file()
    if not out["growth"]:
        say("      · 尚未采集账号强化（公主骑士/职能精通），首次扫描角色时会自动一并采集")

    try:
        from longniang_pcr import mzq_service

        status = mzq_service.mzq_status(paths.PROJECT_ROOT)
    except Exception as e:  # noqa: BLE001
        status = {"available": False, "reason": f"{type(e).__name__}: {e}"}
    out["mzq"] = status
    if status["available"]:
        say(f"      ✓ 独立 MZQ 资源已就绪（来源：{status['source']}），可在界面「基础选项」中按需开启。")
    else:
        say(f"      · 未检测到独立 MZQ 资源（默认纯离线运行，不受影响；如需开启试打裁决，可将独立 MZQ 资源包放入 {paths.mzq_dir()}）。")
    return out


def prepare_mzq(say: Any) -> None:
    import_hint = "可把 MZQ 压缩包放进项目的「导入」文件夹，再到「其他 → MZQ 资源」本地导入。"
    say("  MZQ 试打裁决是可选项。可以现在联网准备，也可以稍后本地导入。")
    say("  " + import_hint)
    if not console.yes("  现在从官方 GitHub（cc004/PCRCalculator，约 142 MB，非商业及源码共享许可证）下载 MZQ 并初始化数据库吗？", False):
        say("  以后可在「其他 → MZQ 资源」下载或导入。纯离线运行时，取消勾选「启用 MZQ 试打裁决」即可。")
        return

    try:
        from tools import mzq_manager

        result = mzq_manager.download_official(say=say)
        if not result.get("ok"):
            raise RuntimeError(result.get("reason") or "官方下载失败")
        say("  正在准备 MZQ 数据库……")
        db_result = mzq_manager.download_database(target_dir=result.get("target_dir"), say=say)
        if not db_result.get("ok"):
            raise RuntimeError(db_result.get("reason") or "MZQ 数据库初始化失败")
        say("  官方 MZQ 与数据库已准备。")
    except (Exception, KeyboardInterrupt) as exc:  # noqa: BLE001
        detail = "已取消" if isinstance(exc, KeyboardInterrupt) else str(exc)
        say(f"  MZQ 准备未完成（{detail}），继续首次设置。{import_hint}")


def check_device(say: Any, log: RunLog) -> tuple[dict[str, Any], Any]:
    """② 模拟器：连得上、分辨率对、截得到图、点得了；顺便看一眼“整张图找字”读不读得回字。返回（结果, 截到的图）。"""
    out: dict[str, Any] = {"connected": False}
    try:
        dev = Device.open(log)
    except DeviceError as e:
        say(f"      × 连不上模拟器：{e}")
        say("        先把 MuMu 模拟器和游戏开起来，再点一次「首次设置」。MuMu 的设置里要开着“ADB 调试 / 开发者选项里的 USB 调试”。")
        return out, None
    img = None
    try:
        out["connected"] = True
        info = dev.describe()
        w, h = dev.size
        out.update(size=[w, h], screenshot=info.get("screenshot"), touch=info.get("touch"))
        say(f"      ✓ 连上了：{info.get('serial')}，截图用{info.get('screenshot')}，触摸用{info.get('touch')}。")
        out["size_ok"] = (w, h) == WANT_SIZE
        say("      " + (f"✓ 分辨率 {w}×{h}。" if out["size_ok"] else
                        f"× 分辨率是 {w}×{h}，要 {WANT_SIZE[0]}×{WANT_SIZE[1]}：MuMu 右上角菜单 → 设置中心 → 显示 → 选 1920×1080（平板版 / 自定义都行），重启模拟器。"))
        img = dev.screenshot()
        out["shot_ok"] = img is not None and float(np.asarray(img).std()) > 2.0
        say("      " + ("✓ 截得到画面。" if out["shot_ok"] else "× 截到的画面是一片纯色：模拟器是不是最小化了、或者还在启动？把它打开放着再试。"))
        out["touch_ok"] = bool(getattr(dev, "can_touch", False))
        say("      " + ("✓ 触摸接口可用。" if out["touch_ok"] else "× 没有能用的触摸接口：工具点不了游戏。把 MuMu 更新到最新版再试；还不行把这次的记录给我。"))
        if out["shot_ok"]:
            log.shot(img, "first_run", png=True)
    finally:
        dev.close()
    return out, img


def check_reading(say: Any, img: Any) -> dict[str, Any]:
    """②（续）认不认得出现在的画面、“整张图找字”读不读得回字（挂机时自己走回迷宫、读战利品的名字靠它）。"""
    out: dict[str, Any] = {}
    if img is None:
        return out
    try:
        res = PageBook(paths.PROJECT_ROOT / "assets" / "pages").recognize(img)
        out["page"] = res.page if res.known else None
        say("      " + (f"✓ 现在的画面认得：{res.name}。" if res.known else "· 现在的画面不是黎明界迷宫里的页面（没关系，只是告诉你一声）。"))
    except Exception as e:  # noqa: BLE001
        out["page_err"] = f"{type(e).__name__}: {e}"
    if ocr.available():
        items = ocr.read_items_or_none(to_norm(img))
        note = ocr.items_problem()
        out["items"], out["items_note"] = (len(items) if items is not None else None), note
        if items:
            say(f"      ✓ 整张图找字：读到 {len(items)} 段（比如“{items[0][0][:12]}”）。")
        elif note:
            say(f"      × 整张图找字没读成：{note}。走格子、打战斗不受影响；挂机时“换日 / 掉线以后自己走回迷宫”和“读战利品清单上的名字”会受影响。把这次的记录给我。")
        else:
            say("      · 整张图找字：这个画面上一段字都没读到（画面上本来没字的话是正常的）。")
    return out


def check_afk(say: Any, cfg: dict[str, Any]) -> dict[str, Any]:
    """③ 挂机要用的：运行期间不让电脑睡眠、右下角的通知。"""
    out: dict[str, Any] = {}
    out["keep_awake"] = AFK.keep_awake(True)
    AFK.keep_awake(False)
    say("      " + ("✓ 运行期间不让电脑自己睡眠：管用（屏幕照样可以关）。" if out["keep_awake"] else
                    "× 不让电脑睡眠在这台电脑上不管用：挂机前自己把 Windows 的“睡眠”改成“从不”。"))
    out["toast"] = NT.toast("龙娘PCR·阿吉魔改版 · 首次设置", "这是一条测试通知：看到它，说明跑完 / 停下的时候你能收到。") if bool(cfg.get("notify", True)) else None
    say("      " + ("· 通知在设置里关着（notify: false），没有发。" if out["toast"] is None else
                    "✓ 右下角发了一条测试通知。没看到的话，多半是 Windows 的“请勿打扰”开着——不影响别的，只是跑完没有提醒。" if out["toast"] else
                    "× 通知没发出去。不影响别的，只是跑完没有提醒。"))
    return out


def main() -> int:
    console.setup()
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip", action="store_true", help="不做，只记一笔“已经弄好了”，界面上不再显示这一项")
    ap.add_argument("--no-scan", action="store_true", help="不问要不要扫描角色")
    ap.add_argument("--no-mzq-setup", action="store_true", help="跳过 MZQ 准备引导")
    args = ap.parse_args()
    if args.skip:
        mark_done({}, "skipped")
        print("\n  好，记下了：首次设置不再显示。以后想做一遍：在这个文件夹里打开命令行，运行 龙娘pcr.exe setup。")
        return 0
    cfg = config.load()
    log = RunLog("first_run")
    say = log.say
    checks: dict[str, Any] = {}
    say("")
    say("  首次设置：看一遍运行环境、模拟器、挂机要用的几样行不行，最后扫描一次角色。前三步不点游戏，一分钟左右。")
    say("")
    say("  [1/4] 运行环境")
    checks["env"] = check_env(say, log.dir)
    say("  [2/4] 模拟器（MuMu 要开着，游戏开不开都行）")
    checks["device"], img = check_device(say, log)
    checks["reading"] = check_reading(say, img)
    say("  [3/4] 挂机要用的")
    checks["afk"] = check_afk(say, cfg)
    d = checks["device"]
    good = bool(checks["env"].get("path") and d.get("connected") and d.get("size_ok") and d.get("shot_ok") and d.get("touch_ok"))
    log.event("first_run", ok=good, **checks)
    say("")
    if not good:
        say("  ! 请先解决上面项目路径或模拟器的问题，再点一次「首次设置」。这一次先不记“做完了”。")
        say(f"  记录在：{log.dir}")
        log.close()
        return 1
    say("  ✓ 环境和模拟器的必检项已通过。" + ("" if checks["env"].get("ocr") else "（读字的组件没装好那一条，建议先处理。）"))
    say("")
    if not args.no_mzq_setup and not checks["env"].get("mzq", {}).get("available"):
        prepare_mzq(say)
        say("")
    for line in JOIN_ANIM_TIP:
        say("  " + line)
    say("")
    say("  [4/4] 扫描练度：会依次扫描角色、专武、公主骑士强化、职能精通和阿尔法节点，结果保存在本地。以后可在界面上再点一次「扫描练度」。")
    scan = None
    if not args.no_scan:
        if console.yes("  现在扫描吗？要先把游戏停在主界面底部的「角色」页（角色一览）。", True):
            log.close()
            mark_done(checks)                        # 前三步已经过了：先记上，扫描中途停了也不用从头来
            import scan_chars

            scan = scan_chars.main()
            print("\n  首次设置做完了。" + ("" if scan == 0 else "这次采集有未完成的项目，请按上方提示补扫。"))
            return 0
        say("  好，这一次不扫。之后把游戏停到「角色」页，在界面上点「扫描练度」。")
    mark_done(checks)
    say("  首次设置做完了，界面上不再显示这一项。")
    say(f"  记录在：{log.dir}")
    log.close()
    return 0


if __name__ == "__main__":
    code = main()
    console.pause()
    sys.exit(code)
