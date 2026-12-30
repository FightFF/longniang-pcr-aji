"""The GUI owns verified workers. A maze job only borrows their loopback ports."""
from __future__ import annotations

import json
import threading
import time

from . import mzq_service as mzq


def revision(config):
    """Cheap metadata check between jobs. The normal startup still verifies file hashes."""
    raw = config.read_bytes()
    cfg = json.loads(raw)
    server = config.parent / cfg.get("server_dir", ".")
    files = {server / name for name in cfg.get("files", {})}
    files.add(server / "PCRCalculatorServer.exe")
    files.update(server.glob("*.db"))
    if cfg.get("probe_request"):
        files.add(config.parent / cfg["probe_request"])
    if "files" not in cfg:
        for folder in (server, server / "client-cache"):
            files.update(folder.glob("manifest_*.json"))
        for name in (*mzq.RF_RESOURCE_FILES, "classdata.tpk", "Data/StreamingAssets/Datas/rainbow.json"):
            if (server / name).is_file():
                files.add(server / name)
    stamps = {}
    for path in files:
        stat = path.stat()
        stamps[path] = (stat.st_size, stat.st_mtime_ns)
    return raw, stamps


def _after_start(config, before, worker):
    after = revision(config)
    if before == after:
        return after
    raw, original = before
    current = after[1]
    if raw != after[0]:
        raise mzq.MzqError("自检期间 MZQ 配置已变化，请重试")
    changed = [p.name for p, stamp in original.items() if current.get(p) != stamp]
    if changed:
        raise mzq.MzqError("自检期间已有资源被修改或移除：" + "、".join(sorted(changed)[:4]))
    cfg = json.loads(raw)
    server = config.parent / cfg.get("server_dir", ".")
    # Only accept new files already fingerprinted by this official worker.
    # Recheck their digest before adopting the post-start revision.
    for path in current.keys() - original.keys():
        name = path.relative_to(server).as_posix()
        if ("files" in cfg or not (worker.bundled or cfg.get("official") is True)
                or worker._rf_resources.get(name) != mzq._file_sha256(path)):
            raise mzq.MzqError(f"自检期间新增未核验资源：{name}，请重试")
    return after


class Session:
    def __init__(self, root, note):
        self.root = root
        self.note = note
        self.lock = threading.Lock()
        self.closed = threading.Event()
        self.workers = {}
        self.starting = None

    def _configs(self):
        path, bundled, _ = mzq.discover_config(self.root)
        relay = mzq._host_config("mzq-relay-local", self.root)
        configs = [(path, bundled)]
        if not bundled and relay.is_file():
            configs.append((relay, False))
        return configs

    def _worker(self, config, bundled, failed_pid):
        entry = self.workers.get(config)
        try:
            current = revision(config)
            if entry:
                worker, previous = entry
                if (previous == current and worker.process.poll() is None
                        and worker.process.pid != failed_pid):
                    return worker, True
                self.workers.pop(config)
                worker.close()
            worker = mzq.MzqService(config, bundled=bundled)
            worker.cancel_start = self.closed
            self.workers[config] = (worker, current)
            self.starting = worker
            try:
                worker.ensure_ready()
            finally:
                self.starting = None
            if self.closed.is_set():
                raise mzq.MzqError("客户端正在关闭")
            self.workers[config] = (worker, _after_start(config, current, worker))
            return worker, False
        except Exception:
            if old := self.workers.pop(config, None):
                old[0].close()
            raise

    def acquire(self, config=None, failed_pid=None):
        with self.lock:
            if self.closed.is_set():
                raise mzq.MzqError("MZQ 会话已结束")
            configs = self._configs()
            for old in set(self.workers) - {p for p, _ in configs}:
                self.workers.pop(old)[0].close()
            for path, bundled in configs:
                if config is not None and str(path) != config:
                    continue
                worker, reused = self._worker(path, bundled, failed_pid)
                if config is not None:
                    return dict(pid=worker.process.pid, port=worker.port, reused=reused,
                                exe=str(worker.launch_exe), readings=worker.relay_readings,
                                ready=worker.rf_ready, coverage=sorted(worker.rf_coverage),
                                resources=worker._rf_resources)
            if config is not None:
                raise mzq.MzqError("客户端与挂机任务的 MZQ 配置不一致，请重新开始")

    def warm(self):
        def run():
            try:
                if not mzq.mzq_status(self.root)["available"] or self.closed.is_set():
                    return
                self.note("MZQ 正在后台自检，可继续操作。")
                start = time.monotonic()
                self.acquire()
                message = f"MZQ 后台自检通过（{time.monotonic()-start:.1f} 秒）。"
            except Exception as exc:
                message = f"MZQ 后台自检失败，启用时将重新检查：{exc}"
            if not self.closed.is_set():
                self.note(message)
                try:
                    log = self.root / "logs" / "mzq-selfcheck.log"
                    log.parent.mkdir(parents=True, exist_ok=True)
                    log.write_text(time.strftime("%Y-%m-%d %H:%M:%S ") + message, encoding="utf-8")
                except OSError:
                    pass
        threading.Thread(target=run, name="gui-mzq-warm", daemon=True).start()

    def close(self):
        self.closed.set()
        # A startup probe can be waiting on HTTP for 120 s under the service lock.
        # Interrupt only the process we are starting, then let its owner reap it.
        starting = self.starting
        process = starting.process if starting is not None else None
        if process is not None and process.poll() is None:
            try:
                process.terminate()
            except OSError:
                pass
        with self.lock:
            while self.workers:
                self.workers.popitem()[1][0].close()
