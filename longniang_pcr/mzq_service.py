"""Manage the private, loopback-only MZQ process for one dragon-maze runner."""
from __future__ import annotations

import atexit
from concurrent.futures import Future
from contextlib import contextmanager
import errno
from functools import cached_property
import hashlib
import http.client
import json
import os
import shutil
import socket
import subprocess
import threading
from tempfile import NamedTemporaryFile, TemporaryDirectory
import time
from pathlib import Path
from typing import Any

from . import paths
from .mzq_inputs import STARTUP_PROBED_CN_RF
from .paths import PROJECT_ROOT, runtime_dir


RF_RESOURCE_FILES = {
    "client-cache/manifest_10071700.json",
    "Data/StreamingAssets/AB/all_battleunitprefab_100601.unity3d",
}
RF_PROBE_LIMIT = 12
RELAY_BUILD_SHA256 = "9403a39e9f23f32866208dfee38c4259dc0d7500064f45f82e0ac2e05beaa6d8"
RF_REQUEST_TIMEOUT = 25.0
RF_PROBE_BUDGET = 50.0  # Leave headroom inside the 60 s single-team review.
_RF_CACHE_LOCK = threading.Lock()
RETRY_COOLDOWN = 20
STARTUP_DISK_HEADROOM = 512 * 1024 * 1024
STARTUP_DISK_HINT = "；请检查本机磁盘剩余空间和 VMware 共享盘访问"


class MzqError(RuntimeError):
    """MZQ cannot start or complete the requested operation."""


class MzqTransientError(MzqError):
    """The service can restart after a cooldown."""


class MzqTimeout(MzqTransientError):
    """The service exceeded a startup or communication deadline."""


class RFProbeTimeout(MzqTimeout):
    """Only the optional skill comparison expired. The process is still alive."""


def _network_path(path: Path) -> bool:
    if path.drive.startswith("\\\\"):
        return True
    if os.name == "nt" and path.anchor:
        import ctypes

        return ctypes.windll.kernel32.GetDriveTypeW(path.anchor) == 4  # DRIVE_REMOTE
    return False


def _startup_disk_hint(path, error):
    if (getattr(error, "errno", None) == errno.ENOSPC
            or getattr(error, "winerror", None) in (39, 112, 999)):
        return STARTUP_DISK_HINT
    try:
        if shutil.disk_usage(path.anchor or path).free < STARTUP_DISK_HEADROOM:
            return STARTUP_DISK_HINT
    except OSError:
        pass
    return ""


def _file_sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _rf_rows(rows):
    if not isinstance(rows, list) or any(
        not isinstance(row, list) or len(row) != 3 or any(type(value) is not int or value <= 0 for value in row)
        for row in rows
    ):
        raise ValueError("MZQ 国服技能证据格式不符")
    return frozenset(map(tuple, rows))


def _read_rf_cache(path, resources):
    try:
        cached = json.loads(path.read_bytes())
        if isinstance(cached, dict) and cached.get("resources") == resources:
            return _rf_rows(cached.get("verified"))
    except (OSError, ValueError, RecursionError):
        pass
    return frozenset()


def _stage_file(source, target, fingerprint, expected):
    def matches(path):
        try:
            return fingerprint(path) == expected
        except FileNotFoundError:
            return False

    if matches(target):
        return
    with NamedTemporaryFile(dir=target.parent, suffix=".tmp", delete=False) as stream:
        pending = Path(stream.name)
    try:
        shutil.copyfile(source, pending)
        if not matches(pending):
            raise MzqError(f"MZQ 本机程序副本指纹不符：{source.name}")
        try:
            os.replace(pending, target)
        except PermissionError:
            # Another launch can publish and open the verified file first on Windows.
            if not matches(target):
                raise
    finally:
        pending.unlink(missing_ok=True)


def _limit_vcpus(process: subprocess.Popen, limit: int) -> None:
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetProcessAffinityMask.argtypes = [wintypes.HANDLE, ctypes.POINTER(ctypes.c_size_t),
                                              ctypes.POINTER(ctypes.c_size_t)]
    kernel.SetProcessAffinityMask.argtypes = [wintypes.HANDLE, ctypes.c_size_t]
    handle = int(process._handle)  # Windows Popen retains the owned process handle.
    allowed, system = ctypes.c_size_t(), ctypes.c_size_t()
    if not kernel.GetProcessAffinityMask(handle, ctypes.byref(allowed), ctypes.byref(system)):
        raise ctypes.WinError(ctypes.get_last_error())
    remaining, mask = allowed.value, 0
    for _ in range(limit):
        if not remaining:
            break
        bit = remaining & -remaining
        mask |= bit
        remaining ^= bit
    if not kernel.SetProcessAffinityMask(handle, mask):
        raise ctypes.WinError(ctypes.get_last_error())


class BorrowedProcess:
    """Only check liveness. The GUI alone owns termination and staging cleanup."""
    def __init__(self, pid):
        import psutil
        self.pid = pid
        try:
            self.handle = psutil.Process(pid)
        except psutil.Error as exc:
            raise MzqTransientError("MZQ 自检后进程已退出") from exc

    def poll(self):
        return None if self.handle.is_running() else 1


class MzqService:
    def __init__(self, config: Path, *, bundled=False):
        self.config = config
        self.bundled = bundled
        self.lock = threading.RLock()
        self._startup_lock = threading.Lock()
        self._startup = None
        self.session = None
        self.failed_pid = None
        self.reused = False
        self.cancel_start = None
        self.process = None
        self.port = None
        self._local_launch = None
        self.unavailable = None
        self._cooldown = None
        self.rf_ready = False
        self.rf_coverage = STARTUP_PROBED_CN_RF
        self._rf_attempted = frozenset()
        self._rf_resources = {}

    def close(self):
        with self.lock:
            self.rf_ready = False
            self._rf_attempted = frozenset()
            self._rf_resources = {}
            if self.session is None and self.process is not None and self.process.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait()
            self.process = None
            self.port = None
            if self._local_launch is not None:
                self._local_launch.cleanup()
                self._local_launch = None

    def verified_rf(self):
        """Return RF coverage for the currently live process."""
        process = self.process
        if self.rf_ready and process is not None and process.poll() is None and process is self.process:
            return self.rf_coverage
        return frozenset()

    @staticmethod
    def _rf_action(request, result, rule, expected):
        uid, skill, replacement = rule
        players = result.get("PlayerList") or ()
        if (result.get("Success") is not True
                or result.get("CurrentSeed") != request["Settings"]["RandomSeed"]
                or len(players) != len(request["PlayerList"])
                or {player.get("unitId") for player in players} != {player["unitId"] for player in request["PlayerList"]}):
            return False
        actions = {event.get("ActionId") for event in (result.get("Stats") or {}).get("SkillExecEvents") or ()
                   if event.get("UnitId") == uid and event.get("SkillId") in (skill, replacement)}
        return actions == {expected}

    def attempted_rf(self):
        return self._rf_attempted if self.verified_rf() else frozenset()

    def probe_rf(self, pairs, *, fallback=None):
        """Check unfamiliar replacements on the current process without spending live battle retries."""
        coverage = self.verified_rf()
        if not coverage or pairs.keys() <= coverage | self._rf_attempted:
            return None
        process = self.process
        job = Future()
        deadline = time.monotonic() + RF_PROBE_BUDGET

        def verify():
            try:
                with self.lock:
                    if process is not self.process or not self.verified_rf():
                        raise MzqTransientError("MZQ 进程已变化，无法核对国服技能")
                    job.set_result(self._probe_rf(pairs, fallback=fallback, deadline=deadline))
            except Exception as exc:
                job.set_exception(exc)

        threading.Thread(target=verify, daemon=True, name="mzq-rf-probe").start()
        return job

    def _probe_rf(self, pairs, *, deadline, fallback=None):
        pending = [rule for rule in pairs if rule not in self.rf_coverage | self._rf_attempted]
        if not pending:
            return {}
        base = fallback
        if probe := self.settings.get("probe_request"):
            base, = json.loads((self.config.parent / probe).read_bytes())
        if base is None:
            raise MzqError("MZQ 动作对照缺少已核对的开战输入")
        before = self.rf_coverage
        verdicts = {}
        try:
            for offset in range(0, len(pending), RF_PROBE_LIMIT):
                batch = pending[offset:offset + RF_PROBE_LIMIT]
                checked = self._compare_rf(base, pairs, batch, support=False, deadline=deadline)
                missed = [rule for rule in batch if not checked[rule]]
                if missed:
                    checked.update(self._compare_rf(base, pairs, missed, support=True, deadline=deadline))
                self._rf_attempted = self._rf_attempted.union(checked)
                verdicts.update(checked)
        finally:
            if proved := self.rf_coverage - before:
                self._save_rf_cache(proved)
        return verdicts

    def _compare_rf(self, base, pairs, rules, *, support, deadline):
        requests = []
        for rule in rules:
            # Some units are defeated before their target skill can fire solo.
            partners = [p for p in base["PlayerList"] if p["unitId"] != rule[0]][:4] if support else []
            requests.extend(dict(base, PlayerList=[*partners, player], SetToggles=[True] * (len(partners) + 1))
                            for player in pairs[rule][:2])
        # A slow first load can exceed 15 s on a VM. Retry only the identical
        # paired request, never add timed-out rules to attempted or verified.
        attempts = 0
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or attempts == 2:
                if not self.verified_rf():
                    raise MzqTransientError("MZQ 动作对照超时且进程已失效")
                phase = "带队" if support else "单人"
                raise RFProbeTimeout(f"MZQ {phase}动作对照超时（{attempts} 次请求，角色 "
                                     + "、".join(str(rule[0]) for rule in rules) + "）")
            attempts += 1
            try:
                replies = self._post(requests, timeout=min(RF_REQUEST_TIMEOUT, remaining), allow_failed=True)
                break
            except TimeoutError:
                if not self.verified_rf():
                    raise MzqTransientError("MZQ 动作对照时进程已失效") from None
        verdicts = {}
        for i, rule in enumerate(rules):
            start = i * 2
            verdicts[rule] = all(self._rf_action(request, reply, rule, action)
                                 for request, reply, action in zip(requests[start:start + 2],
                                                                  replies[start:start + 2], pairs[rule][2:], strict=True))
        proved = {rule for rule, accepted in verdicts.items() if accepted}
        self._rf_attempted = self._rf_attempted | proved
        self.rf_coverage = self.rf_coverage | proved
        return verdicts

    @cached_property
    def settings(self):
        cfg = json.loads(self.config.read_bytes())
        if self.bundled:
            server_dir = cfg.setdefault("server_dir", ".")
            if server_dir not in (".", "server"):
                raise MzqError("龙娘随包 MZQ 的相对路径或自检指纹不完整")
            if "files" in cfg and (
                cfg.get("probe_request") != ("server/startup-probe.json" if server_dir == "server"
                                             else "startup-probe.json")
                or "startup-probe.json" not in cfg["files"]
            ):
                raise MzqError("龙娘随包 MZQ 的相对路径或自检指纹不完整")
        return cfg

    @cached_property
    def affix_orders(self):
        if not self.config.is_file() or "affix_orders" not in self.settings:
            return {}
        cfg = self.settings
        files = cfg["files"]
        order_file, cache_file = (cfg["affix_orders"][key] for key in ("file", "cache"))
        if not {order_file, cache_file} <= files.keys():
            raise MzqError("MZQ EX 词条表缺少运行缓存或文件指纹")
        server = (self.config.parent / cfg["server_dir"]).resolve()
        data = (server / order_file).read_bytes()
        if hashlib.sha256(data).hexdigest() != files[order_file]:
            raise MzqError("MZQ EX 词条表指纹不符")
        stored = json.loads(data)
        if stored["cache_sha256"] != files[cache_file] or not isinstance(stored["items"], dict):
            raise MzqError("MZQ EX 词条表与运行缓存不符")
        return stored["items"]

    def client_players(self, players, canonical_affixes):
        """Translate the client's scanned affixes to this engine's indexes."""
        orders = self.affix_orders
        if not orders:
            return players
        adapted = []
        for player in players:
            slots = {}
            for slot, pairs in player["exEquipSubs"].items():
                if all(value == -1 for value in pairs):
                    slots[slot] = pairs
                    continue
                item = player["exEquip"][int(slot)]
                canonical = canonical_affixes.get(item, ())
                native = orders.get(str(item), ())
                if not native or sorted(native) != list(canonical):
                    raise MzqError(f"MZQ EX 词条索引未与国服装备 {item} 对齐")
                slots[slot] = [native.index(canonical[index]) if i % 2 == 0 and index >= 0 else index
                               for i, index in enumerate(pairs)]
            adapted.append(dict(player, exEquipSubs=slots))
        return adapted

    @staticmethod
    def _rf_resource_names(cfg):
        names = RF_RESOURCE_FILES | {"PCRCalculatorServer.exe"}
        if cache := cfg.get("affix_orders", {}).get("cache"):
            names.add(cache)
        return names | {name for name in cfg.get("files", {}) if name.endswith(".db")}

    @staticmethod
    def _bound_rf(server, cfg, *, resources=None):
        required = MzqService._rf_resource_names(cfg)
        name = cfg.get("rf_evidence")
        if name is None:
            if resources is not None:
                resources.update({key: cfg["files"][key] for key in required})
            return STARTUP_PROBED_CN_RF
        files = cfg["files"]
        if name not in files:
            raise MzqError("MZQ 国服技能证据缺少文件指纹")
        evidence = json.loads((server / name).read_bytes())
        fingerprints = evidence["resources"]
        if not required <= fingerprints.keys() or any(files.get(k) != h for k, h in fingerprints.items()):
            raise MzqError("MZQ 国服技能证据与当前程序或缓存不符")
        checked = _rf_rows(evidence["verified"])
        if not checked:
            raise MzqError("MZQ 国服技能证据格式不符")
        if resources is not None:
            resources.update(fingerprints)
        return STARTUP_PROBED_CN_RF | checked

    def _official_rf_resources(self, server, databases, exe_hash):
        executable = "PCRCalculatorServer.exe"
        # The official server can download a new database while starting.
        databases = set(databases).union(server.glob("*.db"))
        required = {executable, *(db.name for db in databases)}
        try:
            optional = self._rf_resource_names(self.settings) | {
                "classdata.tpk", "Data/StreamingAssets/Datas/rainbow.json",
            }
            for folder in (server, server / "client-cache"):
                optional.update(path.relative_to(server).as_posix() for path in folder.glob("manifest_*.json"))
            names = required | {name for name in optional if (server / name).is_file()}
            return {name: exe_hash if name == executable and exe_hash else _file_sha256(server / name)
                    for name in names}
        except OSError:
            return {}

    def _save_rf_cache(self, proved):
        resources = self._rf_resources
        if not resources:
            return
        path = runtime_dir(create=False) / "mzq" / "rf-cache.json"
        with _RF_CACHE_LOCK:
            pending = None
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                verified = _read_rf_cache(path, resources) | proved
                with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, suffix=".tmp",
                                        delete=False) as stream:
                    pending = Path(stream.name)
                    json.dump({"resources": resources, "verified": sorted(verified)}, stream, sort_keys=True)
                os.replace(pending, path)
            except OSError:
                pass
            finally:
                if pending is not None:
                    try:
                        pending.unlink(missing_ok=True)
                    except OSError:
                        pass

    def _ready_rf(self, coverage, resources):
        self._rf_resources = resources
        path = runtime_dir(create=False) / "mzq" / "rf-cache.json"
        cached = _read_rf_cache(path, resources) if resources else frozenset()
        self._rf_attempted = cached
        self.rf_coverage = coverage | cached
        self.rf_ready = True

    def _post(self, requests, timeout=60, *, allow_failed=False):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        try:
            conn.request("POST", "/simulate", json.dumps(requests, allow_nan=False).encode("utf-8"),
                         {"Content-Type": "application/json; charset=utf-8"})
            response = conn.getresponse()
            if response.status != 200:
                raise MzqError(f"MZQ HTTP {response.status}")
            results = json.loads(response.read())
        finally:
            conn.close()
        if not isinstance(results, list) or len(results) != len(requests):
            raise MzqError("MZQ 响应数量与候选队不符")
        for result in results:
            if not isinstance(result, dict) or (not allow_failed and result.get("Success") is not True):
                reason = result.get("Message") if isinstance(result, dict) else "无效响应"
                raise MzqError(f"MZQ 未完成模拟：{reason}")
        return results

    def _launch_paths(self, server, exe, env, exe_hash):
        extract = server / "bundle-extract"
        temp = server / "temp"
        shared_server = _network_path(server)
        if shared_server or _network_path(extract.resolve()) or _network_path(temp.resolve()):
            local = (runtime_dir(create=False) / "mzq").resolve()
            if _network_path(local):
                raise MzqError("MZQ 本机运行目录在共享盘上，请将 LNPCR_RUNTIME 指向本机磁盘")
            local.mkdir(parents=True, exist_ok=True)
            self._local_launch = TemporaryDirectory(prefix="launch-", dir=local, ignore_cleanup_errors=True)
            launch = Path(self._local_launch.name)
            stage = launch
            extract = local / "bundle-extract"
            if _network_path(extract.resolve()):
                extract = launch / "bundle-extract"
            temp = launch / "temp"
            if shared_server:
                # The executable is memory-mapped. Redirecting extraction alone
                # still leaves executable pages backed by the VMware share.
                if len(exe_hash) != 64 or any(ch not in "0123456789abcdef" for ch in exe_hash):
                    raise MzqError("MZQ 程序 SHA-256 指纹格式不符")
                stage = local / f"stage-{exe_hash}"
                stage.mkdir(exist_ok=True)
                local_exe = stage / exe.name
                _stage_file(exe, local_exe, _file_sha256, exe_hash)
                for name in ("classdata.tpk", "PCRCalculatorServer.staticwebassets.endpoints.json"):
                    source = server / name
                    if source.is_file():
                        _stage_file(source, stage / name, lambda path: path.stat().st_size, source.stat().st_size)
                exe = local_exe
            env.update(DOTNET_CONTENTROOT=str(stage), ASPNETCORE_CONTENTROOT=str(stage),
                       DOTNET_HOSTBUILDER__RELOADCONFIGONCHANGE="false")
        temp.mkdir(exist_ok=True)
        env.update(DOTNET_BUNDLE_EXTRACT_BASE_DIR=str(extract), TEMP=str(temp), TMP=str(temp))
        return exe

    def _borrow(self):
        port, key = self.session
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=360)
        try:
            conn.request("GET", "/internal/mzq", headers={
                "X-MZQ-Key": key, "X-MZQ-Config": json.dumps(str(self.config)),
                "X-MZQ-Failed": str(self.failed_pid or 0)})
            response = conn.getresponse()
            if response.status != 200:
                raise MzqError("客户端 MZQ 会话不可用")
            info = json.loads(response.read())
        except (OSError, http.client.HTTPException) as exc:
            raise MzqTransientError(f"连接客户端 MZQ 失败：{exc}") from exc
        finally:
            conn.close()
        if "error" in info:
            raise MzqError(info["error"])
        self.process = BorrowedProcess(info["pid"])
        self.port = info["port"]
        self.launch_exe = Path(info["exe"])
        self.relay_readings = info["readings"]
        self.reused = info["reused"]
        self.failed_pid = None
        if info["ready"]:
            self._ready_rf(frozenset(map(tuple, info["coverage"])), info["resources"])

    def _start(self):
        if self.process is not None and self.process.poll() is None:
            return
        self.close()
        if self.session is not None:
            return self._borrow()
        if not self.config.is_file():
            raise MzqError("未配置通过国服验证的本机 MZQ")
        cfg = self.settings
        official = "files" not in cfg and (self.bundled or cfg.get("official") is True)
        if not self.bundled and not official and str(cfg.get("worker_host", "")).casefold() != socket.gethostname().casefold():
            raise MzqError("当前主机与配置的 MZQ 运行端不符")
        cpu_limit = cfg.get("cpu_limit")
        if cpu_limit is not None and (type(cpu_limit) is not int or cpu_limit < 1 or os.name != "nt"):
            raise MzqError("MZQ cpu_limit 需要 Windows，并且必须是正整数")
        server = (self.config.parent / cfg["server_dir"]).resolve()
        shared_server = _network_path(server)
        exe = server / "PCRCalculatorServer.exe"
        resources = {}
        if official:
            if not exe.is_file():
                raise MzqError("缺少 PCRCalculatorServer.exe，请先下载或导入官方 MZQ")
            databases = [db for db in server.glob("*.db") if db.is_file()]
            if not databases:
                raise MzqError("缺少 .db 数据库，请运行 --download-db")
            exe_hash = _file_sha256(exe) if shared_server else None
            cache = server
            coverage = STARTUP_PROBED_CN_RF
            probe_request = cfg.get("probe_request")
        else:
            files = cfg["files"]
            if exe.name not in files or not any(name.endswith(".db") for name in files):
                raise MzqError("MZQ 配置缺少程序或母库指纹")
            if not RF_RESOURCE_FILES <= files.keys():
                raise MzqError("MZQ 配置缺少国服 RF 资源或清单指纹")
            for name, expected in files.items():
                if self.cancel_start is not None and self.cancel_start.is_set():
                    raise MzqError("已取消后台自检")
                if name == exe.name and shared_server:
                    continue  # Validate the staged executable that will actually be launched.
                if _file_sha256(server / name) != expected:
                    raise MzqError(f"MZQ 验证文件已变化：{name}")
            if "affix_orders" in cfg and not self.affix_orders:
                raise MzqError("MZQ EX 词条表为空")
            coverage = self._bound_rf(server, cfg, resources=resources)
            probe_request = cfg["probe_request"]
            exe_hash = files[exe.name]
            cache = server / "client-cache"
        if not official or probe_request is not None:
            probes = json.loads((self.config.parent / probe_request).read_bytes())
            expected = cfg["probe_expected"]
            if len(probes) != 1 or not any(
                p["unitId"] == 100601 and p["skillLevel"][0] >= 301 for p in probes[0]["PlayerList"]
            ):
                raise MzqError("启动自检缺少国服高等级茜里")
            if not official and not cache.is_dir():
                raise MzqError("缺少独立国服资源缓存")
        env = os.environ.copy()
        env["PCRCALC_PERSISTENT_DATA_PATH"] = str(cache)
        env.pop("PCRCALC_VERSION_DATA", None)
        if official and "version_data" in cfg:
            env["PCRCALC_VERSION_DATA"] = json.dumps(cfg["version_data"], separators=(",", ":"))
        env.pop("DOTNET_STARTUP_HOOKS", None)
        if cpu_limit is not None:
            env["DOTNET_PROCESSOR_COUNT"] = str(cpu_limit)
        try:
            exe = self._launch_paths(server, exe, env, exe_hash)
            self.launch_exe = exe
            self.relay_readings = None
            self._launch(exe, env, cpu_limit, cwd=server)
            if official and probe_request is None:
                if cfg.get("version_data", {}).get("useJP") is not True:
                    self._ready_rf(coverage, self._official_rf_resources(server, databases, exe_hash))
                return
            result, = self._post(probes, timeout=120)
            if probes[0].get("LabyrinthQuestId"):
                self.relay_readings = all(isinstance(result.get(key), list) and result[key]
                                          for key in ("RelayStart", "RelayEnd"))
        except (OSError, http.client.HTTPException, subprocess.SubprocessError, MzqError) as exc:
            code = self.process.poll() if self.process is not None else None
            if code is not None and code & 0xFFFFFFFF == 0xC0000006:
                raise MzqTransientError(f"MZQ 启动退出，代码 {code}（0xC0000006）{STARTUP_DISK_HINT}") from exc
            disk = (Path(self._local_launch.name) if self._local_launch is not None
                    else runtime_dir(create=False) if shared_server else server)
            hint = _startup_disk_hint(disk, exc)
            if isinstance(exc, (TimeoutError, subprocess.TimeoutExpired)):
                raise MzqTimeout(f"MZQ 启动或自检通信超时：{exc}{hint}") from exc
            if isinstance(exc, MzqError) and not isinstance(exc, MzqTransientError):
                if hint:
                    raise MzqError(f"{exc}{hint}") from exc
                raise
            raise MzqTransientError(f"MZQ 启动或自检通信失败：{exc}{hint}") from exc
        actions = {e.get("ActionId") for e in result["Stats"].get("SkillExecEvents", ())
                   if e.get("UnitId") == 100601}
        # SkillExecEvents reports the first action of each cast, keeping
        # the pre-replacement SkillId even when CN replacement actions run.
        if 100621101 not in actions or 100601101 in actions:
            raise MzqError("国服自检未观察到茜里的六星强化 UB 动作")
        for key in ("Result", "BattleFrames", "TotalDamage"):
            value = result["Stats"][key] if key == "TotalDamage" else result[key]
            if value != expected[key]:
                raise MzqError(f"MZQ 国服自检不一致：{key}")
        if official:
            resources = self._official_rf_resources(server, databases, exe_hash)
        self._ready_rf(coverage, resources)

    def _launch(self, exe, env, cpu_limit, *, cwd):
        if self.cancel_start is not None and self.cancel_start.is_set():
            raise MzqError("已取消后台自检")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        self.process = subprocess.Popen(
            [str(exe), "--server", "--host", "127.0.0.1", "--port", str(self.port)],
            cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if cpu_limit is not None:
            _limit_vcpus(self.process, cpu_limit)
        deadline = time.monotonic() + 150
        while time.monotonic() < deadline:
            if self.cancel_start is not None and self.cancel_start.is_set():
                raise MzqError("已取消后台自检")
            if self.process.poll() is not None:
                raise MzqTransientError(f"MZQ 启动退出，代码 {self.process.returncode}")
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=0.5):
                    pass
                address = f"127.0.0.1:{self.port}".encode("ascii")
                table = subprocess.check_output(["netstat.exe", "-ano", "-p", "TCP"], timeout=5,
                                                creationflags=subprocess.CREATE_NO_WINDOW)
                rows = [line.split() for line in table.splitlines()]
                owners = [row[-1] for row in rows if len(row) == 5 and row[1] == address
                          and row[2] == b"0.0.0.0:0"]
                if owners != [str(self.process.pid).encode("ascii")]:
                    raise MzqError("回环端口的监听进程与当前 MZQ 不符")
                break
            except OSError:
                time.sleep(0.15)
        else:
            raise MzqTimeout("MZQ 启动超时")

    def _blocked_error(self):
        if self.unavailable is not None:
            return MzqError(self.unavailable)
        cooldown = self._cooldown
        if cooldown is not None:
            until, error_type, reason = cooldown
            if time.monotonic() < until:
                return error_type(f"MZQ 冷却中：{reason}")
        return None

    def _cool_down(self, error):
        self.close()
        self._cooldown = (time.monotonic() + RETRY_COOLDOWN, type(error), str(error))

    def _ensure_started(self):
        if (error := self._blocked_error()) is not None:
            raise error
        try:
            self._start()
        except MzqTransientError as exc:
            self._cool_down(exc)
            raise
        except (OSError, ValueError, TypeError, KeyError, IndexError, MzqError) as exc:
            self.close()
            self.unavailable = str(exc)
            raise MzqError(self.unavailable) from exc
        self._cooldown = None

    def simulate_many(self, requests):
        if not requests:
            return []
        with self.lock:
            probed = self._rf_attempted & self.rf_coverage
            for attempt in range(2):
                self._ensure_started()
                if not probed <= self.rf_coverage:
                    raise MzqError("MZQ 已重启，临时补录的国服技能需要重新验证")
                try:
                    keys = [json.dumps(r, sort_keys=True, separators=(",", ":"), allow_nan=False)
                            for r in requests]
                    unique = dict(zip(keys, requests))
                    results = dict(zip(unique, self._post(list(unique.values()))))
                    return [results[k] for k in keys]
                except (OSError, http.client.HTTPException) as exc:
                    if self.session is not None:
                        self.failed_pid = self.process.pid
                    if attempt:
                        error_type = MzqTimeout if isinstance(exc, TimeoutError) else MzqTransientError
                        error = error_type(f"MZQ 通信失败：{exc}")
                        self._cool_down(error)
                        raise error from exc
                    self.close()
                except (ValueError, TypeError) as exc:
                    raise MzqError(f"MZQ 响应格式错误：{exc}") from exc

    def ensure_ready(self):
        """Start the worker and run the configured startup checks."""
        with self.lock:
            self._ensure_started()

    def prewarm(self):
        if not self.config.is_file() or self.verified_rf():
            return None
        with self._startup_lock:
            if self._startup is not None and not self._startup.done():
                return self._startup
            ready = self._startup = Future()
            if (error := self._blocked_error()) is not None:
                ready.set_exception(error)
                return ready
            ready.set_running_or_notify_cancel()

            def start():
                try:
                    self.ensure_ready()
                except MzqError as exc:
                    ready.set_exception(exc)
                else:
                    ready.set_result(None)

            threading.Thread(target=start, daemon=True, name="mzq-prewarm").start()
            return ready


def _host_config(name, project_root):
    root = project_root / "config"
    local = root / f"{name}.{socket.gethostname()}.json"
    return local if local.is_file() else root / f"{name}.json"


def _prefer_local_relay(independent: Path, local: Path) -> bool:
    # 普通下载版可能没有接力扩展。两种模式共用同一个已验证构建，避免重复启动。
    try:
        cfg = json.loads(independent.read_bytes())
        if not isinstance(cfg, dict) or "files" in cfg or cfg.get("official") is not True:
            return False
        bundle = json.loads(local.read_bytes())
        folder = bundle.get("server_dir", ".")
        return (folder in (".", "server")
                and bundle["files"]["PCRCalculatorServer.exe"] == RELAY_BUILD_SHA256
                and (local.parent / folder / "PCRCalculatorServer.exe").is_file()
                and (local.parent / folder / "startup-probe.json").is_file()
                and any((local.parent / folder).glob("*.db")))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


def discover_config(project_root: Path | None = None) -> tuple[Path, bool, str]:
    root = project_root or PROJECT_ROOT
    resource_dir = paths.mzq_dir()
    if os.environ.get("LNPCR_MZQ_DIR"):
        override = resource_dir / "bundled.json"
        if override.is_file():
            return override, True, "环境变量目录"
        resource_dir = paths.runtime_dir(create=False) / "mzq"
    local = root / "mzq" / "bundled.json"
    if local.is_file() and _prefer_local_relay(resource_dir / "bundled.json", local):
        return local, True, "内置接力版"
    for folder, source in ((resource_dir, "独立资源目录"), (root / "mzq", "内置目录")):
        config = folder / "bundled.json"
        if config.is_file():
            return config, True, source
    return _host_config("mzq-local", root), False, "本机配置"


def mzq_status(project_root: Path | None = None) -> dict[str, Any]:
    """只核对配置和必要文件，指纹与自检由启动流程处理。"""
    config, bundled, source = discover_config(project_root)
    server = config.parent
    try:
        cfg = json.loads(config.read_bytes())
        if not isinstance(cfg, dict):
            raise ValueError("配置应为 JSON 对象")
        server_dir = cfg.get("server_dir", "." if bundled else None)
        if not isinstance(server_dir, str) or not server_dir:
            raise ValueError("缺少有效的 server_dir")
        if bundled and server_dir not in (".", "server"):
            raise ValueError("MZQ 资源应与 bundled.json 同目录，或放在 server 子目录")
        server = (config.parent / server_dir).resolve()
        if not bundled and str(cfg.get("worker_host", "")).casefold() != socket.gethostname().casefold():
            reason = "当前主机与配置的 MZQ 运行端不符"
        elif not (server / "PCRCalculatorServer.exe").is_file():
            reason = "缺少 PCRCalculatorServer.exe"
        elif not any(db.is_file() for db in server.glob("*.db")):
            reason = "缺少 .db 数据库"
        else:
            reason = ""
    except FileNotFoundError:
        reason = "未找到 MZQ 配置"
    except (OSError, RuntimeError, ValueError) as exc:
        reason = f"无法读取 MZQ 配置或资源：{exc}"
    return {"available": not reason, "source": source, "dir": str(server),
            "config": str(config), "reason": reason}


_config_path, _bundled, _ = discover_config()
_service = MzqService(_config_path, bundled=_bundled)
_relay_config = _host_config("mzq-relay-local", PROJECT_ROOT)
_relay = MzqService(_relay_config) if not _service.bundled and _relay_config.is_file() else _service
if os.environ.get("LNPCR_MZQ_SESSION"):
    _service.session = _relay.session = json.loads(os.environ.pop("LNPCR_MZQ_SESSION"))
simulate_many = _service.simulate_many
verified_rf = _service.verified_rf
verified_relay_rf = _relay.verified_rf
if _service.session is None:
    atexit.register(_service.close)
    if _relay is not _service:
        atexit.register(_relay.close)


def client_players(players, canonical_affixes, *, relay=False):
    try:
        return (_relay if relay else _service).client_players(players, canonical_affixes)
    except (OSError, ValueError, TypeError, KeyError, IndexError) as exc:
        raise MzqError(f"MZQ EX 词条索引无法核对：{exc}") from exc


def attempted_rf(*, relay=False):
    return (_relay if relay else _service).attempted_rf()


def probe_rf(pairs, *, relay=False, fallback=None):
    return (_relay if relay else _service).probe_rf(pairs, fallback=fallback)


@contextmanager
def relay_simulator():
    if _relay is _service:
        yield simulate_many
        return
    try:
        yield _relay.simulate_many
    finally:
        if _relay.session is None:
            _relay.close()


def prewarm(*, relay=False):
    """Overlap first startup with roster recognition when a local MZQ is configured."""
    return (_relay if relay else _service).prewarm()


def session_active():
    return _service.session is not None


def session_reused():
    return session_active() and _service.reused and _relay.reused


def wait_for_session(check):
    """Keep the stop button responsive while the GUI finishes the initial probe."""
    if session_active():
        for worker in (_service, _relay):
            startup = worker._startup
            while startup is not None and not startup.done():
                check()
                time.sleep(.1)


def ensure_ready():
    """Require the workers configured for single-team and relay decisions."""
    _service.ensure_ready()
    if _relay is not _service:
        _relay.ensure_ready()


def relay_status():
    return {"config": str(_relay.config), "exe": str(getattr(_relay, "launch_exe", "")),
            "readings": getattr(_relay, "relay_readings", None)}
