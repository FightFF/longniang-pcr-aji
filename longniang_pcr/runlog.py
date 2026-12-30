"""运行日志：每次运行一个文件夹，里面有文字记录、逐步事件和截图，出了问题可以回看。

logs/runs/<时间>_<名字>/
  log.txt        人能直接读的流水账
  events.jsonl   每一步一行（看到了什么页面、打算做什么、实际点了哪里）
  shots/         每一步操作前的截图（JPG）；出错时最后几帧另存为 PNG
"""
from __future__ import annotations

import collections
from concurrent.futures import Future, ThreadPoolExecutor
import json
import os
import re
import stat
import time
from pathlib import Path
from typing import Any, BinaryIO

import numpy as np

from . import config, imgio, paths


MAX_ACTION_SHOTS = 4  # 包括正在写的那一张；积压时等最早的一张，不丢图。


def _lock_file(file: BinaryIO) -> None:
    if os.name == "nt":
        import msvcrt

        msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _run_lock_path(run: Path) -> Path:
    return run.with_name(f".{run.name}.lock")


class RunLog:
    def __init__(self, name: str, echo: bool = True, root: Path | None = None):
        base = root or (paths.logs_dir() / "runs")
        base.mkdir(parents=True, exist_ok=True)
        stem = f"{paths.stamp()}_{name}"
        self.dir = base / stem
        suffix = 1
        # 在运行目录可见前先持锁，保证 GUI 和其他进程能跳过正在写入的日志。
        while True:
            if not self.dir.exists():
                try:
                    self._lock = _run_lock_path(self.dir).open("xb")
                except FileExistsError:
                    pass
                else:
                    break
            suffix += 1
            self.dir = base / f"{stem}_{suffix:04d}"
        try:
            _lock_file(self._lock)
            self.dir.mkdir()
            (self.dir / "shots").mkdir()
            self._log = open(self.dir / "log.txt", "a", encoding="utf-8")
            try:
                self._ev = open(self.dir / "events.jsonl", "a", encoding="utf-8")
            except BaseException:
                self._log.close()
                raise
        except BaseException:
            self._lock.close()
            _unlink(_run_lock_path(self.dir))
            raise
        self.echo = echo
        self.recent: dict[str, dict[str, Any]] = {}
        self.brief = False                           # 窗口里只写干了什么（2026-11-24 晚用户要的：不用写到点击坐标这么细）；log.txt 和 events.jsonl 照旧写全
        self.t0 = time.time()
        self._ring: collections.deque[tuple[float, np.ndarray]] = collections.deque(maxlen=6)
        self._n = 0
        self._shot_writer = ThreadPoolExecutor(max_workers=1, thread_name_prefix="action-shot")
        self._action_shots: collections.deque[Future[int]] = collections.deque()

    def say(self, text: str = "", detail: bool = False) -> None:
        """写一行。detail=True 是“细节”（点在屏幕哪个坐标、按了多少毫秒、地图挪了几个像素、中途的加载画面）：
        brief 打开时这种行只进 log.txt，不在窗口里（界面的“详细输出”）显示。"""
        if self.echo and not (detail and self.brief):
            print(text, flush=True)
        self._log.write(f"[{time.strftime('%H:%M:%S')}] {text}\n")
        self._log.flush()

    def did(self, text: str) -> None:
        """brief 打开时在窗口里写一行“干了什么”（比如 队伍编组：点「战斗开始」）。不进 log.txt——那里有同一下的细节行。"""
        if self.echo and self.brief and not text.strip().startswith((
                "队伍编组：点「名单页签", "队伍编组：点「上场", "队伍编组：点「下场",
                "队伍编组：点「成员栏下场", "队伍编组：名单往")):
            print(text, flush=True)

    def event(self, kind: str, /, **data: Any) -> None:
        rec = {"t": round(time.time() - self.t0, 3), "kind": kind}
        rec.update(data)
        # 每种只保留最后一条，停机时无需回读整夜的日志。
        if kind in ("see", "tap", "swipe", "combined_skip", "combined_relay_skip",
                    "enemy_task_retry", "enemy_task_conflict", "model_replan", "page_stall", "collection_return"):
            self.recent["action" if kind in ("tap", "swipe") else kind] = rec
        elif kind == "battle_start":
            for key in ("combined_skip", "combined_relay_skip", "enemy_task_retry", "enemy_task_conflict", "model_replan"):
                self.recent.pop(key, None)
        self._ev.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
        self._ev.flush()

    def keep(self, img: np.ndarray) -> None:
        """记住最近几帧（只放内存），出错时一起存下来。"""
        self._ring.append((time.time() - self.t0, img))

    def _shot_name(self, tag: str, png: bool) -> str:
        self._n += 1
        return f"{self._n:04d}_{tag}" + (".png" if png else ".jpg")

    def shot(self, img: np.ndarray, tag: str, png: bool = False) -> str:
        name = self._shot_name(tag, png)
        imgio.imwrite(self.dir / "shots" / name, img, imgio.PNG_FAST if png else imgio.JPG_90)
        return name

    def action_shot(self, img: np.ndarray, tag: str) -> str:
        """提交自动操作的标记截图。调用方交出独占缓冲区，提交后不再修改。"""
        while self._action_shots and self._action_shots[0].done():
            self._action_shots.popleft().result()
        if len(self._action_shots) >= MAX_ACTION_SHOTS:
            self._action_shots.popleft().result()
        name = self._shot_name(tag, False)
        self._action_shots.append(self._shot_writer.submit(imgio.imwrite, self.dir / "shots" / name, img, imgio.JPG_90))
        return name

    def dump_recent(self, tag: str = "last") -> list[str]:
        out = []
        for t, img in list(self._ring):
            out.append(self.shot(img, f"{tag}_{t:07.2f}s", png=True))
        self._ring.clear()
        return out

    def crash(self, exc: BaseException, **extra) -> None:
        """工具自己出错了（不是游戏画面的问题）：把出错的位置原样写进记录，再把最近几帧画面存下来。

        不这么做的话，错误只会在黑窗口里闪一下，记录里就只是“写到一半没了下文”（2026-11-17 就是这样）。
        """
        import traceback
        tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        self.say(f"\n  × 工具自己出错了：{type(exc).__name__}: {exc}")
        self.say("  这是程序的毛病，不是你操作的问题。游戏停在当前画面，没有继续点。")
        for line in tb.rstrip().splitlines():
            self.say("    " + line, detail=True)
        try:
            self.event("crash", error=f"{type(exc).__name__}: {exc}", trace=tb, **extra)
            self.dump_recent("crash")
        except Exception:  # noqa: BLE001
            pass

    def close(self) -> None:
        try:
            self._shot_writer.shutdown(wait=True)
            error = None
            while self._action_shots:
                try:
                    self._action_shots.popleft().result()
                except BaseException as exc:
                    if error is None:
                        error = exc
            if error is not None:
                raise error
        finally:
            self._ring.clear()
            for f in (self._log, self._ev):
                try:
                    f.close()
                except Exception:  # noqa: BLE001
                    pass
            self._lock.close()


def _is_link(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _entry_stat(path: Path) -> os.stat_result | None:
    """跳过符号链接和 Windows 目录联接等重解析点。"""
    try:
        info = path.lstat()
    except OSError:
        return None
    return None if _is_link(info) else info


def _children(path: Path) -> list[Path]:
    try:
        return list(path.iterdir())
    except OSError:
        return []


def _cleanup_root(path: Path) -> Path | None:
    path = Path(os.path.abspath(path))
    protected = (paths.PROJECT_ROOT / "data", paths.PROJECT_ROOT / "config",
                 paths.PROJECT_ROOT / "mzq", paths.mzq_dir())
    for folder in protected:
        folder = Path(os.path.abspath(folder))
        if path.is_relative_to(folder) or folder.is_relative_to(path):
            return None
    for folder in (*reversed(path.parents), path):
        info = _entry_stat(folder)
        if info is None or not stat.S_ISDIR(info.st_mode):
            return None
    return path


def _run_dirs(root: Path | None = None) -> list[Path]:
    base = _cleanup_root(root or (paths.PROJECT_ROOT / "logs" / "runs"))
    if base is None:
        return []
    return sorted(d for d in _children(base) if re.fullmatch(r"[0-9]{8}-[0-9]{6}_.+", d.name)
                  and (info := _entry_stat(d)) is not None and stat.S_ISDIR(info.st_mode))


def _run_is_active(run: Path) -> bool:
    marker = _run_lock_path(run)
    try:
        info = marker.lstat()
        if _is_link(info) or not stat.S_ISREG(info.st_mode):
            return True
        with marker.open("r+b") as lock:
            _lock_file(lock)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return False


def _old_runs(keep: int, root: Path | None, skip: Path | None) -> list[Path]:
    if keep <= 0:
        return []
    skipped = Path(os.path.abspath(skip)) if skip is not None else None
    return [d for d in _run_dirs(root)[:-keep] if d != skipped and not _run_is_active(d)]


def _unlink(path: Path) -> bool:
    try:
        path.unlink()
    except OSError:
        return False
    return True


def _rmdir(path: Path) -> bool:
    try:
        path.rmdir()
    except OSError:
        return False
    return True


def _prune_tree(folder: Path, cutoff: float | None = None) -> tuple[int, int]:
    count, freed = 0, 0
    for child in _children(folder):
        info = _entry_stat(child)
        if info is None:
            continue
        if stat.S_ISDIR(info.st_mode):
            removed, size = _prune_tree(child, cutoff)
            count += removed
            freed += size
            _rmdir(child)
        elif stat.S_ISREG(info.st_mode) and (cutoff is None or info.st_mtime < cutoff):
            if _unlink(child):
                count += 1
                freed += info.st_size
    return count, freed


def usage(root: Path | None = None) -> tuple[int, int]:
    """logs/runs 里现在有几次运行的记录、一共占多少字节。"""
    dirs, total = _run_dirs(root), 0
    for d in dirs:
        for f in d.rglob("*"):
            try:
                if f.is_file():
                    total += f.stat().st_size
            except OSError:
                pass
    return len(dirs), total


def prune_shots(keep: int, root: Path | None = None, skip: Path | None = None) -> tuple[int, int]:
    """保留最近 keep 次运行的截图，返回（清了几次运行的截图，腾出多少字节）。"""
    cleared, freed = 0, 0
    for d in _old_runs(keep, root, skip):
        shots = d / "shots"
        info = _entry_stat(shots)
        if info is None or not stat.S_ISDIR(info.st_mode):
            continue
        removed = False
        for f in _children(shots):
            if f.suffix.lower() not in (".jpg", ".png"):
                continue
            info = _entry_stat(f)
            if info is not None and stat.S_ISREG(info.st_mode) and _unlink(f):
                freed += info.st_size
                removed = True
        _rmdir(shots)
        cleared += int(removed)
    return cleared, freed


def prune_runs(keep: int, root: Path | None = None, skip: Path | None = None) -> tuple[int, int]:
    """删除更早的运行目录，返回（完整删除的目录数，腾出多少字节）。"""
    removed, freed = 0, 0
    for run in _old_runs(keep, root, skip):
        _, size = _prune_tree(run)
        freed += size
        _unlink(_run_lock_path(run))
        if _rmdir(run):
            removed += 1
    return removed, freed


def prune_reports(keep: int, report_dir: Path | None = None) -> tuple[int, int]:
    """按修改时间和文件名保留最近 keep 份排查包。"""
    if keep <= 0:
        return 0, 0
    folder = _cleanup_root(report_dir or (paths.PROJECT_ROOT / "排查包"))
    if folder is None:
        return 0, 0
    reports = []
    for report in _children(folder):
        if report.suffix.lower() == ".zip":
            info = _entry_stat(report)
            if info is not None and stat.S_ISREG(info.st_mode):
                reports.append((info.st_mtime_ns, report.name, report, info.st_size))
    removed, freed = 0, 0
    for _, _, report, size in sorted(reports)[:-keep]:
        if _unlink(report):
            removed += 1
            freed += size
    return removed, freed


def prune_tmp(tmp_root: Path | None = None, max_age_hours: float = 24.0) -> tuple[int, int]:
    """删除超过指定时长的临时文件和空子目录。"""
    folder = _cleanup_root(tmp_root or (paths.runtime_dir(create=False) / "tmp"))
    if folder is None:
        return 0, 0
    return _prune_tree(folder, cutoff=time.time() - max_age_hours * 3600)


def auto_cleanup(cfg: dict[str, Any] | None = None, *, runs_root: Path | None = None,
                 report_dir: Path | None = None, tmp_root: Path | None = None,
                 skip: Path | None = None) -> dict[str, Any]:
    """按设置执行清理，三个保留项均关闭时也跳过临时文件清理。"""
    logs = (cfg or {}).get("logs") or {}
    if not isinstance(logs, dict):
        logs = {}

    def retention(key: str) -> int:
        try:
            return int(logs.get(key, config.DEFAULTS["logs"][key]))
        except (TypeError, ValueError, OverflowError):
            return 0

    keep_runs = retention("keep_runs")
    keep_shots = retention("keep_shots")
    keep_reports = retention("keep_reports")
    if not any(keep > 0 for keep in (keep_runs, keep_shots, keep_reports)):
        return dict(runs=0, shots=0, reports=0, tmp=0, freed=0)

    runs, run_bytes = prune_runs(keep_runs, root=runs_root, skip=skip)
    shots, shot_bytes = prune_shots(keep_shots, root=runs_root, skip=skip)
    reports, report_bytes = prune_reports(keep_reports, report_dir=report_dir)
    tmp, tmp_bytes = prune_tmp(tmp_root)
    return dict(runs=runs, shots=shots, reports=reports, tmp=tmp,
                freed=run_bytes + shot_bytes + report_bytes + tmp_bytes)
