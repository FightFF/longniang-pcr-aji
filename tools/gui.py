"""图形界面。黎明界迷宫的常用选项在主卡片里，低频操作收进折叠区。

双击“龙娘pcr.exe”以后弹出一个窗口，没有黑窗口：最上面一行写着现在在干什么，下面是各项功能的按钮
（带【正式】【测试】【一次性】标签）；想看完整的输出点「详细输出」展开。工具提问时，问题显示在那一行上，旁边有回答用的按钮。

做法：在本机开一个只有自己能连的小网页（127.0.0.1，带一次性的口令），用 Edge 的“应用窗口”方式打开——看起来就是一个普通窗口，
不用装任何额外的东西。每一项功能还是原来那个脚本，这里只是替你启动它（不弹黑窗口）、把它打印的字搬到窗口里、把你点的按钮和输入转给它。
后台没有窗口，所以什么时候退出全看界面：关掉界面窗口 → 正在跑的功能先让它停下 → 后台退出。
很久收不到界面的消息（窗口没了却没打招呼）也一样退出，不会留一个看不见的东西在后面点游戏。
"""
from __future__ import annotations

import codecs
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from collections.abc import Iterable
from contextlib import contextmanager
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import psutil

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from longniang_pcr import openings, paths  # noqa: E402
from tools import mzq_manager, update  # noqa: E402

MAX_LINES = 6000
LOGO = ROOT / "assets" / "logo_256.png"
SILENT_S = 180.0          # 这么久收不到界面的消息，就当界面窗口没了（窗口最小化时浏览器最慢一分钟才问一次，所以不能设太短）
RESTART_WAIT_S = 5.0      # 重置好了以后等界面来叫“重新打开”，最多等这么久
STOP_WAIT_S = 2.0         # 退出时先给正在跑的功能一点时间落盘
# 每一项在界面上多出来的小选项： (名字, 种类, 默认值, 标签)
# 所有勾选项默认关闭，公会默认是「刷分」。
OPTIONS: dict[str, list[tuple[str, str, Any, str]]] = {
    # 循环采集在最终首领前撤退，使用门票则打完结算。分数线只在使用门票时生效。
    "15": [("guild", "select", "", "公会"),
           ("spend", "check", False, "使用门票"),
           ("retreat_loop", "check", False, "循环采集（到最终首领前撤退）"),
           ("collect_laps", "number", 2, "采集几局"),
           ("laps", "number", 1, "打几局"), ("settle", "number", 0, "到多少分才结算（0 = 不看分数）"),
           ("resume", "check", False, "接着打进行中的一局"),
           ("equip", "check", False, "编完队自动装备特别装备"),
           ("recover", "check", False, "换日 / 掉线后自己走回迷宫"),
           ("mzq", "check", True, "启用 MZQ 试打裁决（需独立 MZQ 资源）"),
           ("marks1", "check", False, "区域 1 凑齐双印记"),
           ("shop2", "check", False, "区域 2 绕店走极难"),
           ("boss3", "check", False, "区域 3 首领限一队"),
           ("ex4", "check", False, "区域 4 走双极难")],
}
OPTION_TIPS = {
    "guild": "默认「刷分」，自动挑平均估分最高的公会。也可手动指定十个公会之一。",
    "spend": "击败最终首领并结算，每成功结算一局消耗 1 张门票。每次需重新勾选。两种模式都不勾时，停在最终首领前。",
    "retreat_loop": "到最终首领前无报酬撤退，核对退票后自动开下一局，用于连续采集战斗记录。与使用门票互斥，每次需重新勾选。",
    "collect_laps": "循环采集要完整走到最终首领前的局数。中途提前撤退不计入。",
    "laps": "使用门票时，计划成功结算的局数。",
    "settle": "使用门票时生效。到最终首领前估分未达该值就撤退重打，不耗门票、不计局数。填 0 直接打首领结算。",
    "resume": "游戏已有一局时，从当前地图接手，遇重开条件仍会撤退。不勾则停下，保留原局。每次需重新勾选。",
    "equip": "编完队后点「特别装备 → 自动装备」。想保留手动配好的装备时，请勿勾选。",
    "recover": "挂机遇每日 5 点换日或掉线时，自动从标题页返回迷宫继续。不勾则停下等待。",
    "mzq": "默认开启，未检测到独立 MZQ 资源时会自动降级为纯离线 L1/L2。启用后默认限制 MZQ 使用 2 个 CPU 线程，"
           "独立进程约占 0.5–1 GB 内存。极难战和 BOSS 试打单次约 3–10 秒，预计综合胜率提升约 2%–5%。",
    "marks1": "区域 1 第 2、4 列的两个印记格无法全部踩到就撤退重开。不耗门票，重开上限放宽至 20 次。",
    "shop2": "区域 2 没有既绕开商店又经过极难的路线就撤退重开。不耗门票，重开上限放宽至 20 次。",
    "boss3": "区域 3 首领只用一队挑战，失败就撤退重开。不勾则战败后自动加队接力。",
    "ex4": "区域 4 的两个极难无法同时走到就撤退重开。不勾则只打可达的极难。",
}
PREFS_V = 2               # 界面记住的选项是哪一套默认值下面记的（2 = 2026-11-25：开关默认都关、公会默认刷分）。对不上的旧记录不用
NEVER_REMEMBER = ("spend", "retreat_loop", "resume")  # 每次都要重新填 / 勾
# 这几个选项的默认值跟着 config/settings.json 走：(选项名, walk 里的键)
FROM_SETTINGS = (("guild", "guild"), ("laps", "laps"), ("equip", "auto_equip"), ("recover", "recover"))
MZQ_IMPORT = "mzq_import"
MZQ_DOWNLOAD = "mzq_download"
MZQ_DOWNLOAD_DB = "mzq_download_db"
GROUPS = (("黎明界迷宫", ("15",)), ("其他", ("16", "17", "6", "8")))
EXPORT = "6"              # 「导出排查包」
RESET = "8"               # 清除测试分支记录，保留账号名单和设置
FIRST_RUN = "9"           # 「首次设置」：不在上面的分组里——只在还没做过的时候，在界面最上面单独显示一张卡片
UPGRADE = "upgrade"
GUI_KEYS = {UPGRADE, FIRST_RUN, MZQ_IMPORT, MZQ_DOWNLOAD, MZQ_DOWNLOAD_DB, *(key for _, keys in GROUPS for key in keys)}


def first_run_needed(root: Path = ROOT) -> bool:
    """还没做过「首次设置」（做过、或者点过“已经弄好了”，会在 data/learned/first_run.json 里记一笔）。"""
    try:
        return not bool(json.loads((root / "data" / "learned" / "first_run.json").read_text(encoding="utf-8")).get("done"))
    except Exception:  # noqa: BLE001
        return True


def build_cmd(key: str, items: dict[str, tuple], opts: dict[str, Any], python: str = sys.executable) -> list[str]:
    """界面上点了某一项 → 要运行的命令。opts 是那一项的小选项。"""
    if key not in GUI_KEYS:
        raise KeyError(key)
    if key == UPGRADE:
        tag = opts.get("tag")
        if not isinstance(tag, str) or not update.parse_version(tag) or not tag.endswith("-aji"):
            raise ValueError("无效更新版本")
        return [python, str(TOOLS / "update.py"), "--yes", "--target=" + tag]
    if key == RESET:
        confirmed = ["--yes"] if opts.get("confirm_clear") is True else []
        return [python, str(TOOLS / "reset.py"), "--tag-scoring", *confirmed]
    if key == EXPORT:
        return [python, str(TOOLS / "export_report.py")]
    if key == MZQ_IMPORT:
        return [python, str(TOOLS / "mzq_manager.py"), "--import"]
    if key == MZQ_DOWNLOAD:
        return [python, str(TOOLS / "mzq_manager.py"), "--download", "--yes"]
    if key == MZQ_DOWNLOAD_DB:
        return [python, str(TOOLS / "mzq_manager.py"), "--download-db"]
    cmd = [python, str(TOOLS / items[key][0])]
    if key == "16" and opts.get("scan_mode") in ("resume", "repair"):
        cmd.append("--" + opts["scan_mode"])
    elif key == "16" and opts.get("alpha_only") is True:
        cmd.append("--alpha-only")
    elif key == "16" and opts.get("growth_only") is True:
        cmd.append("--growth-only")
    elif key == "16" and opts.get("reparse") is True:
        cmd.append("--reparse")
    if key == FIRST_RUN and opts.get("skip") is True:      # “已经弄好了，不再显示”：只记一笔，什么都不做
        cmd.append("--skip")
    if key == "15":
        cmd += ["--tier", "2", "--no-report", "--auto", "--mzq" if opts.get("mzq", True) else "--no-mzq"]
        if opts.get("guild") in guild_choices():
            cmd += ["--guild", opts["guild"]]
        if opts.get("resume") is True:          # 只有明确勾了才带：不带的话，游戏里有进行中的一局就停下、不动它
            cmd.append("--resume")
        if opts.get("retreat_loop") is True:
            cmd.append("--retreat-loop")
            try:
                cmd += ["--laps", str(max(1, min(50, int(opts.get("collect_laps") or 2))))]
            except (TypeError, ValueError):
                pass
        if opts.get("spend") is True:           # 只有明确勾了「使用门票」才带
            cmd.append("--spend")
            if "laps" in opts:
                try:
                    cmd += ["--laps", str(max(1, min(50, int(opts["laps"]))))]
                except (TypeError, ValueError):
                    pass
            try:
                settle = max(0, min(999999, int(opts.get("settle") or 0)))
            except (TypeError, ValueError):
                settle = 0
            if settle > 0:
                cmd += ["--settle", str(settle)]
        for name, flag in (("marks1", "--marks-reroll"), ("shop2", "--shop-reroll"),
                           ("boss3", "--boss3-single"), ("ex4", "--ex4-reroll")):
            if opts.get(name) is True:
                cmd.append(flag)
        if isinstance(opts.get("recover"), bool):
            cmd.append("--recover" if opts["recover"] else "--no-recover")
        if isinstance(opts.get("equip"), bool):
            cmd.append("--equip" if opts["equip"] else "--no-equip")
    return cmd


_STAMP = re.compile(r"^\s*\[\d\d:\d\d:\d\d\]\s*")
# 从功能脚本打印的字里认几样东西，显示成状态行下面那排小标签
_FACTS = (("reset", re.compile(r"^(重置好了)")), ("laps", re.compile(r"这次连续打 (\d+) 局")), ("lap", re.compile(r"^—— 第 (\d+) 局")),
          ("restarts", re.compile(r"^—— 重开第 (\d+) 次")), ("area", re.compile(r"区域 (\d) 一共 \d+ 列")),
          ("score", re.compile(r"(最终分数是 [\d,]+|续打估分下限是 [\d,]+|结算实得 [\d,]+ 分|结算分未能核实)")))


MASTERY_ROLES = {
    "attack": "攻击型", "break": "破防型", "buff": "增益型", "debuff": "减益型",
    "support": "强化型", "heal": "治疗型", "tank": "坦克型", "jam": "干扰型",
}
MASTERY_DEFAULT = (5, 3)


def _settings_document(path: Path) -> dict[str, Any]:
    try:
        document = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    if not isinstance(document, dict) or not isinstance(document.get("mastery", {}), dict):
        raise ValueError("设置文件或职能强化格式不正确。")
    return document


def _valid_mastery(value: Any) -> bool:
    return (isinstance(value, list) and len(value) == 2
            and all(type(n) is int for n in value)
            and 0 <= value[0] <= 5 and 0 <= value[1] <= 5
            and (value[0] != 0 or value[1] == 0))


def mastery_fields(root: Path) -> list[dict[str, Any]]:
    saved = _settings_document(root / "config" / "settings.json").get("mastery", {})
    return [
        {"key": key, "name": name, "value": saved[key] if _valid_mastery(saved.get(key)) else MASTERY_DEFAULT}
        for key, name in MASTERY_ROLES.items()
    ]


def save_mastery(root: Path, changes: Any) -> None:
    if not isinstance(changes, dict) or not changes:
        raise ValueError("请填写职能强化。")
    for key, value in changes.items():
        if key not in MASTERY_ROLES or not _valid_mastery(value):
            raise ValueError(f"{MASTERY_ROLES.get(key, key)}：等级和星数限 0–5，未强化须为 0 星。")
    path = root / "config" / "settings.json"
    document = _settings_document(path)
    document.setdefault("mastery", {}).update(changes)
    _write_settings(path, document)


def _write_settings(path: Path, document: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=".settings-", suffix=".tmp", delete=False) as stream:
            pending = Path(stream.name)
            json.dump(document, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        pending.replace(path)
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)


def opening_settings(root: Path) -> dict[str, Any]:
    document = _settings_document(root / "config" / "settings.json")
    fixed = document.get("guild_picks", {})
    if not isinstance(fixed, dict):
        raise ValueError("公会开局设置格式不正确。")
    options = openings.pools(root)
    recommended = openings.defaults(root, options, document.get("mastery", {}))
    return {"mode": openings.mode(document), "options": options, "defaults": recommended, "fixed": fixed}


def save_opening(root: Path, changes: Any) -> None:
    mode = changes.get("mode") if isinstance(changes, dict) else None
    if mode not in ("auto", "select"):
        raise ValueError("请选择开局模式。")
    path = root / "config" / "settings.json"
    document = _settings_document(path)
    if mode == "select":
        guild, names = changes.get("guild"), changes.get("names")
        options = openings.pools(root)
        if not isinstance(guild, str) or guild not in options:
            raise ValueError("请选择公会。")
        if names is not None and (not isinstance(names, list) or len(names) != 3
                or not all(isinstance(name, str) and name in options[guild] for name in names)
                or len(set(names)) != 3):
            raise ValueError("请选择三名不同的公会角色。")
        fixed = document.setdefault("guild_picks", {})
        if not isinstance(fixed, dict):
            raise ValueError("公会开局设置格式不正确。")
        if names is None:
            fixed.pop(guild, None)
        else:
            fixed[guild] = names
    document["opening_mode"] = mode
    _write_settings(path, document)


def settings_walk(root: Path) -> dict[str, Any]:
    """config/settings.json 里 walk 那一段（读不了就当没有）：界面上公会、局数和两个基础开关的默认值跟着它。"""
    try:
        d = json.loads((Path(root) / "config" / "settings.json").read_text(encoding="utf-8-sig"))
        return d.get("walk") if isinstance(d.get("walk"), dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def guild_choices() -> list[str]:
    """界面上「公会」下拉里的选项：十个公会，前面是自动挑选公会的「刷分」。"""
    try:
        sys.path.insert(0, str(ROOT)) if str(ROOT) not in sys.path else None
        from longniang_pcr import guilds as GD

        return [GD.SCORE] + list(GD.NAMES)
    except Exception:  # noqa: BLE001
        return []


def default_guild(root: Path) -> str:
    """没选过的时候下拉里停在哪：设置里写了 walk.guild 就是它；没写返回空串——那就停在第一个（「刷分」）。"""
    return str(settings_walk(root).get("guild") or "")


MAX_RUNS_SHOWN = 2000     # 「运行记录」最多列这么多次（新的在前）。


def run_records(root: Path) -> list[dict[str, str]]:
    """新任务逐局展示，旧记录和没有通关的任务仍展示整份小结。"""
    try:
        dirs = sorted(paths.tag_scoring_runs_dir(root).iterdir(), key=lambda d: d.name, reverse=True)
    except OSError:
        return []
    out = []
    for d in dirs:
        if len(out) >= MAX_RUNS_SHOWN:
            break
        if not d.is_dir():
            continue
        try:
            text = (d / "summary.txt").read_text(encoding="utf-8")[:3000].strip()
        except (OSError, UnicodeError):
            text = ""
        start = len(out)
        for record in sorted(d.glob("clear-*.txt"), reverse=True):
            try:
                when, head, detail = record.read_text(encoding="utf-8").strip().split("\n", 2)
            except (OSError, ValueError):
                continue
            out.append({"name": f"{d.name}/{record.stem}", "when": when, "head": head, "text": detail})
            if len(out) >= MAX_RUNS_SHOWN:
                break
        if len(out) > start:
            if text:
                out[start]["text"] += "\n\n【任务小结】\n" + text
            continue
        if not text:
            continue
        m = re.match(r"(\d{4})(\d\d)(\d\d)-(\d\d)(\d\d)", d.name)
        when = f"{m.group(1)}-{m.group(2)}-{m.group(3)} {m.group(4)}:{m.group(5)}" if m else d.name
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        head = next((ln.split("：", 1)[1] for ln in lines if ln.startswith("怎么结束的：")), lines[0] if lines else "")
        out.append({"name": d.name, "when": when, "head": head[:60], "text": text})
    return out


def stats(root: Path) -> dict[str, Any]:
    """统计面板：各公会的成绩、运行记录——只有这两样（2026-11-25 用户定的）。
    饰品和战利品的账、输出角色的比重、真机上打赢过的队，工具自己照样记、照样用，只是不往界面上放。读不了的那一块就空着。"""
    out: dict[str, Any] = {"guilds": [], "runs": run_records(root)}
    try:
        sys.path.insert(0, str(ROOT)) if str(ROOT) not in sys.path else None
        from longniang_pcr import guilds as GD

        out["guilds"] = GD.GuildBook(paths.tag_scoring_data_dir(root) / "guilds.json").table()
    except Exception:  # noqa: BLE001
        pass
    return out


_WHY = ("停下了", "已停止", "× ", "×", "！", "! ")

# MuMu 原生库直接写子进程 stdout。只过滤完整的坐标调试行，保留异常及交互提示。
_MUMU_COORD = re.compile(
    r"\s*(?:(?:(?:before|after)\s+convert\s*:\s*)?x_point:\s*-?\d+,\s*y_point:\s*-?\d+"
    r"|(?:before convert:\s*)?x:\s*-?\d+,\s*y:\s*-?\d+,\s*width:\s*\d+,\s*height:\s*\d+,\s*rotation:\s*-?[\d.]+"
    r"(?:,\s*product_major:\s*\d+)?|product_major:\s*\d+),?\s*", re.I)


def child_python(python: str = sys.executable) -> str:
    """功能脚本用带控制台的 python.exe 来跑（不显示窗口）：界面自己是 pythonw 时，旁边那个 python.exe 才是对的。"""
    p = Path(python)
    if p.name.lower() == "pythonw.exe" and p.with_name("python.exe").exists():
        return str(p.with_name("python.exe"))
    return python


class Job:
    def __init__(self, name: str, key: str, proc: subprocess.Popen, stop_file: Path):
        self.name, self.key, self.proc, self.stop_file = name, key, proc, stop_file
        self.started = time.time()
        self.ended: float | None = None
        self.stop_asked: float | None = None


def mzq_processes(root: Path) -> list[psutil.Process]:
    """按实际可执行文件路径识别本龙娘的 MZQ，包括本机暂存的副本。"""
    directories = {root / "mzq", paths.runtime_dir(create=False) / "mzq"}
    if local := os.environ.get("LOCALAPPDATA"):
        directories.add(Path(local) / paths.RUNTIME_NAME / "mzq")
    directories = {directory.resolve() for directory in directories}
    # 额外配置的目录只匹配 MZQ 实际选用的那个程序。
    from longniang_pcr.mzq_service import mzq_status

    status = mzq_status(root)
    configured = Path(status["dir"]) / "PCRCalculatorServer.exe" if status["available"] else None
    result = []
    for process in psutil.process_iter(["name", "exe"]):
        if (process.info["name"] or "").casefold() != "pcrcalculatorserver.exe" or not process.info["exe"]:
            continue
        try:
            exe = Path(process.info["exe"])
            if not exe.is_absolute() or exe.name.casefold() != "pcrcalculatorserver.exe":
                continue
            exe = exe.resolve()
        except (OSError, RuntimeError, ValueError):
            continue
        if exe == configured or any(exe.is_relative_to(directory) for directory in directories):
            result.append(process)
    return result


class Launcher:
    """启动、盯着、停止各项功能的脚本；把它们打印的字收起来给界面看。一次只跑一项。"""

    def __init__(self, items: dict[str, tuple], extra: dict[str, tuple], release: bool = False, root: Path = ROOT,
                 python: str = ""):
        self.items, self.release, self.root, self.python = items, release, Path(root), python or child_python()
        self.update_tag = None
        self.extra = {**extra,
                      UPGRADE: ("程序更新", "正式"),
                      MZQ_IMPORT: ("本地导入 MZQ", "正式"),
                      MZQ_DOWNLOAD: ("下载官方 MZQ", "正式"),
                      MZQ_DOWNLOAD_DB: ("下载 MZQ 数据库", "正式")}
        self.lock = threading.RLock()
        self.closing = False
        self.mzq_session = None
        self.mzq_port = None
        self.mzq_key = None
        self.lines: list[str] = []
        self.base = 0                       # lines[0] 是第几行（旧的行会丢掉）
        self.tail = ""                      # 还没换行的那半行（工具在提问时，问题就停在这里）
        self.tail_t = 0.0                   # 那半行是什么时候开始停在那的（停了一会儿不动 = 在等你回答）
        self.job: Job | None = None
        self.last = ""                      # 上一项是怎么结束的
        self.doing = ""                     # 最近打印的一行（界面最上面那一行显示的就是它）
        self.why = ""                       # 这一项里“停下了 / 已停止 / 出错”的那一行（结束以后显示）
        self.restart = 0.0
        self.clear_revision = 0
        self.facts: dict[str, Any] = {}     # 这一项跑到哪了：档位、第几局、区域、输赢、重开几次、估分（界面上那排小标签）
        self.prefs_path = lock_path().parent / "gui_prefs.json"     # 上次在界面上选的公会、局数、开关：下次打开还是它
        self.notice_path = self.prefs_path.with_name("unit-notices.json")

    def _dismissed(self):
        try:
            values = json.loads(self.notice_path.read_bytes())
            return {v for v in values if isinstance(v, str)} if isinstance(values, list) else set()
        except (ValueError, OSError):
            return set()

    def unit_notices(self):
        from longniang_pcr import unit_preload
        from datetime import datetime
        path = self.root / "data/learned/portraits.json"
        scan = unit_preload.read(path, unit_preload.stamp(path)).get("scan")
        # 首次设置可跳过，不能拿它当作扫完名单的依据。老用户重扫时仍保留上次完成记录。
        if not isinstance(scan, dict) or scan.get("done") is not True:
            return []
        active = unit_preload.notice_events()
        if not active:
            return []
        seen = self._dismissed()
        if isinstance(scan.get("unit_notices"), list):
            seen.update(k for k in scan["unit_notices"] if isinstance(k, str))
        # 兼容旧版导入的存档，按当时的导入时间判断更新。
        revision = scan.get("roster_revision")
        if scan.get("source") == "xinlongniang_import" and type(scan.get("scanned_at")) in (int, float):
            revision = scan["scanned_at"] * 1e9
        if type(revision) in (int, float):
            for key, event in active.items():
                if event["start"]:
                    date = datetime.fromisoformat(event["start"])
                    if date.tzinfo is None:
                        date = date.replace(tzinfo=unit_preload.CN)
                    if revision >= date.timestamp() * 1e9:
                        seen.add(key)
        return [item for key, item in active.items() if key not in seen]

    def dismiss_notices(self, keys):
        if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys):
            raise ValueError("无效的通知列表")
        with self.lock:
            allowed = {row["id"] for row in self.unit_notices()}
            seen = self._dismissed() | allowed.intersection(keys)
            self.notice_path.parent.mkdir(parents=True, exist_ok=True)
            self.notice_path.write_text(json.dumps(sorted(seen)), encoding="utf-8")

    # ---- 输出 ----
    def _add(self, text: str) -> None:
        with self.lock:
            parts = (self.tail + text).replace("\r\n", "\n").replace("\r", "\n").split("\n")
            tail = parts.pop()
            parts = [line for line in parts if not _MUMU_COORD.fullmatch(line)]
            if tail != self.tail:
                self.tail, self.tail_t = tail, time.time()
            self.lines.extend(parts)
            for ln in parts:
                t = _STAMP.sub("", ln).strip()
                for name, rx in _FACTS:
                    m = rx.search(t)
                    if m:
                        self.facts[name] = m.group(1)
                        if name in ("lap", "restarts"):
                            self.facts.pop("score", None)
                if "…打赢了" in t:
                    self.facts["wins"] = int(self.facts.get("wins", 0)) + 1
                elif "…打输了" in t:
                    self.facts["losses"] = int(self.facts.get("losses", 0)) + 1
                elif "我自己走回迷宫" in t:
                    self.facts["recovers"] = int(self.facts.get("recovers", 0)) + 1
                if "请你在模拟器里手动点过去" in t:          # 有个画面认不出来，在等你动手：界面上亮出来
                    self.facts["hand"] = 1
                elif self.facts.get("hand") and (t.startswith("认出来了") or t.startswith(_WHY)):
                    self.facts.pop("hand", None)
                if "laps" in self.facts and "lap" not in self.facts:
                    self.facts["lap"] = "1"
                if not t or not re.search(r"[0-9A-Za-z\u4e00-\u9fff]", t) or t.startswith(("——", "====")):
                    continue
                self.doing = t
                if t.startswith(_WHY):
                    self.why = t
            if len(self.lines) > MAX_LINES:
                cut = len(self.lines) - MAX_LINES
                del self.lines[:cut]
                self.base += cut

    def note(self, text: str) -> None:
        self._add(("\n" if self.tail else "") + text + "\n")

    def _pump(self, job: Job) -> None:
        dec = codecs.getincrementaldecoder("utf-8")(errors="replace")
        fd = job.proc.stdout.fileno()
        while True:
            try:
                data = os.read(fd, 4096)
            except OSError:
                break
            if not data:
                break
            self._add(dec.decode(data))
        code = job.proc.wait()
        with self.lock:
            if self.job is job:
                self.mzq_key = None
        job.ended = time.time()
        try:
            job.stop_file.unlink(missing_ok=True)
        except OSError:
            pass
        mins = (job.ended - job.started) / 60
        self.last = f"「{job.name}」结束了（{'正常' if code == 0 else '代码 ' + str(code)}，用时 {mins:.1f} 分钟）"
        self.note(f"—— {self.last} ——")
        installed = (job.key == UPGRADE and self.update_tag
                     and "v" + update.local_version(self.root) == self.update_tag)
        if job.key == RESET:
            self.clear_revision += 1
        if code == 0 and installed:
            self.restart = time.time()

    # ---- 启动 / 输入 / 停止 ----
    def running(self) -> bool:
        return self.job is not None and self.job.proc.poll() is None

    def start_cmd(self, name: str, cmd: list[str], key: str = "") -> tuple[bool, str]:
        with self.lock:
            if self.closing:
                return False, "正在完全退出…"
            return self._start_cmd(name, cmd, key)

    def _mzq_owner(self):
        from longniang_pcr.mzq_session import Session
        if self.mzq_session is None:
            self.mzq_session = Session(self.root, self.note)
        return self.mzq_session

    def warm_mzq(self):
        if self.load_prefs().get("15", {}).get("mzq", True):
            with self.lock:
                if not self.closing and not self.running() and self.mzq_session is None:
                    self._mzq_owner().warm()

    def _release_mzq(self):
        self.mzq_key = None
        if self.mzq_session is not None:
            self.mzq_session.close()
            self.mzq_session = None

    def _start_cmd(self, name: str, cmd: list[str], key: str) -> tuple[bool, str]:
        if self.restart:
            return False, "正在重新打开界面"
        if self.running():
            return False, f"「{self.job.name}」还在运行，先等它结束或者点停止"
        rt = Path(os.environ.get("LNPCR_RUNTIME") or self.root)
        stop_file = rt / f"stop_{os.getpid()}_{int(time.time() * 1000)}.flag"
        env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8", PYTHONUTF8="1",
                   LNPCR_STOP_FILE=str(stop_file), LNPCR_GUI="1")
        self.mzq_key = None
        if key in (UPGRADE, MZQ_IMPORT, MZQ_DOWNLOAD, MZQ_DOWNLOAD_DB):
            self._release_mzq()
        elif key == "15" and "--mzq" in cmd and self.mzq_port:
            if self.mzq_session is None:
                self._mzq_owner().warm()
            self.mzq_key = secrets.token_urlsafe(32)
            env["LNPCR_MZQ_SESSION"] = json.dumps([self.mzq_port, self.mzq_key])
        try:
            proc = subprocess.Popen(cmd, cwd=str(self.root), env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, bufsize=0,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))      # 不弹黑窗口；它再启动的 adb 之类也跟着不弹
        except OSError as e:
            return False, f"没能启动：{e}"
        self.note(f"\n==================== {name} ====================")
        self.doing, self.why, self.facts = "正在启动……", "", {}
        self.job = Job(name, key, proc, stop_file)
        threading.Thread(target=self._pump, args=(self.job,), name="gui-pump", daemon=True).start()
        return True, ""

    def start(self, key: str, opts: dict[str, Any] | None = None) -> tuple[bool, str]:
        if key == UPGRADE and (not self.update_tag or (opts or {}).get("tag") != self.update_tag):
            return False, "请先检查可用版本"
        if key not in GUI_KEYS or (key not in self.items and key not in self.extra):
            return False, "没有这一项"
        tag = self.items[key][2] if key in self.items else self.extra[key][1]
        if self.release and tag != "正式":
            return False, "正式版里没有这一项"
        name = (self.items[key][1] if key in self.items else self.extra[key][0]).split("：")[0].split("（")[0]
        if key == "15" and opts and opts.get("retreat_loop") is True:
            if opts.get("spend") is True:
                return False, "「循环采集」和「使用门票」只能选一个。"
            name = "黎明界迷宫 · 循环采集"
        if key == "16" and opts and opts.get("scan_mode") in ("resume", "repair"):
            name = "继续上次扫描" if opts["scan_mode"] == "resume" else "补采未确认项"
        elif key == "16" and opts and opts.get("alpha_only") is True:
            name = "采集阿尔法"
        elif key == "16" and opts and opts.get("growth_only") is True:
            name = "单独采集强化"
        elif key == "16" and opts and opts.get("reparse") is True:
            name = "重新解析角色版本"
        elif key == "16":
            name = "扫描练度"
        if opts and key in OPTIONS:
            self.save_prefs(key, opts)
        return self.start_cmd(name, build_cmd(key, self.items, opts or {}, self.python), key)

    # ---- 上次选的 ----
    def load_prefs(self) -> dict[str, dict[str, Any]]:
        try:
            d = json.loads(self.prefs_path.read_text(encoding="utf-8"))
            if not isinstance(d, dict) or d.get("_v") != PREFS_V:      # 默认值改过以前记下的：不算了，一切回到新的默认
                return {}
            out = {}
            for key, options in OPTIONS.items():
                values = d.get(key)
                if isinstance(values, dict):
                    out[key] = {name: values[name] for name, _, _, _ in options
                                if name in values and name not in NEVER_REMEMBER}
            return out
        except Exception:  # noqa: BLE001
            return {}

    def save_prefs(self, key: str, opts: dict[str, Any]) -> None:
        known = {n for n, _k, _v, _l in OPTIONS.get(key, [])}
        d = self.load_prefs()
        d[key] = {k: (v[:200] if isinstance(v, str) else v) for k, v in opts.items()
                  if k in known and k not in NEVER_REMEMBER and isinstance(v, (bool, int, float, str))}
        try:
            self.prefs_path.parent.mkdir(parents=True, exist_ok=True)
            self.prefs_path.write_text(json.dumps(dict(d, _v=PREFS_V), ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass

    def option_values(self, key: str) -> list[dict[str, Any]]:
        """这一项的小选项和它们现在的默认值：代码里的默认 ← config/settings.json ← 上次在界面上选的。"""
        walk, prefs = settings_walk(self.root), self.load_prefs().get(key, {})
        out = []
        for n, kd, v, lb in OPTIONS.get(key, []):
            for opt, cfg_key in FROM_SETTINGS:
                if opt == n and key == "15" and isinstance(walk.get(cfg_key), type(v)):
                    v = walk[cfg_key]
            if isinstance(prefs.get(n), type(v)) and n not in NEVER_REMEMBER:
                v = prefs[n]
            row = {"name": n, "kind": kd, "value": v, "label": lb, "tip": OPTION_TIPS[n]}
            if kd == "select":
                row["choices"] = guild_choices()
                if row["value"] not in row["choices"]:
                    row["value"] = default_guild(self.root) if default_guild(self.root) in row["choices"] else (row["choices"][0] if row["choices"] else "")
            out.append(row)
        return out

    def send(self, text: str) -> tuple[bool, str]:
        if not self.running():
            return False, "现在没有在运行的功能"
        try:
            self.job.proc.stdin.write((text + "\n").encode("utf-8"))
            self.job.proc.stdin.flush()
        except OSError as e:
            return False, f"没送进去：{e}"
        self._add(text + "\n")              # 把你输入的也显示出来（接在问题后面）
        return True, ""

    def stop(self, force: bool = False) -> tuple[bool, str]:
        if not self.running():
            return False, "现在没有在运行的功能"
        job = self.job
        if job.key == UPGRADE:
            return False, "正在更新程序，请等更新结束"
        if force:
            job.proc.kill()
            self.note("—— 已强制结束。如果刚才正在点游戏，回游戏里看一眼画面 ——")
            return True, ""
        try:
            job.stop_file.write_text("stop", encoding="utf-8")
        except OSError as e:
            return False, f"停止信号没发出去：{e}"
        job.stop_asked = time.time()
        self.note("—— 已经让它停下（会在下一个动作之前停）。几秒钟还没停的话，可以点「强制结束」 ——")
        return True, ""

    def shutdown_all(self, wait: float = STOP_WAIT_S) -> None:
        with self.lock:
            self.closing = True
            job = self.job
        try:
            if job is not None and job.proc.poll() is None:
                if job.key == UPGRADE:
                    job.proc.wait()
                else:
                    self._shutdown_job(job, wait)
        finally:
            self._release_mzq()
            self._kill_processes(mzq_processes(self.root))

    def _shutdown_job(self, job: Job, wait: float) -> None:
        proc = job.proc
        children = set()
        try:
            parent = psutil.Process(proc.pid)
            children.update(parent.children(recursive=True))
        except psutil.Error:
            parent = None
        try:
            self.stop()
            proc.wait(timeout=wait)
        except subprocess.TimeoutExpired:
            if parent is not None:
                try:
                    children.update(parent.children(recursive=True))
                except psutil.Error:
                    pass
            if sys.platform == "win32" and proc.poll() is None:
                try:
                    subprocess.run(["taskkill.exe", "/PID", str(proc.pid), "/T", "/F"],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5,
                                   creationflags=subprocess.CREATE_NO_WINDOW)
                except (OSError, subprocess.TimeoutExpired):
                    pass
            if proc.poll() is None:
                try:
                    proc.kill()
                except OSError as exc:
                    if proc.poll() is None:
                        self.note(f"未能结束任务进程 {proc.pid}：{exc}")
        finally:
            # 父进程可能已正常退出，仍须回收退出前发现的子进程。
            self._kill_processes(children)
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.note(f"任务进程 {proc.pid} 仍未退出")
            try:
                job.stop_file.unlink(missing_ok=True)
            except OSError:
                pass

    def _kill_processes(self, processes: Iterable[psutil.Process]) -> None:
        stopping = []
        for process in processes:
            try:
                process.kill()
                stopping.append(process)
            except psutil.NoSuchProcess:
                pass
            except psutil.Error as exc:
                self.note(f"未能结束进程 {process.pid}：{exc}")
        _, alive = psutil.wait_procs(stopping, timeout=2)
        for process in alive:
            self.note(f"进程 {process.pid} 仍未退出")

    def state(self, since: int = 0) -> dict[str, Any]:
        with self.lock:
            start = max(since, self.base)
            lines = self.lines[start - self.base:]
            total, tail = self.base + len(self.lines), self.tail
        job = self.job
        run = self.running()
        asking = bool(run and tail.strip() and time.time() - self.tail_t > 0.5)        # 没换行的半行停住不动了：工具在等你回答
        return {"lines": lines, "from": start, "next": total, "tail": tail, "running": run, "facts": dict(self.facts),
                "doing": (tail.strip() if asking else self.doing) if run else "", "asking": asking, "why": "" if run else self.why,
                "clear_revision": self.clear_revision,
                "name": job.name if job and run else "", "key": job.key if job and run else "",
                "seconds": round(time.time() - job.started) if job and run else 0,
                "stop_asked": bool(job and run and job.stop_asked), "last": self.last, "restart": bool(self.restart)}

    def menu(self) -> list[dict[str, Any]]:
        out = []
        for title, keys in GROUPS:
            rows = []
            for k in keys:
                text, tag = (self.items[k][1], self.items[k][2]) if k in self.items else self.extra[k]
                if self.release and tag != "正式":
                    continue
                head, _, rest = text.partition("：")
                if k == "16":
                    head, rest = "扫描练度", "从角色一览开始，依次扫描角色、专武、公主骑士强化和阿尔法节点"
                if not rest and "（" in head:                 # 没有冒号的：括号里的话当说明，按钮上只留名字
                    head, _, rest = head.partition("（")
                    rest = rest[:-1] if rest.endswith("）") else rest
                rows.append({"key": k, "title": head, "desc": rest, "tag": tag,
                             "opts": self.option_values(k)})
            if rows:
                out.append({"title": title, "items": rows})
        return out


PAGE = r"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>__APP_NAME__</title>
<style>
:root{--ink:#27365f;--ink2:#5b6a8c;--line:#d6deee;--bg:#eef3fb;--card:#fff;--blue:#3d6fd1;--blue2:#2f58ad;--gold2:#f6e7c1;--lav:#efeaff;--ok:#2e9e5b;--warn:#d9822b;--bad:#c0392b}
*{box-sizing:border-box}
body{margin:0;font-family:"Microsoft YaHei UI","Microsoft YaHei",system-ui,sans-serif;font-size:14px;color:var(--ink);background:var(--bg);height:100vh;display:flex;flex-direction:column}
header{padding:8px 18px;background:linear-gradient(100deg,#dfe9fb 0%,#ece6fb 55%,#fbf1dc 100%);border-bottom:1px solid var(--line);display:flex;align-items:center;gap:14px}
header img{height:60px;width:60px;flex:none;filter:drop-shadow(0 2px 3px rgba(60,80,140,.25))}
header .ttl{flex:1;min-width:0}
header b{font-size:20px;letter-spacing:1px;color:#2c3f7c}
header .sub{display:block;font-size:12px;color:var(--ink2);margin-top:2px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
header button{background:rgba(255,255,255,.7);color:var(--ink);border:1px solid #c5cfe6;border-radius:16px;padding:5px 14px;cursor:pointer;font-size:13px}
header button:hover{background:#fff;border-color:var(--blue)}
#exit-all{flex:none;white-space:nowrap;color:var(--bad);padding-inline:10px}
#status{margin:12px 14px 0;padding:10px 14px;border-radius:12px;background:var(--card);border:1px solid var(--line);display:flex;align-items:center;gap:10px;min-height:50px;box-shadow:0 1px 2px rgba(40,60,120,.05)}
#status.run{background:#fff8e8;border-color:#edc878}#status.ask{background:#e9f2ff;border-color:#7fb0ee}#status.bad{background:#fdeeee;border-color:#e3a1a1}
#dot{flex:none;width:10px;height:10px;border-radius:50%;background:#a9b5cc}
#status.run #dot{background:#e39a1c;animation:blink 1.1s infinite}#status.ask #dot{background:#2b7de0}#status.bad #dot{background:var(--bad)}
@keyframes blink{50%{opacity:.25}}
#what{flex:none;font-weight:600;white-space:nowrap}
#doing{flex:1;min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;font-size:15px}
#status button{flex:none;padding:5px 14px;border-radius:8px;border:1px solid #b8c4dc;background:#fff;cursor:pointer;color:var(--ink)}
#status button.stop{border-color:var(--bad);background:var(--bad);color:#fff}#status button.force{background:#7b241c;border-color:#7b241c;color:#fff}
#chips{margin:8px 14px 0;display:none;gap:6px;flex-wrap:wrap}
#chips.on{display:flex}
.chip{font-size:12px;padding:3px 10px;border-radius:12px;background:#fff;border:1px solid var(--line);color:var(--ink2)}
.chips{display:flex;flex-wrap:wrap;gap:6px}
.chip b{color:var(--ink);font-weight:600}.chip.gold{background:var(--gold2);border-color:#e6cf93}
#ask{margin:8px 14px 0;display:none;gap:6px;align-items:center}
#ask.on{display:flex}
#ask input{flex:1;padding:7px 10px;border:1px solid #b8c4dc;border-radius:8px;font-size:14px}
#ask button{padding:6px 10px;border-radius:8px;border:1px solid #b8c4dc;background:#fff;cursor:pointer}
main{flex:1;display:flex;min-height:0;padding:12px 14px;gap:12px}
#left{flex:1;min-width:0;overflow:auto;padding-right:2px}
body.detail #left{flex:none;width:440px}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:14px 16px;margin-bottom:12px;box-shadow:0 1px 2px rgba(40,60,120,.05)}
.card h2{margin:0;font-size:16px;color:#2c3f7c;display:flex;align-items:baseline;gap:10px}
.card h2 small{font-size:12px;font-weight:400;color:var(--ink2)}
.tag{flex:none;font-size:11px;padding:1px 7px;border-radius:10px;color:#fff;font-weight:400}
.t正式{background:var(--ok)}.t测试{background:var(--warn)}.t一次性{background:#7a8794}
#hero{background:linear-gradient(180deg,#fff 0%,#f7f9ff 100%)}
#first{background:linear-gradient(180deg,#fffaf0,#fff);border-color:#e6cf93}
.optrow{display:flex;gap:16px;flex-wrap:wrap;align-items:center;margin-top:12px;font-size:13px}
.optrow input[type=number]{width:56px;padding:3px 5px;border:1px solid #b8c4dc;border-radius:6px}
.optrow label{display:inline-flex;align-items:center;gap:5px;cursor:pointer}
.gorow{display:flex;gap:10px;align-items:center;margin-top:14px;flex-wrap:wrap}
button.primary{padding:9px 26px;border-radius:10px;border:none;background:linear-gradient(180deg,var(--blue),var(--blue2));color:#fff;font-size:16px;font-weight:600;cursor:pointer;box-shadow:0 2px 6px rgba(61,111,209,.35)}
button.primary:hover{filter:brightness(1.06)}
button.ghost{padding:8px 16px;border-radius:10px;border:1px solid #9db4e6;background:#fff;color:var(--blue2);font-size:14px;cursor:pointer}
button.primary:disabled,button.ghost:disabled,.item button:disabled{background:#c3cce0;border-color:#c3cce0;color:#fff;cursor:not-allowed;box-shadow:none}
.note{font-size:12px;color:var(--ink2);line-height:1.6;margin-top:8px}
#grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:8px 10px;align-items:start;margin-top:10px}
.item{background:#fbfcff;border:1px solid var(--line);border-radius:10px;padding:8px 10px}
.item button{flex:none;min-width:112px;padding:6px 10px;border-radius:8px;border:1px solid var(--blue2);background:var(--blue2);color:#fff;cursor:pointer;font-size:13px}
.desc{font-size:12px;color:var(--ink2);margin-top:5px;line-height:1.5}
details.card>summary{cursor:pointer;font-size:14px;font-weight:600;color:#2c3f7c;list-style:none}
details.card>summary::before{content:"▸ ";color:var(--ink2)}details.card[open]>summary::before{content:"▾ "}
details.card>summary small{font-weight:400;color:var(--ink2);font-size:12px;margin-left:6px}
#right{flex:1;min-width:0;display:none;flex-direction:column}
body.detail #right{display:flex}
#log{flex:1;min-height:0;overflow:auto;background:#141b2b;color:#d7e0f0;border-radius:12px;padding:12px 14px;font-family:Consolas,"Microsoft YaHei UI",monospace;font-size:13px;line-height:1.55;white-space:pre-wrap;word-break:break-all}
#log .tail{color:#ffd479}
table.st{border-collapse:collapse;margin:4px 0 10px;font-size:12px}table.st th,table.st td{border-bottom:1px solid var(--line);padding:3px 12px 3px 0;text-align:left}
table.st th{color:var(--ink2);font-weight:600}h4{margin:10px 0 2px;font-size:13px;color:var(--ink)}
.hint{font-size:12px;color:var(--ink2);padding:0 16px 8px}
/* 2026-11-24 晚：整体缩小一号（用户要的）。下面这些盖掉上面的尺寸 */
body{font-size:13px}
header{padding:5px 12px;gap:10px}header img{height:36px;width:36px}header b{font-size:16px}
header .sub{font-size:11px;margin-top:1px}header button{padding:3px 10px;font-size:12px;border-radius:12px}
#status{margin:8px 10px 0;padding:5px 10px;min-height:34px;border-radius:9px;gap:8px}
#doing{font-size:13px}#status button{padding:3px 10px;font-size:12px;border-radius:7px}
#chips{margin:6px 10px 0}.chip{font-size:11px;padding:2px 8px}
main{padding:8px 10px;gap:8px}body.detail #left{width:400px}
.card{padding:9px 12px;margin-bottom:8px;border-radius:10px}.card h2{font-size:14px}.card h2 small{font-size:11px}
.optrow{gap:8px 14px;margin-top:8px;font-size:12px}.optrow input[type=number]{width:50px;padding:2px 4px}
.optrow input.wide{width:76px}
.gorow{margin-top:10px;gap:8px}
button.primary{padding:6px 22px;font-size:14px;border-radius:8px}button.ghost{padding:5px 12px;font-size:12px;border-radius:8px}
.note{font-size:11px;line-height:1.55;margin-top:6px}
#grid{grid-template-columns:repeat(auto-fill,minmax(250px,1fr));gap:6px 8px;margin-top:8px}
.item{padding:6px 8px;border-radius:8px}.item button{min-width:92px;padding:4px 8px;font-size:12px;border-radius:7px}
.desc{font-size:11px;margin-top:4px;line-height:1.45}
details.card>summary{font-size:13px}details.card>summary small{font-size:11px}
#log{font-size:12px;line-height:1.5;padding:8px 10px;border-radius:9px}
.hint{font-size:11px;padding:0 12px 6px}table.st{font-size:11px}h4{font-size:12px}
.option-group{margin-top:8px;padding-top:6px;border-top:1px solid var(--line)}
.option-group>summary{cursor:pointer;color:var(--ink2);font-weight:600}
.option{max-width:100%}
.option:has(.opt-tip:not([hidden])){flex-basis:100%}
.option-line{display:flex;align-items:center;gap:4px}
.tip-btn{flex:none;width:17px;height:17px;padding:0;border:1px solid #9db4e6;border-radius:50%;background:#fff;color:var(--blue2);font:inherit;font-weight:600;cursor:pointer}
.tip-btn:hover,.tip-btn[aria-expanded=true]{background:#e8efff}
.opt-tip{margin-top:3px;padding:3px 6px;border-left:2px solid #9db4e6;background:#eef3ff;color:var(--ink2);line-height:1.5}
.spend{font-weight:700}
/* 2026-11-24 深夜：改成“小工具”那种小窗口（用户要的）：一栏、窄、常用的摆外面，别的收起来；看输出时整块换成输出 */
body{font-size:12px}
header{padding:4px 8px;gap:8px}header img{height:26px;width:26px}header b{font-size:14px;letter-spacing:0}
header .sub{display:none}header button{padding:2px 8px;font-size:11px;border-radius:10px}
#status{margin:6px 8px 0;padding:4px 8px;min-height:30px;gap:6px}#what{font-size:12px}#doing{font-size:12px}
#status button{padding:2px 8px;font-size:11px}
#chips{margin:4px 8px 0;gap:4px}.chip{font-size:10px;padding:1px 6px}
main{padding:6px 8px;gap:6px}
body.detail #left{display:none}#right{flex:1}
.card{padding:8px 10px;margin-bottom:6px;border-radius:9px}.card h2{font-size:13px;gap:6px}
.optrow{gap:6px 12px;margin-top:6px;font-size:12px}.optrow input[type=number]{width:44px}.optrow input.wide{width:70px}
.optrow select{max-width:130px}
.gorow{margin-top:8px;gap:6px}
button.primary{padding:5px 18px;font-size:13px;border-radius:7px}button.ghost{padding:4px 10px;font-size:12px;border-radius:7px}
.note{font-size:11px;line-height:1.5;margin-top:5px}
#grid{grid-template-columns:1fr;gap:6px;margin-top:6px}
.item button{min-width:0;padding:4px 12px}
.desc{font-size:11px;margin-top:3px}
.hint{display:none}
details.card>summary{font-size:13px}details.card>summary small{font-size:10px}
#log{font-size:11px;line-height:1.5;padding:6px 8px;border-radius:8px}
#ask{margin:4px 8px 0;padding:6px 10px}#askq{font-size:12px}
.rolerow{display:flex;align-items:center;gap:8px}.rolerow .desc{margin:0;flex:1}.rolerow button{flex:none;width:104px;padding:4px 0 !important;font-size:12px}
/* 2026-11-25：窗口再小一号（380×430）。一打开看到的就是状态 + 黎明界迷宫那一栏，其余的往下滚 */
header{padding:3px 6px;gap:6px}header img{height:22px;width:22px}header b{font-size:13px}header button{padding:1px 7px}
#status{margin:4px 6px 0;padding:3px 7px;min-height:26px}
#chips{margin:3px 6px 0}#ask{margin:3px 6px 0}
main{padding:4px 6px}
.card{padding:6px 8px;margin-bottom:5px}.card h2{font-size:12px}
.optrow{gap:4px 10px;margin-top:5px;font-size:11.5px}.optrow select{max-width:118px;font-size:11.5px !important;padding:2px 4px !important}
.optrow input[type=number]{width:40px;padding:1px 3px}.optrow input.wide{width:64px}
.gorow{margin-top:6px}button.primary{padding:4px 16px;font-size:12.5px}button.ghost{padding:3px 9px;font-size:11.5px}
details.runs{margin:2px 0 8px}details.runs>summary{cursor:pointer;font-size:12px}
.runlist{max-height:240px;overflow:auto;margin-top:4px;border:1px solid var(--line);border-radius:6px;padding:2px 6px;background:#fafcff}
.runlist details{border-bottom:1px dashed var(--line);padding:2px 0}.runlist details:last-child{border-bottom:0}
.runlist summary{cursor:pointer;font-size:11px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.runlist pre{margin:2px 0 4px;font-family:inherit;font-size:11px;white-space:pre-wrap;line-height:1.5}
/* 2026-11-25 用户截图：展开折叠卡片往下滚以后，上面那一栏的旧画面还留在原地、盖在新内容上（Edge 滚动后没重画干净，
   是浏览器画面的毛病，不是排版）。常用的治法：让会滚的这一块有自己不透明的底色、单独成一层——滚动时整层挪，不用一块一块重画 */
#left{background:var(--bg);will-change:scroll-position;isolation:isolate;scrollbar-gutter:stable;margin-right:-6px;padding-right:0}
/* 滚动条：细细的一条（6 像素），位置一直留着——正好是右边那 6 像素的边，所以出不出滚动条，各栏都不变宽窄、右边和上面的状态栏对齐 */
#left::-webkit-scrollbar{width:6px}#left::-webkit-scrollbar-track{background:transparent}
#left::-webkit-scrollbar-thumb{background:#b9c5dd;border-radius:3px}#left::-webkit-scrollbar-thumb:hover{background:#8fa0c4}
#more{margin-bottom:2px}
#scan-mode{flex:1;min-width:0;font:inherit;font-size:12px;padding:3px;border:1px solid var(--line);border-radius:6px;color:var(--ink)}
#mzq-resources{margin-top:8px;padding-top:6px;border-top:1px solid var(--line);overflow-wrap:anywhere}
/* 页面里自己的提示框（2026-11-25 用户截图：浏览器自带的那种比小窗口还宽，字和「取消」被切掉，标题还写着“127.0.0.1:端口 显示”）：
   盖在窗口正中、比窗口窄一圈，内容多了在框里滚，两个按钮一直看得全 */
#dlg{position:fixed;inset:0;z-index:50;display:flex;align-items:center;justify-content:center;padding:10px;background:rgba(30,42,78,.42)}
#dlg[hidden]{display:none}
#dlgbox{box-sizing:border-box;width:100%;max-width:360px;max-height:100%;display:flex;flex-direction:column;background:#fff;border-radius:12px;padding:11px 14px 12px;box-shadow:0 10px 34px rgba(20,30,60,.34)}
#dlgttl{flex:none;font-size:13px;font-weight:700;color:var(--ink)}
#dlgmsg{flex:1 1 auto;min-height:0;overflow:auto;margin:6px 0 10px;font-size:12.5px;line-height:1.6;color:var(--ink);white-space:pre-wrap;overflow-wrap:anywhere}
#dlgbtn{flex:none;display:flex;justify-content:flex-end;gap:8px}
#dlgbtn button{min-width:64px;padding:4px 14px !important;font-size:12.5px !important;border-radius:7px}
/* 工具问你问题的时候才出来的那一条：上面是问的话，下面是能选的答案（一个按钮一个答案），需要填字的才有输入框 */
#ask{margin:6px 10px 0;display:none;flex-direction:column;gap:6px;align-items:stretch;padding:8px 12px;border-radius:9px;background:#e9f2ff;border:1px solid #7fb0ee}
#ask.on{display:flex}
#askq{font-size:13px;font-weight:600;color:#1f3f7a;line-height:1.5;white-space:pre-wrap;word-break:break-all}
#askrow{display:flex;gap:6px;flex-wrap:wrap;align-items:center}
#ask button{padding:4px 14px;border-radius:7px;border:1px solid #9db4e6;background:#fff;cursor:pointer;font-size:12px;color:var(--ink)}
#ask button.pri{background:var(--blue2);border-color:var(--blue2);color:#fff}
#ask input{flex:1;min-width:120px;padding:4px 8px;border:1px solid #b8c4dc;border-radius:7px;font-size:13px}
#opening-dialog{box-sizing:border-box;width:calc(100% - 24px);max-width:370px;max-height:calc(100% - 24px);overflow:auto;border:1px solid #b8c4dc;border-radius:10px;color:var(--ink)}
#opening-dialog::backdrop{background:rgba(30,42,78,.42)}
#opening-dialog h2{font-size:16px;margin:0}
#opening-dialog menu{display:flex;justify-content:flex-end;gap:8px;padding:0}
#opening-error{color:#a32222}
#opening-open{margin-left:auto;flex:none}
#opening-dialog label{display:flex;align-items:center;gap:8px;margin:7px 0}
#opening-dialog select{font:inherit;min-width:0;max-width:75%}
#replay-dialog{width:95vw;height:92vh;padding:10px;border:0;border-radius:12px;color:var(--ink)}
#replay-dialog::backdrop{background:rgba(30,42,78,.45)}
#replay-dialog>div{display:flex;align-items:center;gap:7px;height:40px}
#replay-run{flex:1;min-width:0;font:inherit}
#replay-frame{border:0;width:100%;height:calc(100% - 44px)}
.rolerow+.rolerow{margin-top:7px}
#upgrade{position:relative;white-space:nowrap}
#upgrade.has-update::after{content:"";position:absolute;top:-3px;right:-2px;width:8px;height:8px;
 background:#e63147;border:1.5px solid white;border-radius:50%;box-shadow:0 0 0 1px #e6314726}
#unit-alert{background:#fffaf0;border:1px solid #efd59e;color:#674725;font-size:12px;line-height:1.55}
#unit-alert[hidden]{display:none}
#unit-alert .notice-head{display:flex;align-items:center;justify-content:space-between;gap:6px}
#unit-alert .notice-head strong{font-size:13px}
#unit-alert .notice-head button{background:none;color:#765c40;border:0;padding:2px 0;font-size:11px;cursor:pointer}
#unit-alert .notice-time{margin:2px 0;color:#765c40;font-size:11.5px;font-variant-numeric:tabular-nums}
#unit-alert .notice-line+.notice-time{border-top:1px solid #efd59e;margin-top:5px;padding-top:4px}
#unit-alert .notice-line{overflow-wrap:anywhere}
#unit-alert .notice-line b{display:inline-block;min-width:3.7em;color:#91551b}
#unit-alert .notice-actions{display:flex;align-items:center;gap:8px;margin-top:5px}
#unit-alert .notice-actions span{flex:1;font-size:11.5px}
#unit-alert .notice-actions button{flex:none;padding:4px 10px;font-size:12px}
</style></head><body>
<header><img id="logo" alt="" onerror="this.style.display='none'"><div class="ttl"><b>__APP_NAME__</b> <small style="color:var(--ink2);font-size:10px">V__VERSION__</small></div>
 <button id="upgrade" type="button" onclick="checkRelease(true)">检查更新</button>
 <button id="opening-open" class="ghost" type="button" onclick="openOpening()">开局选人</button>
 <button id="exit-all" type="button" onclick="exitAll()">完全退出</button></header>
<div id="status"><span id="dot"></span><span id="what">空闲</span><span id="doing">点「开始」</span>
 <button id="bstop" class="stop" style="display:none" onclick="stop(false)">停止</button>
 <button id="bforce" class="force" style="display:none" onclick="stop(true)">强制结束</button>
 <button id="bdetail" onclick="detail()" title="看这一项一步一步干了什么；再点一下回来">输出 ▸</button></div>
<dialog id="replay-dialog" aria-label="决策回放">
 <div><select id="replay-run" aria-label="运行记录" onchange="loadReplay()"></select>
 <button onclick="openReplay()">刷新</button><button onclick="$('replay-dialog').close()">关闭</button></div>
 <iframe id="replay-frame" sandbox="allow-scripts" title="决策时间线"></iframe>
</dialog>
<div id="chips"></div>
<div id="ask"><div id="askq"></div><div id="askrow"><span id="askbtns"></span>
 <input id="inp" placeholder="在这里填你的回答，按回车" onkeydown="if(event.key==='Enter')send()"><button id="asksend" onclick="send()">确定</button></div></div>
<main><div id="left"><div id="first" class="card" style="display:none"></div>
<section id="unit-alert" class="card" aria-label="国服角色更新" aria-live="polite" hidden>
 <div class="notice-head"><strong>国服角色更新</strong><button type="button" onclick="dismissUnits()">本批不再提醒</button></div>
 <div id="unit-list"></div>
 <div class="notice-actions"><span>获得新角色或装上新专武后，请重新扫描。</span>
  <button class="primary" type="button" data-key="16" onclick="scanUnits()">重新扫描</button></div>
</section>
<div id="hero" class="card" style="display:none"></div><details id="stats" class="card"><summary>统计<small id="statsn"></small></summary>
 <div class="gorow note">
  <button id="breplay" type="button" class="ghost" onclick="openReplay()">决策回放</button>
  <span>看看每局用了哪些阵容、选了哪些遗物、买了什么。</span>
 </div>
 <div id="statsbody" class="note"></div></details>
<details id="more" class="card"><summary>其他</summary><div id="grid"></div>
 <details id="mzq-resources"><summary>MZQ 资源</summary><div id="mzq-resource-status" class="note" role="status"></div>
  <div class="gorow">
   <button type="button" class="ghost" onclick="refreshMzq()">检查 MZQ 状态</button>
   <button type="button" class="ghost" data-key="mzq_import" onclick="run('mzq_import')">本地导入 MZQ</button>
   <button type="button" class="ghost" data-key="mzq_download" onclick="run('mzq_download')">下载官方 MZQ</button>
   <button type="button" class="ghost" data-key="mzq_download_db" onclick="run('mzq_download_db')">下载 MZQ 数据库</button>
   <button type="button" class="ghost" onclick="openMzqFolder()">打开目录</button>
  </div>
 </details>
</details></div><div id="right"><div id="log"></div></div></main>
<div id="dlg" hidden><div id="dlgbox" role="dialog" aria-modal="true" aria-labelledby="dlgttl"><div id="dlgttl">__APP_NAME__</div><div id="dlgmsg"></div>
 <div id="dlgbtn"><button id="dlgno" class="ghost" onclick="dlgClose(false)">取消</button><button id="dlgok" class="primary" onclick="dlgClose(true)">确定</button></div></div></div>
<dialog id="opening-dialog" aria-labelledby="opening-title">
 <form id="opening-form">
  <h2 id="opening-title">开局选人</h2>
  <p id="opening-loading" role="status" hidden>正在读取开局名单…</p>
  <div id="opening-controls" hidden>
   <label>开局模式<select id="opening-mode"><option value="auto">自动模式</option><option value="select">选人模式</option></select></label>
   <p id="opening-auto-help" hidden>每局先查看首领，再从当前公会挑选三人。</p>
   <div id="opening-editor">
    <label>公会<select id="opening-guild"></select></label>
    <p id="opening-note"></p>
    <label><input id="opening-fixed" type="checkbox">手动固定三人（取消勾选时跟随推荐）</label>
    <div id="opening-picks" hidden>
     <label>第 1 位<select aria-label="开局第 1 位"></select></label>
     <label>第 2 位<select aria-label="开局第 2 位"></select></label>
     <label>第 3 位<select aria-label="开局第 3 位"></select></label>
    </div>
   </div>
  </div>
  <p id="opening-error" role="alert"></p>
  <menu><button type="button" autofocus onclick="$('opening-dialog').close()">关闭</button>
   <button id="opening-save" class="primary" type="submit">保存</button></menu>
 </form>
</dialog>
<div class="hint">关掉这个窗口工具就退出（正在跑的功能会先停下）。下次直接双击文件夹里的“龙娘pcr.exe”，没有黑窗口。运行记录和截图在 logs 文件夹里。</div>
<script>
const T = new URLSearchParams(location.search).get('t') || '';
let next = 0, running = false, menu = [], gone = false, miss = 0, firstRun = false;
let mzqStatus, mzqRefreshPending = false;
const $ = id => document.getElementById(id);
if (new URLSearchParams(location.search).get('app') === '1') document.title += ' · ' + location.host;
async function api(path, body){
  const r = await fetch(path + (path.includes('?') ? '&' : '?') + 't=' + encodeURIComponent(T), body === undefined ? {} :
    {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(body)});
  return r.json();
}
function esc(s){return String(s).replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));}
let replaySeq = 0;
async function openReplay(){
  const dlg=$('replay-dialog'), sel=$('replay-run'), previous=sel.value, seq=++replaySeq;
  if (!dlg.open) dlg.showModal();
  $('replay-frame').srcdoc='正在读取运行记录…';
  try {
    const list=await api('/api/replays');
    if (seq!==replaySeq) return;
    sel.replaceChildren(...list.map(id=>new Option(id,id)));
    if(list.includes(previous)) sel.value=previous;
    await loadReplay();
  } catch(e){ if(seq===replaySeq) $('replay-frame').srcdoc='读取记录失败，请刷新。'; }
}
async function loadReplay(){
  const id=$('replay-run').value, frame=$('replay-frame'), seq=++replaySeq;
  frame.srcdoc=id?'正在整理决策…':'暂无运行记录。';
  if(!id) return;
  try {
    const res=await api('/api/replay?run='+encodeURIComponent(id));
    if(seq===replaySeq) frame.srcdoc=res.html || '运行记录已不可用，请刷新。';
  } catch(e){ if(seq===replaySeq) frame.srcdoc='加载失败，请刷新。'; }
}
$('replay-dialog').onclose=()=>{++replaySeq; $('replay-frame').srcdoc='';};
let openingState = null, openingLoad = 0;
async function openOpening(){
  const dialog = $('opening-dialog'), controls = $('opening-controls'), save = $('opening-save');
  const loading = $('opening-loading'), request = ++openingLoad;
  openingState = null;
  $('opening-error').textContent = '';
  save.disabled = controls.hidden = true;
  loading.hidden = false;
  dialog.showModal();
  try {
    const data = await api('/api/openings');
    if (request !== openingLoad || !dialog.open) return;
    if (!data.ok) throw Error(data.msg);
    openingState = data;
    $('opening-mode').value = data.mode;
    const guild = $('opening-guild'), previous = guild.value;
    guild.replaceChildren(...Object.keys(data.options).map(name => new Option(name, name)));
    if (data.options[previous]) guild.value = previous;
    drawOpeningGuild();
    save.disabled = controls.hidden = false;
  } catch (e) {
    if (request === openingLoad) $('opening-error').textContent = e.message || '无法读取开局名单。';
  } finally {
    if (request === openingLoad) loading.hidden = true;
  }
}
function drawOpeningGuild(){
  const guild = $('opening-guild').value;
  const recommended = openingState.defaults[guild] || [];
  const fixed = openingState.fixed[guild];
  $('opening-fixed').checked = Array.isArray(fixed);
  $('opening-note').textContent = recommended.length ? '当前推荐 ' + recommended.join('、') : '完成角色扫描后生成推荐。';
  const names = Array.isArray(fixed) ? fixed : recommended;
  const choices = openingState.options[guild] || [];
  $('opening-picks').querySelectorAll('select').forEach((select, index) => {
    select.replaceChildren(new Option('请选择角色', ''), ...choices.map(name => new Option(name, name)));
    select.value = choices.includes(names[index]) ? names[index] : '';
  });
  syncOpeningMode();
}
function syncOpeningMode(){
  const auto = $('opening-mode').value === 'auto';
  $('opening-auto-help').hidden = !auto;
  $('opening-editor').hidden = auto;
  $('opening-picks').hidden = !$('opening-fixed').checked;
}
$('opening-mode').addEventListener('change', syncOpeningMode);
$('opening-guild').addEventListener('change', drawOpeningGuild);
$('opening-fixed').addEventListener('change', syncOpeningMode);
$('opening-dialog').addEventListener('close', () => $('opening-open').focus());
$('opening-dialog').addEventListener('cancel', e => {
  if ($('opening-form').dataset.saving) e.preventDefault();
});
$('opening-form').addEventListener('submit', async e => {
  e.preventDefault();
  const form = e.currentTarget, save = $('opening-save'), error = $('opening-error');
  if (save.disabled || !openingState) return;
  const close = form.querySelector('button[type=button]');
  const mode = $('opening-mode').value;
  const picks = $('opening-picks').querySelectorAll('select');
  const names = $('opening-fixed').checked ? Array.from(picks, select => select.value) : null;
  form.dataset.saving = 'true';
  close.disabled = save.disabled = true;
  error.textContent = '';
  try {
    const data = await api('/api/openings', {mode, guild: $('opening-guild').value, names});
    if (!data.ok) throw Error(data.msg);
    $('opening-dialog').close();
  } catch (e) {
    error.textContent = e.message || '无法保存开局选人。';
  } finally {
    delete form.dataset.saving;
    close.disabled = save.disabled = false;
  }
});
(() => { const u = '/logo.png?t=' + encodeURIComponent(T); $('logo').src = u; const l = document.createElement('link'); l.rel = 'icon'; l.type = 'image/png'; l.href = u; document.head.appendChild(l); })();
function find(key){ for (const g of menu) for (const it of g.items) if (it.key === key) return it; return null; }
function optHtml(it, o){
  const id = 'o_' + it.key + '_' + o.name;
  const label = esc(o.label), tip = esc(o.tip), tipId = id + '_tip';
  let control;
  if (o.kind === 'select'){
    control = label + ' <select id="' + id + '" style="padding:3px 6px;border:1px solid #b8c4dc;border-radius:6px;font-size:13px">' +
      (o.choices || []).map(c => '<option' + (c === o.value ? ' selected' : '') + '>' + esc(c) + '</option>').join('') + '</select>';
  } else if (o.kind === 'check'){
    control = '<input type="checkbox" id="' + id + '"' + (o.value ? ' checked' : '') + '> ' + label;
  } else {
    control = label + ' <input type="number" id="' + id + '" value="' + esc(o.value) + '" min="' + (o.name === 'collect_laps' ? 1 : 0) + '"' +
      (o.name === 'settle' ? ' class="wide" max="999999" step="100"' : ' max="' + (['laps', 'collect_laps'].includes(o.name) ? 50 : 40) + '"') + '>';
  }
  return '<div class="option"><div class="option-line"><label' + (o.name === 'spend' ? ' class="spend"' : '') + '>' + control + '</label>' +
    '<button type="button" class="tip-btn" aria-label="' + label + '说明" title="' + tip +
    '" aria-expanded="false" aria-controls="' + tipId + '" onclick="toggleOptionTip(event)">?</button></div>' +
    '<div id="' + tipId + '" class="opt-tip" hidden>' + tip + '</div></div>';
}
function toggleOptionTip(e){
  e.preventDefault();
  e.stopPropagation();
  const button = e.currentTarget;
  const open = $('hero').querySelector('.tip-btn[aria-expanded="true"]');
  if (open){
    open.setAttribute('aria-expanded', 'false');
    $(open.getAttribute('aria-controls')).hidden = true;
  }
  if (open !== button){
    button.setAttribute('aria-expanded', 'true');
    $(button.getAttribute('aria-controls')).hidden = false;
  }
}
const BRIEF = {       // 「其他」里的每一项：按钮右边一句话（细的写在鼠标停上去的提示里）
  '17': '联网刷新角色名单、属性和头像',
  '6': '导出阿吉魔改版排查包，包含运行记录、截图、设置和环境信息',
  '8': '清除本分支运行记录、截图和学习账本，保留练度和设置',
};
const scanChoices = {
  full: ['完整扫描'],
  resume: ['继续上次扫描', '继续扫描', '从上次中断的阶段继续，阿尔法阶段可从迷宫首页继续'],
  repair: ['补采未确认项', '补采', '从角色一览开始，只复核未确认的角色和专武'],
  growth: ['单独采集强化', '采集强化', '从角色一览或公主骑士强化页开始，只采集公主骑士强化和职能精通'],
  alpha: ['采集阿尔法', '采集阿尔法', '从黎明界迷宫首页或阿尔法页开始，只查看强化节点'],
  reparse: ['重新解析角色版本', '重新解析', '使用已有扫描记录，无需启动游戏'],
};
function scanChoice(mode){
  const [, action, hint] = mode === 'full' ? [null, find('16').title, find('16').desc] : scanChoices[mode];
  $('scan-action').textContent = action;
  $('scan-hint').textContent = hint;
}
function runScan(){
  const mode = $('scan-mode').value;
  return run('16', mode === 'growth', mode === 'reparse', mode === 'alpha',
             mode === 'resume' || mode === 'repair' ? mode : '');
}
function itemHtml(it){
  if (it.key === '16') return `<div class="item"><div class="rolerow">
    <button type="button" data-key="16" id="scan-action" onclick="runScan()">${esc(it.title)}</button>
    <select id="scan-mode" aria-label="扫描方式" onchange="scanChoice(this.value)">
    ${Object.entries(scanChoices).map(([id, [label]]) => `<option value="${id}">${label}</option>`).join('')}
    </select></div><div id="scan-hint" class="desc">${esc(it.desc)}</div></div>`;
  return '<div class="item"><div class="rolerow"><button data-key="' + it.key + '" onclick="run(\'' + it.key + '\')" title="' + esc(it.desc) + '">' + esc(it.title) + '</button><span class="desc">' + esc(BRIEF[it.key]) + '</span></div></div>';
}
function drawFirst(){
  const el = $('first');
  if (!firstRun){ el.style.display = 'none'; return; }
  el.innerHTML = '<h2>首次设置 <small>只在第一次用的时候做一遍</small></h2>' +
    '<div class="note">看运行环境、模拟器、挂机要用的几样行不行（不点游戏，约一分钟），不行的直接告诉你怎么改；最后问要不要扫描角色。先把 MuMu 开起来。<br>另外请在游戏里把迷宫的「角色加入动画」设成「不播放」：迷宫地图右上角「菜单」→「设定」。</div>' +
    '<div class="gorow"><button class="primary" data-key="9" onclick="run(\'9\')">开始首次设置</button>' +
    '<button class="ghost" data-key="9" onclick="skipFirst()">不用了</button></div>';
  el.style.display = '';
}
// —— 页面里自己的提示框：askBox 问“确定 / 取消”（回 true / false），tellBox 只说一声。不用浏览器自带的 confirm / alert ——
// 光标默认停在「取消」上（只说一声的停在「确定」上）：手一滑按了回车，不会把要确认的事（比如用门票）就这么确认了。Esc = 取消。
const DLG = {done: null};
function dlgClose(v){ const d = DLG.done; DLG.done = null; $('dlg').hidden = true; if (d) d.call(null, !!v); }
function dlgOpen(text, both){
  return new Promise(res => {
    if (DLG.done) dlgClose(false);                          // 上一个还开着：当成取消
    $('dlgmsg').textContent = String(text == null ? '' : text);
    $('dlgno').style.display = both ? '' : 'none';
    DLG.done = res;
    $('dlg').hidden = false;
    $('dlgmsg').scrollTop = 0;
    setTimeout(() => { try { $(both ? 'dlgno' : 'dlgok').focus(); } catch (e) {} }, 0);
  });
}
const askBox = text => dlgOpen(text, true);
const tellBox = text => dlgOpen(text, false);
document.addEventListener('keydown', e => {
  if ($('dlg').hidden) return;
  if (e.key === 'Escape'){ e.preventDefault(); dlgClose(false); }
  else if (e.key === 'Tab'){ e.preventDefault(); const a = $('dlgno'), b = $('dlgok'); (document.activeElement === b && a.style.display !== 'none' ? a : b).focus(); }   // 光标只在这两个按钮之间走
}, true);
async function skipFirst(){
  if (!await askBox('不做首次设置，以后也不再显示这一栏。确定吗？\n（以后想做：命令行里运行 龙娘pcr.exe setup）')) return;
  const r = await api('/api/run', {key: '9', opts: {skip: true}});
  if (!r.ok && r.msg) await tellBox(r.msg);
  poll();
}
function showMzqStatus(){
  const el = $('mzq-status');
  if (el) el.textContent = mzqStatus.available
    ? '已检测到 MZQ 资源（来源：' + mzqStatus.source + '）'
    : 'MZQ 资源不可用（' + mzqStatus.reason + '）。未就绪时自动离线运行，可在「其他」中导入或下载。';
  $('mzq-resource-status').textContent = mzqStatus.available
    ? '已就绪 · ' + mzqStatus.source + ' · ' + mzqStatus.dir
    : '未就绪 · ' + mzqStatus.reason;
}
async function openMzqFolder(){
  try {
    const r = await api('/api/mzq/open-folder', {});
    if (!r.ok) await tellBox(r.msg);
  } catch (e) { await tellBox('无法打开 MZQ 安装目录。'); }
}
async function refreshMzq(){
  try {
    mzqStatus = await api('/api/mzq');
    showMzqStatus();
  } catch (e) {
    await tellBox('无法读取 MZQ 状态，请重试。');
  }
}
function drawHero(){
  const full = find('15');
  if (!full){ $('hero').style.display = 'none'; return; }
  let h = '<h2>黎明界迷宫</h2>';
  const MAIN = ['guild', 'spend', 'retreat_loop', 'collect_laps', 'laps', 'settle', 'resume'];
  h += '<div class="optrow">' + full.opts.filter(o => MAIN.includes(o.name)).map(o => optHtml(full, o)).join('') + '</div>';
  for (const [label, names] of [['基础选项', ['equip', 'recover', 'mzq']], ['凹分选项', ['marks1', 'shop2', 'boss3', 'ex4']]]){
    const inputs = full.opts.filter(o => names.includes(o.name)).map(o => optHtml(full, o)).join('');
    const hint = names.includes('mzq') ? '<div id="mzq-status" class="note"></div>' : '';
    h += '<details class="option-group" open><summary>' + label + '</summary><div class="optrow">' + inputs + '</div>' + hint + '</details>';
  }
  h += '<div class="gorow"><button class="primary" data-key="15" onclick="run(\'15\')">开始</button></div>' +
    '<div class="note">两种模式都不勾时停在最终首领前。商店按期望 DP 购买，路线会过滤交叉假连线并自动纠偏。</div>';
  $('hero').innerHTML = h; $('hero').style.display = '';

  showMzqStatus();
  const spend = $('o_15_spend'), collect = $('o_15_retreat_loop');
  spend.addEventListener('change', () => { if (spend.checked) collect.checked = false; spendGate(); });
  collect.addEventListener('change', () => { if (collect.checked) spend.checked = false; spendGate(); });
  spendGate();
}
function spendGate(){
  const spend = $('o_15_spend').checked, collect = $('o_15_retreat_loop').checked;
  const collectLaps = $('o_15_collect_laps');
  collectLaps.disabled = !collect;
  collectLaps.closest('.option').hidden = !collect;
  for (const n of ['laps', 'settle']){
    const el = $('o_15_' + n);
    el.disabled = !spend;
    el.closest('.option').hidden = collect;
    el.parentElement.style.opacity = spend ? '' : '.45';
  }
}
function drawMenu(){
  drawFirst();
  drawHero();
  const other = menu.find(g => g.title === '其他');
  $('grid').innerHTML = other ? other.items.map(itemHtml).join('') +
    `<div class="item"><div class="rolerow"><button type="button" onclick="window.open('https://github.com/FightFF/longniang-pcr-aji', '_blank', 'noopener,noreferrer')">GitHub</button><span class="desc">访问阿吉版项目主页，查看源码、反馈问题</span></div></div>` : '';
  $('more').style.display = other ? '' : 'none';
}
function setButtons(){
  for (const b of document.querySelectorAll('button[data-key]')){
    b.disabled = running;
  }
}
function detail(set){
  const on = set === undefined ? !document.body.classList.contains('detail') : set;
  document.body.classList.toggle('detail', on);
  $('bdetail').textContent = on ? '◂ 返回' : '输出 ▸';
  try { localStorage.setItem('lnpcr_detail', on ? '1' : '0'); } catch (e) {}
  if (on) { const log = $('log'); log.scrollTop = log.scrollHeight; }
}
let unitIds = [], noticeRequest = 0;
async function refreshUnits(){
  const seq = ++noticeRequest;
  try {
    const data = await api('/api/unit-notices');
    if (seq !== noticeRequest || !Array.isArray(data.items)) return;
    const batches = new Map();
    for (const item of data.items) {
      const time = item.time_cn || '';
      if (!batches.has(time)) batches.set(time, [[], [], []]);
      batches.get(time)[item.slot].push(esc(item.name));
    }
    const lines = [];
    for (const time of [...batches.keys()].sort().reverse()) {
      const label = time ? '实装时间　' + esc(time) + '（北京时间）' : '实装时间待确认';
      lines.push('<div class="notice-time">' + label + '</div>');
      batches.get(time).forEach((names, slot) => {
        if (names.length) lines.push('<div class="notice-line"><b>' + ['新角色','一专','二专'][slot] +
          '</b>' + names.join('、') + '</div>');
      });
    }
    unitIds = data.items.map(item => item.id);
    $('unit-list').innerHTML = lines.join('');
    $('unit-alert').hidden = !unitIds.length;
    setButtons();
  } catch (e) { /* 网络或文件读取失败不影响挂机 */ }
}
async function dismissUnits(){
  try {
    const res = await api('/api/unit-notices', {ids:unitIds});
    if (!res.ok) return tellBox(res.msg || '暂时无法保存提醒设置。');
    ++noticeRequest;
    $('unit-alert').hidden = true;
    refreshUnits();
  } catch (e) { tellBox('暂时无法保存提醒设置。'); }
}
async function scanUnits(){
  if (running) return;
  if (await askBox('请先在游戏中打开「角色一览」。\n\n现在完整扫描角色并更新练度吗？完成后本批提醒会自动消失。') && !running)
    return run('16');
}
let autoInstall = false;
async function checkRelease(manual, notifyOnly = false){
  const button = $('upgrade');
  if (button.disabled) return;
  button.disabled = true;
  try {
    const info = await api(manual ? '/api/release?notes=1' : '/api/release');
    if (info.ok) {
      button.classList.toggle('has-update', !!info.tag);
      button.title = info.tag ? '发现新版本 ' + info.tag + '，点击查看更新说明' : '检查更新';
      button.setAttribute('aria-label', button.title);
    }
    const automatic = !manual && !notifyOnly && info.ok && info.tag && autoInstall && !running && !gone;
    if (!manual && !automatic) return;
    if (!info.ok) return await tellBox(info.msg || '暂时无法检查更新。');
    const notes = '\n\n更新说明\n' + (info.notes || '暂未获取到更新说明。');
    if (!info.tag) return await tellBox('暂无可安装的新版本。' + notes);
    if (running) return await tellBox('发现 ' + info.tag + '，请等待当前任务结束后再更新。' + notes);
    if (!automatic && !await askBox('从 GitHub 下载阿吉版 ' + info.tag + '？校验后自动备份、安装并重新打开界面。保留设置、账号和运行记录。' + notes)) return;
    const result = await api('/api/run', {key:'upgrade', opts:{tag:info.tag}});
    if (!result.ok) await tellBox(result.msg);
    else if (!$('log').offsetHeight) detail(true);
  } catch (e) {
    if (manual) await tellBox('暂时无法检查更新。');
  } finally { button.disabled = false; }
}
async function run(key, growthOnly = false, reparse = false, alphaOnly = false, scanMode = ''){
  const updatesMzq = key === 'mzq_import' || key === 'mzq_download' || key === 'mzq_download_db';
  if (key === 'mzq_import' && !await askBox('从项目「导入」文件夹读取 MZQ 压缩包或解压目录。\n\n导入目录：' + mzqStatus.import_dir +
      '\n安装目录：' + mzqStatus.target_dir + '\n\n确定导入吗？')) return;
  if (key === 'mzq_download'){
    const info = mzqStatus.download_info;
    if (!await askBox('先检查官方 MZQ 版本，已是最新版且文件齐全时跳过下载。\n\n来源仓库：' + info.repo + '（' + info.source_url + '）\n需要下载时：' + info.approx_size +
        '\n许可证：' + info.license_name + '\n安装目录：' + mzqStatus.target_dir + '\n\n确定检查并按需安装吗？')) return;
  }
  if (key === 'mzq_download_db' && !await askBox('需要已下载或导入官方 MZQ。若 rainbow.json 缺失、过小或为已知旧版，会从 GitHub 下载，'
      + '随后临时启动本地官方 MZQ 服务器下载国服 .db 数据库。\n\n确定下载吗？')) return;
  const opts = {}, it = find(key);
  if (key === '8'){
    if (!await askBox('确定清除测试分支的运行记录、截图、公会成绩和学习账本吗？\n清除后无法恢复。保留角色扫描、练度、设置和原分支记录。')) return;
    opts.confirm_clear = true;
  }
  if (key === '16' && scanMode) opts.scan_mode = scanMode;
  if (key === '16' && alphaOnly) opts.alpha_only = true;
  if (key === '16' && growthOnly) opts.growth_only = true;
  if (key === '16' && reparse) opts.reparse = true;
  if (it) for (const o of it.opts){
    const el = $('o_' + key + '_' + o.name);
    if (!el) continue;
    opts[o.name] = o.kind === 'check' ? el.checked : (o.kind === 'select' ? el.value : Number(el.value));
  }
  if (key === '15' && opts.spend && !await askBox('注意：这一次会真实使用门票。\n\n勾了「使用门票」：每成功打完一局（打掉最终首领、结算）用 1 张门票，一共打 ' + opts.laps + ' 局，最多用 ' + opts.laps + ' 张。' +
      (opts.settle > 0 ? '\n估分没到 ' + opts.settle + ' 的局会撤退重打，不用门票、不算一局。' : '') + '\n确定开始吗？')) return;
  if (key === '15' && opts.resume && !await askBox('勾了「接着打进行中的一局」。\n\n游戏里如果有一局打到一半，工具会从那一局的地图接手往下打，后面和它自己开的局一样走：' +
      '遇到重开条件时（极难走不到、一场打了几次都没过……）会把那一局撤退掉。' +
      (opts.retreat_loop ? '\n走到最终首领前会撤退，退票后开始新的一局。' : opts.spend ? '' : '\n走到最终首领前会停下。') + '\n确定开始吗？')) return;
  const r = await api('/api/run', {key, opts});
  if (r.ok && updatesMzq) mzqRefreshPending = true;
  if (!r.ok && r.msg) await tellBox(r.msg);
  poll();
}
async function send(){ const v = $('inp').value; $('inp').value = ''; lastQ = ''; const r = await api('/api/input', {text: v}); if (!r.ok && r.msg) await tellBox(r.msg); }
function quick(c){ $('inp').value = c; send(); }
// 工具问问题的时候：把问的那一行拆成“问的话”和“能选的答案”，一个答案一个按钮；要填字的才留输入框
let lastQ = '';
function askParts(q){
  let text = String(q || '').trim().replace(/[>＞:：]\s*$/, '').trim();
  const out = {text: text, choices: [], free: true};
  const parts = text.split(/[；;]/).map(x => x.trim()).filter(x => x);
  const kv = parts.map(p => p.match(/^(直接回车|回车|[A-Za-z0-9]{1,3})\s*=\s*(.+)$/));
  if (kv.length >= 2 && kv.every(m => m)){            // “回车 = 执行；m = 这一步我自己点；a = 后面都自动；q = 退出”
    out.text = '这一步怎么办？'; out.free = false;
    for (const m of kv) out.choices.push([m[1].indexOf('回车') >= 0 ? '' : m[1], m[2]]);
    return out;
  }
  const yn = text.match(/\s*\[(Y\/n|y\/N)\]$/);
  if (yn){                                            // “……吗？ [Y/n]”
    out.text = text.slice(0, yn.index).trim(); out.free = false;
    const yes = ['y', '是'], no = ['n', '否'];
    out.choices = yn[1] === 'Y/n' ? [yes, no] : [no, yes];
    return out;
  }
  if (/然后回车/.test(text)){ out.choices.push(['', '我弄好了']); out.free = false; out.text = text.replace(/[，,]?\s*然后回车/, ''); }
  const def = text.match(/直接回车\s*=\s*([^；;）)]+)/);
  if (def) out.choices.push(['', '用默认的：' + def[1].trim()]);
  const quit = out.text.match(/[；;]?\s*q\s*=\s*退出/);
  if (quit){ out.choices.push(['q', '退出']); out.text = out.text.replace(quit[0], '').trim(); }
  return out;
}
function drawAsk(s){
  const on = !!(s.running && s.asking);
  $('ask').className = on ? 'on' : '';
  if (!on){ lastQ = ''; return; }
  const q = (s.tail || '').trim();
  if (q === lastQ) return;
  lastQ = q;
  const a = askParts(q);
  $('askq').textContent = a.text;
  $('askbtns').innerHTML = a.choices.map(([v, lb], i) => '<button' + (i === 0 ? ' class="pri"' : '') + ' onclick="quick(\'' + v + '\')">' + esc(lb) + '</button>').join(' ');
  $('inp').style.display = $('asksend').style.display = a.free ? '' : 'none';
  if (a.free) $('inp').focus();
}
async function stop(force){ if (force && !await askBox('强制结束会立刻掐掉这一项。如果它正在点游戏，手指可能还按着，回游戏里看一眼。确定吗？')) return; await api('/api/stop', {force: !!force}); }
async function exitAll(){
  const button = $('exit-all');
  if (gone || button.disabled) return;
  button.disabled = true;
  try {
    if (!await askBox('确定完全退出龙娘并关闭 MZQ 吗？')) return;
    gone = true;
    $('what').textContent = '正在完全退出…';
    $('doing').textContent = '';
    const result = await api('/api/exit', {});
    if (!result.ok) throw Error(result.msg);
    window.close();
  } catch (e) {
    gone = false;
    await tellBox(e.message || '退出请求失败。');
  } finally {
    button.disabled = gone;
  }
}
async function restartNow(){         // 安装更新后重新打开界面
  if (gone) return;
  gone = true;
  try { await api('/api/restart', {}); } catch (e) {}
  document.body.innerHTML = '<div style="padding:40px;font-size:16px">好了，新的界面窗口马上打开；这个窗口可以关了。</div>';
  window.close();
}
function fmt(s){ const h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60); return (h ? h + ' 小时 ' : '') + (m ? m + ' 分 ' : '') + (s % 60) + ' 秒'; }
function drawChips(f){
  const c = [];
  if (f.lap) c.push('<span class="chip">第 <b>' + f.lap + '</b>' + (f.laps ? ' / ' + f.laps : '') + ' 局</span>');
  if (f.area) c.push('<span class="chip">区域 <b>' + f.area + '</b></span>');
  if (f.wins || f.losses) c.push('<span class="chip">战斗 赢 <b>' + (f.wins || 0) + '</b> · 输 <b>' + (f.losses || 0) + '</b></span>');
  if (f.restarts) c.push('<span class="chip">重开 <b>' + f.restarts + '</b> 次</span>');
  if (f.recovers) c.push('<span class="chip">走回迷宫 <b>' + f.recovers + '</b> 次</span>');
  if (f.hand) c.push('<span class="chip gold"><b>有个画面认不出来：请到模拟器里手动点过去</b></span>');
  if (f.score) c.push('<span class="chip gold">' + esc(f.score) + '</span>');
  $('chips').innerHTML = c.join(''); $('chips').className = c.length ? 'on' : '';
}
function tbl(head, rows){
  return '<table class="st"><tr>' + head.map(h => '<th>' + esc(h) + '</th>').join('') + '</tr>' +
    rows.map(r => '<tr>' + r.map(c => '<td>' + esc(c === null || c === undefined ? '—' : c) + '</td>').join('') + '</tr>').join('') + '</table>';
}
let statsRequest = 0, clearRevision = 0;
async function loadStats(){
  const request = ++statsRequest;
  let s; try { s = await api('/api/stats'); } catch (e) { return; }
  if (request !== statsRequest) return;
  let h = '';
  const g = (s.guilds || []).filter(r => r.scored);
  if (g.length) h += '<h4>各公会的成绩</h4>' +
    tbl(['公会', '走完几局', '平均估分', '最高', '一局约几分钟'], g.map(r => [r.guild, r.scored, r.avg === null ? null : r.avg.toLocaleString(), r.best === null ? null : r.best.toLocaleString(), r.minutes]));
  const runs = s.runs || [];
  if (runs.length){                  // 运行记录：每一次一条（新的在前），整块能收起，每一条也能点开 / 收起
    let open = true; try { open = localStorage.getItem('lnpcr_runs') !== '0'; } catch (e) {}
    h += '<details class="runs"' + (open ? ' open' : '') + ' ontoggle="try { localStorage.setItem(\'lnpcr_runs\', this.open ? \'1\' : \'0\'); } catch (e) {}">' +
      '<summary><b>运行记录</b>（' + runs.length + ' 次）</summary><div class="runlist">' +
      runs.map((r, i) => '<details' + (i === 0 ? ' open' : '') + '><summary>' + esc(r.when) + '　' + esc(r.head) + '</summary><pre>' + esc(r.text) + '</pre></details>').join('') +
      '</div></details>';
  }
  $('statsbody').innerHTML = h || '跑完一局后，这里会显示运行记录。到达最终首领并完成估分后，还能看到各公会的成绩。';
  $('statsn').textContent = '';
}
let wasRunning = false;
async function poll(){
  if (gone) return;
  const checkMzqCompletion = mzqRefreshPending;
  let s;
  try { s = await api('/api/state?since=' + next); miss = 0; }
  catch (e) { if (++miss >= 4){ $('status').className = 'bad'; $('what').textContent = '后台不在了'; $('doing').textContent = '关掉这个窗口，重新双击启动。'; } return; }
  if (gone) return;
  const log = $('log'), stick = log.scrollTop + log.clientHeight >= log.scrollHeight - 30;
  const old = log.querySelector('.tail'); if (old) old.remove();
  if (s.lines.length){ log.insertAdjacentText('beforeend', s.lines.join('\n') + '\n'); }
  if (s.tail){ const sp = document.createElement('span'); sp.className = 'tail'; sp.textContent = s.tail; log.appendChild(sp); }
  next = s.next;
  if (stick) log.scrollTop = log.scrollHeight;
  running = s.running;
  if (s.restart && !running){ restartNow(); return; }
  const bad = !running && s.last && (s.why || s.last.indexOf('正常') < 0);
  const hand = running && !!(s.facts || {}).hand;          // 有个画面认不出来，在等你去模拟器里点
  $('status').className = running ? ((s.asking || hand) ? 'ask' : 'run') : (bad ? 'bad' : '');
  $('what').textContent = running ? (s.asking ? '在问你' : hand ? '等你动手' : '正在运行') + '：' + s.name + '（' + fmt(s.seconds) + '）' : (s.last ? '上一项' : '空闲');
  $('doing').textContent = running ? (s.asking ? '等你回答——在下面选一个' : hand ? '有个画面认不出来——请到模拟器里手动点过去，我会接着跑' : (s.doing || '……')) : (s.last ? (s.why ? s.why + '　' : '') + s.last : '点「开始」');
  $('doing').title = $('doing').textContent;
  $('bstop').style.display = running ? '' : 'none';
  $('bforce').style.display = running && s.stop_asked ? '' : 'none';
  drawAsk(s);
  drawChips(s.facts || {});
  const finishedMzq = checkMzqCompletion && mzqRefreshPending && !running;
  if (finishedMzq) mzqRefreshPending = false;
  if (s.clear_revision > clearRevision || (wasRunning && !running) || s.lines.some(line => line.includes("✓ 打通了："))) {
    clearRevision = Math.max(clearRevision, s.clear_revision);
    loadStats();
  }
  if ((wasRunning && !running) || finishedMzq) { reloadMenu(); refreshUnits(); }
  wasRunning = running;
  setButtons();
}
async function reloadMenu(){       // 一项跑完以后：首次设置做没做完变了的话，把那一栏收起来
  try {
    const m = await api('/api/menu');
    mzqStatus = m.mzq;
    if (!!m.first_run !== firstRun){ firstRun = !!m.first_run; drawFirst(); }
    const keys = g => g.map(x => x.items.map(i => i.key).join(',')).join(';');
    if (keys(m.groups) !== keys(menu)){ menu = m.groups; drawMenu(); }
    showMzqStatus();
    setButtons();
  } catch (e) {}
}
window.addEventListener('pagehide', () => { if (!gone) navigator.sendBeacon('/api/bye?t=' + encodeURIComponent(T), '{}'); });
(async () => {
  try { if (localStorage.getItem('lnpcr_detail') === '1' || new URLSearchParams(location.search).get('detail') === '1') detail(true); } catch (e) {}
  const m = await api('/api/menu'); menu = m.groups; firstRun = !!m.first_run; mzqStatus = m.mzq;
  drawMenu(); loadStats(); poll(); setInterval(poll, 450);
  autoInstall = m.auto_install === true;
  refreshUnits();
  setInterval(refreshUnits, 10 * 60 * 1000);
  if (m.update_check) {
    checkRelease(false);
    setInterval(() => checkRelease(false, true), 6 * 60 * 60 * 1000);
  }
})();
</script></body></html>
"""


def page_html() -> str:
    """界面那一页（把版本号填进去）。"""
    try:
        sys.path.insert(0, str(ROOT)) if str(ROOT) not in sys.path else None
        from longniang_pcr import __version__ as ver
    except Exception:  # noqa: BLE001
        ver = ""
    return PAGE.replace("__APP_NAME__", WINDOW_TITLE).replace("__VERSION__", ver)


class Server:
    def __init__(self, launcher: Launcher, port: int = 0):
        self.launcher = launcher
        self.token = secrets.token_urlsafe(12)
        self.last_poll = time.time()
        self.seen_page = False
        self.bye = 0.0                      # 界面窗口说“我要关了”的时刻（刷新页面也会说一声，所以还要看之后有没有再来问）
        self.quit = threading.Event()
        self.exiting = False
        self._close_lock = threading.Lock()
        self._closed = False
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a: Any) -> None:      # 不往黑窗口里刷访问记录
                pass

            def _send(self, code: int, body: bytes, ctype: str = "application/json; charset=utf-8") -> None:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def _json(self, obj: Any, code: int = 200) -> None:
                self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"))

            def _ok(self) -> tuple[str, dict[str, list[str]]] | None:
                u = urllib.parse.urlsplit(self.path)
                q = urllib.parse.parse_qs(u.query)
                origin = self.headers.get("Origin", "")
                if q.get("t", [""])[0] != outer.token or (origin and urllib.parse.urlsplit(origin).hostname not in ("127.0.0.1", "localhost")):
                    self._send(403, "口令不对".encode("utf-8"), "text/plain; charset=utf-8")
                    return None
                return u.path, q

            def do_GET(self) -> None:                    # noqa: N802
                if self.path == "/internal/mzq":
                    la = outer.launcher
                    session, key = la.mzq_session, la.mzq_key
                    if (not key or not session or la.closing or self.headers.get("Origin")
                            or not secrets.compare_digest(self.headers.get("X-MZQ-Key", ""), key)):
                        self._json({}, 403)
                        return
                    try:
                        result = session.acquire(json.loads(self.headers["X-MZQ-Config"]),
                                                 int(self.headers["X-MZQ-Failed"]))
                    except Exception as exc:
                        result = {"error": str(exc)}
                    self._json(result)
                    return
                got = self._ok()
                if got is None:
                    return
                path, q = got
                if path == "/":
                    outer.seen_page = True
                    self._send(200, page_html().encode("utf-8"), "text/html; charset=utf-8")
                elif path == "/api/unit-notices":
                    self._json({"items": outer.launcher.unit_notices()})
                elif path == "/api/release":
                    la = outer.launcher
                    try:
                        net = update.Net(timeout=6)
                        best = update.available(la.root, net)
                        with la.lock:
                            if not la.running() or la.job.key != UPGRADE:
                                la.update_tag = best[1] if best else None
                            tag = la.update_tag
                        result = {"ok": True, "tag": tag}
                        if q.get("notes") == ["1"]:
                            result["notes"] = update.preview_notes(la.root, net, tag)
                        self._json(result)
                    except (update.UpdateError, OSError) as exc:
                        self._json({"ok": False, "msg": str(exc)})
                elif path == "/api/menu":
                    try:
                        settings = _settings_document(outer.launcher.root / "config/settings.json")
                    except (ValueError, OSError):
                        settings = {"update_check": False}
                    self._json({"groups": outer.launcher.menu(),
                                "update_check": settings.get("update_check", True) is True,
                                "auto_install": settings.get("auto_install") is True,
                                "first_run": first_run_needed(outer.launcher.root),
                                "mzq": mzq_manager.check_status(outer.launcher.root)})
                elif path == "/api/mzq":
                    self._json(mzq_manager.check_status(outer.launcher.root))
                elif path in ("/api/replays", "/api/replay"):
                    from longniang_pcr.decision_replay import runs, snapshot
                    from tools.decision_replay import render
                    try:
                        files = runs(outer.launcher.root)
                        if path == "/api/replays":
                            self._json(list(files))
                            return
                        selected = files.get(q.get("run", [""])[0])
                        if selected is None:
                            self._json({}, 404)
                            return
                        self._json({"html": render(snapshot(selected))})
                    except (ValueError, OSError):
                        self._json({}, 422)
                elif path == "/api/stats":
                    self._json(stats(outer.launcher.root))
                elif path == "/api/openings":
                    try:
                        self._json({"ok": True, **opening_settings(outer.launcher.root)})
                    except (OSError, ValueError, ImportError) as exc:
                        self._json({"ok": False, "msg": f"无法读取开局选人：{exc}"}, 400)
                elif path == "/api/mastery":
                    try:
                        self._json({"ok": True, "roles": mastery_fields(outer.launcher.root)})
                    except (OSError, ValueError) as exc:
                        self._json({"ok": False, "msg": f"无法读取职能强化：{exc}"}, 400)
                elif path == "/api/ping":
                    self._json({"ok": True, "app": "longniang-pcr", "closing": outer.launcher.closing})
                elif path == "/logo.png":
                    try:
                        self._send(200, LOGO.read_bytes(), "image/png")
                    except OSError:
                        self._send(404, b"no logo", "text/plain")
                elif path == "/api/state":
                    outer.last_poll = time.time()
                    try:
                        since = int(q.get("since", ["0"])[0])
                    except ValueError:
                        since = 0
                    self._json(outer.launcher.state(since))
                else:
                    self._send(404, b"not found", "text/plain")

            def do_POST(self) -> None:                   # noqa: N802
                got = self._ok()
                if got is None:
                    return
                path, _q = got
                try:
                    n = int(self.headers.get("Content-Length", "0") or 0)
                    body = json.loads(self.rfile.read(min(n, 65536)).decode("utf-8") or "{}") if n else {}
                except Exception:  # noqa: BLE001
                    body = {}
                la = outer.launcher
                if path == "/api/unit-notices":
                    try:
                        la.dismiss_notices(body.get("ids") if isinstance(body, dict) else None)
                        ok, msg = True, ""
                    except (ValueError, OSError) as exc:
                        ok, msg = False, f"无法保存通知设置：{exc}"
                elif path == "/api/mzq/open-folder":
                    folder = paths.mzq_dir()
                    try:
                        if not folder.is_dir():
                            ok, msg = False, f"尚未创建安装目录，请先下载或导入 MZQ。\n{folder}"
                        else:
                            os.startfile(str(folder.resolve()))
                            ok, msg = True, ""
                    except OSError as exc:
                        ok, msg = False, f"无法打开目录 {folder}：{exc}"
                elif path == "/api/run":
                    ok, msg = la.start(str(body.get("key", "")), body.get("opts") if isinstance(body.get("opts"), dict) else {})
                elif path == "/api/input":
                    ok, msg = la.send(str(body.get("text", ""))[:200])
                elif path == "/api/openings":
                    try:
                        with la.lock:
                            save_opening(la.root, body)
                    except (OSError, ValueError) as exc:
                        self._json({"ok": False, "msg": f"无法保存开局选人：{exc}"}, 400)
                    else:
                        self._json({"ok": True})
                    return
                elif path == "/api/mastery":
                    try:
                        with la.lock:
                            save_mastery(la.root, body.get("mastery") if isinstance(body, dict) else None)
                    except (OSError, ValueError) as exc:
                        self._json({"ok": False, "msg": f"无法保存职能强化：{exc}"}, 400)
                    else:
                        self._json({"ok": True, "msg": ""})
                    return
                elif path == "/api/stop":
                    with la.lock:
                        ok, msg = (False, "正在完全退出…") if la.closing else la.stop(bool(body.get("force")))
                elif path in ("/api/exit", "/api/quit"):
                    with la.lock:
                        la.closing = outer.exiting = True
                    try:
                        # 当前连接仍可回复。先回收任务、MZQ 和监听端口，再允许窗口关闭。
                        outer.close()
                        self._json({"ok": True, "msg": ""})
                    finally:
                        outer.quit.set()
                    return
                elif path == "/api/restart":                 # 界面看到“重置好了”以后叫的：这个后台退出，main() 接着重新打开
                    ok, msg = bool(la.restart), "" if la.restart else "没有重置过，不用重新打开"
                    if la.restart:
                        outer.quit.set()
                elif path == "/api/bye":
                    ok, msg = True, ""
                    outer.bye = time.time()
                else:
                    self._send(404, b"not found", "text/plain")
                    return
                self._json({"ok": ok, "msg": msg})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", port), H)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        launcher.mzq_port = self.port
        self.url = f"http://127.0.0.1:{self.port}/?t={self.token}"

    def serve(self) -> None:
        threading.Thread(target=self.httpd.serve_forever, args=(0.05,), name="gui-http", daemon=True).start()

    def window_closed(self) -> bool:
        """界面窗口是不是真的关了：它说过要关，之后 4 秒多都没再来问过。"""
        return bool(self.bye) and time.time() - self.bye > 4.0 and self.last_poll < self.bye

    def close(self, wait: float = STOP_WAIT_S) -> None:
        with self._close_lock:
            if self._closed:
                return
            try:
                self.launcher.shutdown_all(wait)
            finally:
                self.httpd.shutdown()
                self.httpd.server_close()
                self._closed = True


WINDOW_SIZE = (440, 620)      # 逻辑像素
WINDOW_TITLE = "龙娘PCR·阿吉魔改版"


def close_app_windows(port: int) -> None:
    if sys.platform != "win32":
        return
    import ctypes
    from ctypes import wintypes

    api = ctypes.windll.user32
    title = f"{WINDOW_TITLE} · 127.0.0.1:{port}"
    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    api.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]

    @callback
    def close_matching(hwnd: Any, _param: Any) -> bool:
        window_class = ctypes.create_unicode_buffer(80)
        window_title = ctypes.create_unicode_buffer(300)
        api.GetClassNameW(hwnd, window_class, len(window_class))
        api.GetWindowTextW(hwnd, window_title, len(window_title))
        if window_class.value.startswith("Chrome_WidgetWin") and (
            window_title.value == title or window_title.value.startswith(title + " - ")
        ):
            api.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
        return True

    api.EnumWindows(close_matching, 0)


def open_window(url: str) -> str:
    """用 Edge / Chrome 的“应用窗口”打开（没有地址栏，看着就是个普通窗口）；都没有就用默认浏览器。返回用的是什么。"""
    if sys.platform == "win32":
        cands = []
        for env in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
            base = os.environ.get(env)
            if base:
                cands += [Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
                          Path(base) / "Google" / "Chrome" / "Application" / "chrome.exe"]
        for exe in cands:
            if exe.exists():
                try:
                    # 独立配置避免复用桌面浏览器的窗口布局。尺寸只在创建时指定。
                    local = Path(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir())
                    profile = local / "LongniangPCR" / "Browser" / exe.stem
                    subprocess.Popen([  # noqa: S603
                        str(exe), f"--user-data-dir={profile}", "--no-first-run",
                        "--no-default-browser-check", "--disable-background-mode",
                        f"--window-size={WINDOW_SIZE[0]},{WINDOW_SIZE[1]}", f"--app={url}&app=1",
                    ])
                    return exe.stem
                except OSError:
                    continue
    try:
        import webbrowser

        if webbrowser.open(url):
            return "默认浏览器"
    except Exception:  # noqa: BLE001
        pass
    return ""


# ---- 只开一个：再双击一次时，把已经开着的那个界面再打开一个窗口，而不是再起一个后台（两个后台会抢着点游戏）----
def lock_path() -> Path:
    base = os.environ.get("LNPCR_RUNTIME") or os.path.join(os.environ.get("LOCALAPPDATA", str(Path.home() / ".cache")), "longniang-pcr")
    return Path(base) / "gui.json"


def running_instance(path: Path | None = None) -> str:
    """已经有一个界面后台在跑的话，返回它的地址；没有返回空串。"""
    path = path or lock_path()
    deadline = time.monotonic() + 60
    while True:
        try:
            d = json.loads(path.read_text(encoding="utf-8"))
            url = f"http://127.0.0.1:{int(d['port'])}/api/ping?t={urllib.parse.quote(str(d['token']))}"
            with urllib.request.urlopen(url, timeout=1.0) as r:          # noqa: S310  只连本机
                state = json.loads(r.read())
            if state.get("app") != "longniang-pcr":
                return ""
            if not state.get("closing"):
                return f"http://127.0.0.1:{int(d['port'])}/?t={d['token']}"
        except (OSError, HTTPException, ValueError, KeyError, TypeError, AttributeError):
            return ""
        if time.monotonic() >= deadline:
            raise RuntimeError("上一个龙娘后台仍在退出，请等任务或程序更新结束。")
        time.sleep(0.1)


@contextmanager
def _instance_guard():
    """连续双击时，串行检查、登记与删除后台地址。进程退出时系统释放文件锁。"""
    if sys.platform != "win32":
        yield
        return
    import msvcrt
    path = lock_path().with_suffix(".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as guard:
        guard.seek(0)
        msvcrt.locking(guard.fileno(), msvcrt.LK_LOCK, 1)
        try:
            yield
        finally:
            msvcrt.locking(guard.fileno(), msvcrt.LK_UNLCK, 1)


def write_lock(srv: "Server", path: Path | None = None) -> None:
    path = path or lock_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"port": srv.port, "token": srv.token, "pid": os.getpid()}), encoding="utf-8")
    except OSError:
        pass


def clear_lock(srv: "Server", path: Path | None = None) -> None:
    path = path or lock_path()
    try:
        if json.loads(path.read_text(encoding="utf-8")).get("token") == srv.token:
            path.unlink()
    except Exception:  # noqa: BLE001
        pass


def watch(srv: "Server", say: Any = print, tick: float = 1.0, silent_s: float = SILENT_S) -> str:
    """守着，直到该退出了。返回原因：quit（点了退出）/ closed（窗口关了）/ silent（很久没有界面的消息）/ interrupt。"""
    last_tick = time.time()
    try:
        while not srv.quit.wait(tick):
            now = time.time()
            if now - last_tick > 20:                 # 电脑睡了一觉刚醒：界面还没来得及问，别当成窗口没了
                srv.last_poll = now
            last_tick = now
            if srv.launcher.restart and now - srv.launcher.restart > RESTART_WAIT_S:      # 重置好了，界面一直没来叫：不等了，自己重新打开
                say("  更新好了，重新打开界面。")
                return "restart"
            if srv.window_closed():
                say("  界面窗口关了，退出。")
                return "closed"
            # 很久没有界面的消息：窗口多半是没了。有功能在跑时不因为这个掐它（窗口被游戏挡住、最小化时浏览器会放慢询问；
            # 要停随时按 F12，再双击一次启动也能把界面找回来），等它跑完再退出
            if now - srv.last_poll > silent_s and not srv.launcher.running():
                say("  很久没有收到界面的消息了，退出。")
                return "silent"
    except KeyboardInterrupt:
        return "interrupt"
    return "quit"


def relaunch(windowless: bool = True, popen: Any = subprocess.Popen, root: Path = ROOT) -> bool:
    """更新以后重新打开界面：叫“龙娘pcr.exe”再启动一次（这时候磁盘上已经是新版本的代码了）。exe 不在就直接用 Python 起。"""
    exe = Path(os.environ.get("LNPCR_EXE") or root / "龙娘pcr.exe")
    cmd = [str(exe)] if exe.exists() else [sys.executable, str(root / "tools" / "menu.py"), "window" if windowless else "gui"]
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    try:
        popen(cmd, cwd=str(root), close_fds=True, creationflags=flags)      # noqa: S603
        return True
    except OSError as e:
        print(f"  没能重新打开界面（{e}），请自己再双击一次“龙娘pcr.exe”。")
        return False


def _auto_cleanup(root: Path) -> None:
    try:
        from longniang_pcr import config, runlog

        runlog.auto_cleanup(config.load(), runs_root=paths.tag_scoring_runs_dir(root), report_dir=root / "排查包")
    except Exception:  # noqa: BLE001
        pass


def main(items: dict[str, tuple], extra: dict[str, tuple], release: bool = False, windowless: bool = False) -> int:
    with _instance_guard():
        url = running_instance()
        if not url:
            launcher = Launcher(items, extra, release)
            srv = Server(launcher)
            srv.serve()
            write_lock(srv)
    if url:                                          # 已经开着：再给它开一个窗口就行
        open_window(url)
        return 0
    try:
        threading.Thread(target=_auto_cleanup, args=(srv.launcher.root,), name="gui-auto-cleanup", daemon=True).start()
    except RuntimeError:
        pass
    launcher.warm_mzq()
    how = open_window(srv.url)
    print("")
    print("  图形界面已经打开" + (f"（{how}）" if how else "失败了，请自己用浏览器打开下面的地址") + "。")
    print(f"  地址：{srv.url}")
    if not windowless:
        print("  这个黑窗口是它的后台，留着别关；关掉界面窗口工具就退出了。")
    if not how and windowless:                       # 没有黑窗口、界面又没打开：留着后台也没人看得见，直接退出并报错
        try:
            srv.close(0)
        finally:
            with _instance_guard():
                clear_lock(srv)
        raise RuntimeError("没能打开界面窗口（没找到 Edge / Chrome，默认浏览器也没打开）")
    srv.last_poll = time.time()
    try:
        watch(srv)
    finally:
        try:
            srv.close()
        finally:
            with _instance_guard():
                clear_lock(srv)
            if srv.exiting:
                close_app_windows(srv.port)
    if srv.launcher.restart and not srv.exiting:      # 清除测试分支记录后重新打开界面
        relaunch(windowless)
    return 0
