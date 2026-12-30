"""独立 MZQ 资源的检查、导入、官方下载和数据库更新。"""
from __future__ import annotations

import argparse
import hashlib
from http.client import HTTPException
import json
import os
import re
from pathlib import Path, PureWindowsPath
import shutil
import socket
import stat
import subprocess
import sys
import time
from tempfile import TemporaryDirectory, mkdtemp
from urllib.request import Request, urlopen
from zipfile import BadZipFile, ZipFile

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from longniang_pcr import mzq_service, paths


DOWNLOAD_INFO = {
    "repo": "cc004/PCRCalculator",
    "source_url": "https://github.com/cc004/PCRCalculator",
    "releases_url": "https://github.com/cc004/PCRCalculator/releases",
    "rainbow_url": "https://raw.githubusercontent.com/cc004/PCRCalculator/master/Assets/StreamingAssets/Datas/rainbow.json",
    "license_name": "MZQ Noncommercial and Source-Sharing License 1.0",
    "approx_size": "约 142 MB",
    "target_dir": str(paths.mzq_dir()),
    "import_dir": str(paths.PROJECT_ROOT / "导入"),
}
API_URL = f"https://api.github.com/repos/{DOWNLOAD_INFO['repo']}/releases/latest"
EXE_NAME = "PCRCalculatorServer.exe"
CONFIG_NAME = "bundled.json"
RAINBOW_REL = Path("Data/StreamingAssets/Datas/rainbow.json")
RAINBOW_MIN = 1 << 20
RAINBOW_2111 = "5485d51a1c0c670d9eb48f1b1d401ff31be326240455c6a704cdeb46c279476e"
VERSION_DATA = {"useJP": False}
IMPORT_HINT = "可用浏览器从官方发布页下载 Windows 包，放进「导入」文件夹后运行 --import。"
DB_HINT = "缺少 .db 数据库。请点击「下载 MZQ 数据库」联网下载（命令行 --download-db），也可导入含国服 .db 的完整独立包。"


def _download_info(project_root=None):
    return dict(DOWNLOAD_INFO, target_dir=str(paths.mzq_dir()),
                import_dir=str(Path(project_root or paths.PROJECT_ROOT) / "导入"))


def check_status(project_root=None) -> dict:
    """查询配置和资源文件，供 CLI 和 GUI 使用。"""
    status = mzq_service.mzq_status(Path(project_root) if project_root is not None else None)
    info = _download_info(project_root)
    server = Path(status["dir"])
    if server == (Path(info["target_dir"]) / "server").resolve() and (server / EXE_NAME).is_file():
        try:
            cfg = json.loads(Path(status["config"]).read_bytes())
            if isinstance(cfg, dict) and cfg.get("official") and not _has_cn_database(server):
                status.update(available=False, reason="已安装 MZQ，缺少国服数据库，请点击「下载 MZQ 数据库」")
        except (OSError, ValueError):
            pass
    return dict(status, target_dir=info["target_dir"], import_dir=info["import_dir"], download_info=info)


def _failure(reason, say, **fields):
    say(reason)
    return dict(fields, ok=False, reason=reason, message=reason)


def _unpack(source, destination):
    with ZipFile(source) as archive:
        members = []
        for member in archive.infolist():
            name = member.orig_filename.replace("\\", "/")
            parts = name.rstrip("/").split("/")
            if (any(part in ("", ".", "..") or part.endswith((".", " "))
                    or ":" in part or "\0" in part or PureWindowsPath(part).is_reserved()
                    for part in parts)
                    or stat.S_ISLNK(member.external_attr >> 16)):
                raise ValueError(f"ZIP 含不安全路径或链接：{member.orig_filename}")
            members.append((member, destination.joinpath(*parts), name.endswith("/")))
        for member, output, is_directory in members:
            if is_directory:
                output.mkdir(parents=True, exist_ok=True)
            else:
                output.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(member) as reader, output.open("xb") as writer:
                    shutil.copyfileobj(reader, writer)


def _is_link(path):
    info = path.lstat()
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _reject_source_links(folder, names):
    for name in names:
        entry = Path(folder) / name
        if _is_link(entry):
            raise ValueError(f"导入包含链接或重解析点：{entry}")
    return ()


def _prepare(source, staging):
    content = staging / "content"
    if _is_link(source):
        raise ValueError(f"导入路径是链接或重解析点：{source}")
    if source.is_dir():
        shutil.copytree(source, content, ignore=_reject_source_links)
    else:
        if source.suffix.lower() != ".zip":
            raise ValueError("请选择 ZIP 压缩包或解压后的文件夹")
        _unpack(source, content)

    configs = sorted(path for path in content.rglob(CONFIG_NAME) if path.is_file())
    if configs:
        config = content / CONFIG_NAME
        if not config.is_file():
            if len(configs) != 1:
                raise ValueError("发现多个 bundled.json，请指定其中一个独立资源包")
            config = configs[0]
        settings = json.loads(config.read_bytes())
        if not isinstance(settings, dict) or settings.get("server_dir", ".") not in (".", "server"):
            raise ValueError("bundled.json 的 server_dir 应为 . 或 server")
        server = config.parent / settings.get("server_dir", ".")
        if not (server / EXE_NAME).is_file():
            raise ValueError(f"完整资源包缺少 {EXE_NAME}")
        if not _has_db(server):
            raise ValueError("完整资源包缺少 .db 数据库")
        return config.parent, "bundled", False

    servers = sorted(exe.parent for exe in content.rglob(EXE_NAME)
                     if exe.is_file() and exe.parent.name == "server")
    if (content / "server" / EXE_NAME).is_file():
        server = content / "server"
    elif len(servers) == 1:
        server = servers[0]
    else:
        raise ValueError(f"需要一个包含 server/{EXE_NAME} 的官方包")
    rainbow = server / RAINBOW_REL
    if not rainbow.exists():
        suffix = RAINBOW_REL.parts[1:]
        for candidate in sorted(content.rglob(rainbow.name)):
            if (candidate.parts[-len(suffix):] == suffix and candidate.is_file()
                    and candidate.stat().st_size >= RAINBOW_MIN):
                rainbow.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(candidate, rainbow)
                break
    install = staging / "install"
    install.mkdir()
    server.rename(install / "server")
    (install / CONFIG_NAME).write_text(
        json.dumps({"server_dir": "server", "cpu_limit": 2, "official": True,
                    "version_data": VERSION_DATA}, indent=2) + "\n", encoding="utf-8"
    )
    return install, "official", not _has_db(install / "server")


def _has_db(server):
    return any(db.is_file() for db in server.glob("*.db"))


OFFICIAL_MANIFEST = Path(__file__).resolve().parents[1] / "data/mzq_official_2111.json"
RECEIPT = ".official-release.json"


def _sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _package_files(install):
    return {p.relative_to(install).as_posix(): _sha256(p)
            for p in install.rglob("*") if p.is_file()}


def _matches_files(target, files):
    """只核对包内文件，允许安装后新增数据库、缓存和更新过的彩虹表。"""
    try:
        if not isinstance(files, dict) or not {CONFIG_NAME, "server/" + EXE_NAME} <= files.keys():
            return False
        if _is_link(target):
            return False
        for name, expected in files.items():
            rel = PureWindowsPath(name)
            if rel.anchor or ".." in rel.parts or ":" in name:
                return False
            current = target
            for part in rel.parts:
                current = current / part
                if _is_link(current):
                    return False
            if not current.is_file():
                return False
            if (current == target / "server" / RAINBOW_REL and expected == RAINBOW_2111
                    and current.stat().st_size >= RAINBOW_MIN):
                continue
            if _sha256(current) != expected:
                return False
        return True
    except (OSError, ValueError):
        return False


def _installed_release(target, digest):
    if not digest or not target.is_dir() or _is_link(target):
        return False
    for path in (OFFICIAL_MANIFEST, target / RECEIPT):
        try:
            if _is_link(path):
                continue
            manifest = json.loads(path.read_bytes())
            if isinstance(manifest, dict) and manifest.get("digest") == digest:
                return _matches_files(target, manifest.get("files"))
        except (OSError, ValueError):
            continue
    return False


def _has_cn_database(server):
    return any(p.is_file() and p.stat().st_size for p in server.glob("prod*.db"))


def _already_installed(target, source, say, *, latest=False):
    missing = not _has_cn_database(target / "server")
    message = "已安装最新版本的官方 MZQ，无需重复安装。" if latest else "已安装相同版本的官方 MZQ，无需重复安装。"
    if missing:
        message = "已安装 MZQ，缺少国服数据库，请点击「下载 MZQ 数据库」。"
    say(message)
    return dict(target_dir=str(target), import_dir=_download_info()["import_dir"], ok=True,
                source=str(source), kind="official", missing_db=missing, message=message,
                reason="缺少国服数据库" if missing else "")


def _move_for_install(source, destination):
    for delay in (0, 0.25, 0.75, 1.5):
        if delay:
            time.sleep(delay)
        try:
            source.rename(destination)
            return
        except PermissionError as exc:
            if getattr(exc, "winerror", None) not in (5, 32, 33):
                raise
            last = exc
    raise PermissionError(f"Windows 拒绝移动 {source}（WinError {last.winerror}）。"
                          "请关闭其他龙娘 PCR、MZQ 和打开该目录的程序，检查目录写入权限后重试。") from last


def _activate(install, target):
    # Windows 不能直接用 rename 替换非空目录，两次改名间保留可回滚的旧目录。
    if not target.exists():
        install.rename(target)
        return ""
    if _is_link(target) or not target.is_dir():
        raise ValueError(f"安装目标应为普通目录：{target}")
    backup_dir = Path(mkdtemp(prefix=".mzq-backup-", dir=target.parent))
    backup = backup_dir / "previous"
    try:
        _move_for_install(target, backup)
    except PermissionError as exc:
        backup_dir.rmdir()
        raise PermissionError(f"{exc} 旧安装已保留。若仍失败，请点「打开目录」，完全退出龙娘 PCR 后，"
                              f"备份并手动删除旧的 MZQ 文件夹（{target}），再重新安装并下载数据库。") from exc
    except OSError:
        backup_dir.rmdir()
        raise
    try:
        _move_for_install(install, target)
    except BaseException:
        try:
            _move_for_install(backup, target)
        except OSError as exc:
            raise OSError(f"安装切换失败，旧资源保留在 {backup}：{exc}") from exc
        backup_dir.rmdir()
        raise
    try:
        shutil.rmtree(backup_dir)
    except OSError:
        return f"旧资源备份仍位于 {backup_dir}。"
    return ""


def _sources(source, import_dir):
    if source is not None:
        return [Path(source)]
    if not import_dir.is_dir():
        return []
    if (import_dir / CONFIG_NAME).is_file() or (import_dir / "server" / EXE_NAME).is_file():
        return [import_dir]
    return sorted((entry for entry in import_dir.iterdir()
                   if entry.is_dir() or entry.suffix.lower() == ".zip"),
                  key=lambda entry: (entry.name.casefold(), entry.name))


def import_local(source=None, target_dir=None, project_root=None, say=print, *, release_digest=None) -> dict:
    """离线安装完整资源或官方服务器文件，返回安装结果和数据库状态。"""
    info = _download_info(project_root)
    target = Path(target_dir if target_dir is not None else info["target_dir"])
    fields = {"target_dir": str(target), "import_dir": info["import_dir"]}
    try:
        candidates = _sources(source, Path(info["import_dir"]))
        if not candidates:
            return _failure(f"未在 {info['import_dir']} 找到 ZIP 或资源文件夹。", say, **fields)
        if os.path.lexists(target) and (_is_link(target) or not target.is_dir()):
            raise ValueError(f"安装目标应为普通目录：{target}")
        target = target.resolve()
        if target == target.parent:
            raise ValueError("安装目标不能是磁盘根目录")
        problems = []
        for candidate in candidates:
            resolved_source = candidate.resolve()
            if resolved_source.is_relative_to(target) or target.is_relative_to(resolved_source):
                problems.append(f"{candidate.name}：导入来源与安装目标不能重叠")
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with TemporaryDirectory(prefix=".mzq-stage-", dir=target.parent, ignore_cleanup_errors=True) as tmp:
                try:
                    install, kind, missing_db = _prepare(candidate, Path(tmp))
                except (OSError, ValueError, BadZipFile, RuntimeError) as exc:
                    problems.append(f"{candidate.name}：{exc}")
                    continue
                if kind == "official" and (target.is_dir() or release_digest):
                    files = _package_files(install)
                    if _matches_files(target, files):
                        return _already_installed(target, candidate, say)
                    if release_digest:
                        (install / RECEIPT).write_text(json.dumps({"digest": release_digest, "files": files}),
                                                       encoding="utf-8")
                backup_note = _activate(install, target)
            message = "MZQ 资源已导入。" if kind == "bundled" else "官方 MZQ 服务器已导入。"
            message += (DB_HINT if missing_db else "") + backup_note
            say(message)
            return dict(fields, ok=True, source=str(candidate), kind=kind, missing_db=missing_db,
                        message=message, reason="缺少 .db 数据库" if missing_db else "")
        return _failure("MZQ 导入失败：" + "；".join(problems), say, **fields)
    except (OSError, ValueError, RuntimeError) as exc:
        return _failure(f"MZQ 导入失败：{exc}", say, **fields)


def _download_file(response, stream, say):
    length = getattr(response, "headers", {}).get("Content-Length")
    total = int(length) if str(length).isdigit() else 0
    size = 0
    last = time.monotonic()
    while chunk := response.read(256 * 1024):
        stream.write(chunk)
        size += len(chunk)
        now = time.monotonic()
        if now - last >= 3:
            percent = f"（{size / total:.0%}）" if total else ""
            say(f"已下载 {size / 1048576:.1f} MB{percent}")
            last = now
    if total and size != total:
        raise OSError(f"下载不完整，收到 {size} 字节，应为 {total} 字节")


def download_official(target_dir=None, say=print, *, opener=None, api_url=API_URL) -> dict:
    """下载最新正式 Release 的 win-x64.zip，再走本地安装流程。"""
    info = _download_info()
    target = Path(target_dir if target_dir is not None else info["target_dir"])
    open_url = opener if opener is not None else urlopen
    headers = {"User-Agent": "longniang-pcr-mzq-manager", "Accept": "application/vnd.github+json"}
    try:
        with open_url(Request(api_url, headers=headers), timeout=15) as response:
            release = json.load(response)
        assets = release.get("assets") if isinstance(release, dict) else None
        asset = next((item for item in assets or [] if isinstance(item, dict)
                      and str(item.get("name", "")).lower().endswith("win-x64.zip")
                      and item.get("browser_download_url")), None)
        if asset is None:
            raise ValueError("最新正式版缺少 win-x64.zip 发布资产")
        url = asset["browser_download_url"]
        if not isinstance(url, str) or not url.startswith("https://"):
            raise ValueError("发布资产缺少有效的 HTTPS 下载地址")
        digest = asset.get("digest")
        if not isinstance(digest, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
            digest = None
        say("正在检查官方 MZQ 版本和本地文件…")
        if _installed_release(target, digest):
            return _already_installed(target, url, say, latest=True)
        say(f"正在下载 {asset['name']} …")
        with TemporaryDirectory(prefix="mzq-download-") as tmp:
            archive = Path(tmp) / "win-x64.zip"
            request = Request(url, headers={"User-Agent": headers["User-Agent"]})
            with open_url(request, timeout=60) as response, archive.open("wb") as stream:
                _download_file(response, stream, say)
            if digest and "sha256:" + _sha256(archive) != digest:
                raise ValueError("下载包校验失败，已保留原安装")
            result = import_local(archive, target_dir=target, say=say, release_digest=digest)
        # 临时压缩包在返回前已清除，保留可追溯的发布资产地址。
        return dict(result, source=url)
    except (OSError, HTTPException, ValueError, TypeError) as exc:
        return _failure(f"官方 MZQ 下载失败：{exc}。{IMPORT_HINT}", say, target_dir=str(target),
                        import_dir=info["import_dir"], releases_url=info["releases_url"], hint=IMPORT_HINT)


def _database_server(target_dir, project_root):
    if target_dir is None:
        root = Path(project_root) if project_root is not None else None
        config, bundled, _ = mzq_service.discover_config(root)
        if not config.is_file():
            return None
    else:
        target = Path(target_dir).resolve()
        config = target / CONFIG_NAME
        if not config.is_file():
            if (target / EXE_NAME).is_file():
                parent_config = target.parent / CONFIG_NAME
                if target.name == "server" and parent_config.is_file():
                    config = parent_config
                else:
                    return target
            else:
                return target / "server"
        bundled = True
    cfg = json.loads(config.read_bytes())
    if not isinstance(cfg, dict):
        raise ValueError(f"MZQ 配置应为 JSON 对象：{config}")
    relative = cfg.get("server_dir", ".")
    if bundled and relative not in (".", "server"):
        raise ValueError(f"MZQ 配置的 server_dir 应为 . 或 server：{config}")
    server = (config.parent / relative).resolve()
    if (server / EXE_NAME).is_file() and ("files" in cfg or not (bundled or cfg.get("official") is True)):
        raise ValueError("此配置使用私测或本机 MZQ，请指定官方 MZQ 安装目录")
    return server


def _stop_database_server(process):
    if process.poll() is not None:
        return
    try:
        process.terminate()
        process.wait(timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        if process.poll() is None:
            process.kill()
        process.wait(timeout=5)


def _log_tail(log):
    try:
        with log.open("rb") as reader:
            offset = max(0, log.stat().st_size - 65536)
            reader.seek(offset)
            data = reader.read(65536)
            if offset and b"\n" in data:
                data = data.split(b"\n", 1)[1]
    except OSError:
        return []
    # Windows 官方程序重定向输出时也可能使用简体中文代码页。
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        text = data.decode("gb18030", errors="replace")
    return [s.strip() for s in text.splitlines()
            if s.strip() and not s.lstrip().startswith("at ")]


def _download_error(log):
    lines = _log_tail(log)
    # 获取版本失败后，官方程序还会把错误文本当作数字解析，掩盖原始连接错误。
    if any("System.FormatException" in s for s in lines):
        cause = next((s for s in reversed(lines) if "Win32Exception" in s or "HttpRequestException" in s), None)
        if cause:
            return "MZQ 联网请求失败：" + cause[:400]
    errors = [s for s in lines if "optionalschema=true" not in s.lower() and re.search(
        r"exception|error|fail|denied|timed? out|refused|http\s+[45]\d\d|失败|错误|异常|超时|拒绝", s, re.I)]
    if errors:
        return "MZQ 错误记录：" + " / ".join(s[:400] for s in errors[-3:])
    if lines:
        return "MZQ 未报告具体错误，最后输出：" + lines[-1][:400]
    return "MZQ 未输出诊断信息，无法确定具体原因"


def _wait_for_database(process, address, server, log, timeout, say):
    start = time.monotonic()
    deadline = start + timeout
    report = start + 5
    ready = False
    size = _database_size(server)
    percent = 0
    retry = ""
    resource = ""
    while (now := time.monotonic()) < deadline:
        if (code := process.poll()) is not None:
            raise RuntimeError(f"MZQ 提前退出，代码 {code}")
        try:
            with socket.create_connection(address, timeout=min(deadline - now, 0.5)):
                ready = True
        except OSError:
            ready = False
        if ready and any(p.is_file() for p in server.glob("prod*.db")):
            return
        if now >= report:
            report = now + 5
            current = _database_size(server)
            lines = _log_tail(log)
            latest = next((s for s in reversed(lines) if re.search(
                r"下载|download|重试|retry|Start Unhashing", s, re.I)), "")
            step = re.search(r"(?:downloading from|downloaded from|Start Unhashing) (\S+)", latest, re.I)
            match = re.search(r"\b(\d{1,3})(?:\.\d+)?\s*%", latest)
            progress = int(match[1]) if match else 0
            attempt = re.search(r"attempt (\d+/\d+).*retrying", latest, re.I)
            if (current > size or progress > percent or (attempt and attempt[1] != retry)
                    or (step and step[0] != resource)):
                deadline = min(start + timeout * 3, now + timeout)
                if attempt:
                    retry = attempt[1]
                if step:
                    resource = step[0]
            size, percent = current, max(progress, percent)
            stage = "等待生成数据库" if ready else "等待本地服务启动"
            if step and "manifest/" in step[1]:
                latest = "下载资源清单 " + step[1].split("/")[-1]
            elif step and "unhashing" in step[0].lower():
                latest = "正在转换数据库 " + step[1]
            elif step and ".cdb" in latest:
                latest = "数据库下载完成，等待初始化" if "downloaded from" in latest else "正在下载数据库"
            detail = f"；{latest[:240]}" if latest else ""
            say(f"{stage}，已等 {now-start:.0f} 秒，数据库文件共 {size / 1048576:.1f} MB{detail}")
        time.sleep(min(deadline - now, 0.15))
    detail = "未生成 .db 国服数据库（prod*.db）" if ready else "回环端口未就绪"
    raise TimeoutError(f"等待 MZQ 超时（{now-start:.0f} 秒），{detail}")


def _database_size(server):
    size = 0
    for path in server.glob("*.db"):
        try:
            size += path.stat().st_size
        except FileNotFoundError:
            pass  # MZQ may replace an old file during download.
    return size


def _needs_rainbow(path):
    if not path.is_file() or path.stat().st_size < RAINBOW_MIN:
        return True
    # Only replace the known pre-12.6.1 release, never a newer or custom map.
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == RAINBOW_2111


def download_database(target_dir=None, project_root=None, say=print, *, timeout=180.0,
                      opener=None, popen=None) -> dict:
    """临时启动官方 MZQ，由服务器下载或更新国服数据库。"""
    try:
        server = _database_server(target_dir, project_root)
    except (OSError, ValueError, TypeError) as exc:
        return _failure(f"无法定位官方 MZQ：{exc}", say)
    if server is None or not (exe := server / EXE_NAME).is_file():
        return _failure("未找到 PCRCalculatorServer.exe，请先下载或导入官方 MZQ", say)
    fields = {"dir": str(server)}
    rainbow = server / RAINBOW_REL
    try:
        refresh = _needs_rainbow(rainbow)
    except OSError as exc:
        return _failure(f"读取 rainbow.json 失败：{exc}", say, **fields)
    if refresh:
        open_url = opener if opener is not None else urlopen
        say("正在下载 MZQ 国服 12.6.1 适配的 rainbow.json …")
        try:
            rainbow.parent.mkdir(parents=True, exist_ok=True)
            with TemporaryDirectory(prefix=".rainbow-", dir=rainbow.parent) as tmp:
                downloaded = Path(tmp) / rainbow.name
                request = Request(DOWNLOAD_INFO["rainbow_url"], headers={"User-Agent": "longniang-pcr-mzq-manager"})
                with open_url(request, timeout=60) as response, downloaded.open("wb") as stream:
                    _download_file(response, stream, say)
                if _needs_rainbow(downloaded) or not isinstance(json.loads(downloaded.read_bytes()), dict):
                    raise ValueError("彩虹表不完整或版本过旧")
                downloaded.replace(rainbow)
        except (OSError, HTTPException, ValueError) as exc:
            return _failure(f"下载 rainbow.json 失败，请检查 GitHub 网络连接或文件权限：{exc}", say, **fields)

    start = popen if popen is not None else subprocess.Popen
    env = os.environ.copy()
    env.pop("DOTNET_STARTUP_HOOKS", None)
    env.update(PCRCALC_PERSISTENT_DATA_PATH=str(server),
               PCRCALC_VERSION_DATA=json.dumps(VERSION_DATA, separators=(",", ":")),
               DOTNET_BUNDLE_EXTRACT_BASE_DIR=str(server / "bundle-extract"))
    say("正在启动官方 MZQ，等待国服数据库 …")
    log = server / "mzq-download.log"
    launched = False
    try:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            address = sock.getsockname()
        with log.open("wb", buffering=0) as output:
            process = start([str(exe), "--server", "--host", address[0], "--port", str(address[1])],
                            cwd=server, env=env, stdin=subprocess.DEVNULL, stdout=output,
                            stderr=subprocess.STDOUT, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            launched = True
            try:
                _wait_for_database(process, address, server, log, timeout, say)
            finally:
                _stop_database_server(process)
        dbs = sorted(str(db) for db in server.glob("*.db") if db.is_file())
        if not dbs:
            raise RuntimeError("未找到已下载的 .db 数据库")
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        detail = f"。{_download_error(log)}。日志：{log}" if launched else ""
        return _failure(f"MZQ 数据库下载失败：{exc}{detail}。可重新点击「下载 MZQ 数据库」重试。", say, **fields)
    message = f"MZQ 数据库已就绪（{len(dbs)} 个 .db 文件）。"
    say(message)
    return dict(fields, ok=True, dbs=dbs, message=message, reason="")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--check", action="store_true", help="以 JSON 输出资源状态和下载信息")
    action.add_argument("--import", dest="import_source", nargs="?", const="", metavar="路径",
                        help="导入 ZIP 或已解压的文件夹，省略路径时扫描「导入」")
    action.add_argument("--download", action="store_true", help="下载并安装官方 Windows Release")
    action.add_argument("--download-db", action="store_true", help="下载或更新已安装官方 MZQ 的国服数据库")
    parser.add_argument("--yes", action="store_true", help="跳过官方下载的交互确认")
    args = parser.parse_args(argv)
    if args.check:
        print(json.dumps(check_status(), ensure_ascii=False, indent=2))
        return 0
    if args.import_source is not None:
        return 0 if import_local(args.import_source or None)["ok"] else 1
    if args.download_db:
        return 0 if download_database()["ok"] else 1
    if not args.yes:
        info = _download_info()
        print(f"源码 {info['source_url']}\n发布页 {info['releases_url']}\n许可证 {info['license_name']}\n"
              f"下载大小 {info['approx_size']}\n安装目录 {info['target_dir']}")
        try:
            answer = input("确认下载并安装 MZQ？[y/N] ")
        except (EOFError, KeyboardInterrupt):
            answer = ""
        if answer.strip().lower() not in ("y", "yes"):
            print("已取消下载。")
            return 1
    return 0 if download_official()["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
