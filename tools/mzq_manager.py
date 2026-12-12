"""独立 MZQ 资源的检查、导入、官方下载和数据库更新。"""
from __future__ import annotations

import argparse
from http.client import HTTPException
import json
import os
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
    "rainbow_url": "https://raw.githubusercontent.com/cc004/PCRCalculator/main/Assets/StreamingAssets/Datas/rainbow.json",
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
VERSION_DATA = {"useJP": False}
IMPORT_HINT = "可用浏览器从官方发布页下载 Windows 包，放进「导入」文件夹后运行 --import。"
DB_HINT = "缺少 .db 数据库。请运行 --download-db 联网下载，也可导入含国服 .db 的完整独立包。"


def _download_info(project_root=None):
    return dict(DOWNLOAD_INFO, target_dir=str(paths.mzq_dir()),
                import_dir=str(Path(project_root or paths.PROJECT_ROOT) / "导入"))


def check_status(project_root=None) -> dict:
    """查询配置和资源文件，供 CLI 和 GUI 使用。"""
    status = mzq_service.mzq_status(Path(project_root) if project_root is not None else None)
    info = _download_info(project_root)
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
        target.rename(backup)
    except OSError:
        backup_dir.rmdir()
        raise
    try:
        install.rename(target)
    except BaseException:
        try:
            backup.rename(target)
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


def import_local(source=None, target_dir=None, project_root=None, say=print) -> dict:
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
                backup_note = _activate(install, target)
            message = "MZQ 资源已导入。" if kind == "bundled" else "官方 MZQ 服务器已导入。"
            message += (DB_HINT if missing_db else "") + backup_note
            say(message)
            return dict(fields, ok=True, source=str(candidate), kind=kind, missing_db=missing_db,
                        message=message, reason="缺少 .db 数据库" if missing_db else "")
        return _failure("MZQ 导入失败：" + "；".join(problems), say, **fields)
    except (OSError, ValueError, RuntimeError) as exc:
        return _failure(f"MZQ 导入失败：{exc}", say, **fields)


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
        say(f"正在下载 {asset['name']} …")
        with TemporaryDirectory(prefix="mzq-download-") as tmp:
            archive = Path(tmp) / "win-x64.zip"
            request = Request(url, headers={"User-Agent": headers["User-Agent"]})
            with open_url(request, timeout=60) as response, archive.open("wb") as stream:
                shutil.copyfileobj(response, stream)
            result = import_local(archive, target_dir=target, say=say)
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
    if not rainbow.is_file():
        open_url = opener if opener is not None else urlopen
        say("正在下载 MZQ 的 rainbow.json …")
        try:
            rainbow.parent.mkdir(parents=True, exist_ok=True)
            with TemporaryDirectory(prefix=".rainbow-", dir=rainbow.parent) as tmp:
                downloaded = Path(tmp) / rainbow.name
                request = Request(DOWNLOAD_INFO["rainbow_url"], headers={"User-Agent": "longniang-pcr-mzq-manager"})
                with open_url(request, timeout=60) as response, downloaded.open("wb") as stream:
                    shutil.copyfileobj(response, stream)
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
    try:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            address = sock.getsockname()
        process = start([str(exe), "--server", "--host", address[0], "--port", str(address[1])],
                        cwd=server, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            ready = False
            deadline = time.monotonic() + timeout
            while (remaining := deadline - time.monotonic()) > 0:
                if (code := process.poll()) is not None:
                    raise RuntimeError(f"MZQ 提前退出，代码 {code}")
                try:
                    with socket.create_connection(address, timeout=min(remaining, 0.5)):
                        ready = True
                except OSError:
                    ready = False
                if ready and _has_db(server):
                    break
                time.sleep(min(remaining, 0.15))
            else:
                detail = "未生成 .db 数据库" if ready else "回环端口未就绪"
                raise TimeoutError(f"等待 MZQ 超时（{timeout:g} 秒），{detail}")
        finally:
            _stop_database_server(process)
        dbs = sorted(str(db) for db in server.glob("*.db") if db.is_file())
        if not dbs:
            raise RuntimeError("未找到已下载的 .db 数据库")
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        return _failure(f"MZQ 数据库下载失败：{exc}", say, **fields)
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
