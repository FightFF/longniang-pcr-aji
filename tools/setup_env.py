"""装依赖。只用标准库，所以在依赖还没装的时候也能跑。

必装：numpy、opencv-python、psutil、pillow、onnxruntime、rapidocr
都装进 %LOCALAPPDATA%\\longniang-pcr\\venv，不动电脑上别的 Python。
"""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

CORE = [
    ("numpy", "numpy"), ("cv2", "opencv-python"), ("psutil", "psutil"),
    ("PIL", "pillow"), ("onnxruntime", "onnxruntime"), ("rapidocr", "rapidocr"),
]
OPTIONAL = []
PIP_INDEX_URLS = [
    "https://pypi.tuna.tsinghua.edu.cn/simple",
    "https://mirrors.aliyun.com/pypi/simple/",
    "https://pypi.org/simple",
]


def runtime_dir() -> Path:
    base = os.environ.get("LNPCR_RUNTIME") or os.path.join(os.environ.get("LOCALAPPDATA", str(Path.home() / ".cache")), "longniang-pcr")
    p = Path(base)
    p.mkdir(parents=True, exist_ok=True)
    return p


def has(mod: str) -> bool:
    try:
        return importlib.util.find_spec(mod) is not None
    except Exception:
        return False


def ready() -> bool:
    """必装的依赖是不是都在（很快，不联网）。不在的话要走 ensure() 去装——那个要显示进度，得有窗口。"""
    return all(has(mod) for mod, _pkg in CORE)


def pip_install(pkgs: list[str], index_urls: Sequence[str] | None = None) -> bool:
    override = os.environ.get("LNPCR_PIP_INDEX", "").strip()
    if index_urls is None:
        index_urls = [override, *PIP_INDEX_URLS] if override else PIP_INDEX_URLS
    uv = os.environ.get("LNPCR_UV") or str(runtime_dir() / "bin" / "uv.exe")
    if os.path.exists(uv):
        cmd = [uv, "pip", "install", "--python", sys.executable]
    else:
        cmd = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check"]
    for url in index_urls:
        source = "LNPCR_PIP_INDEX 指定的源" if url == override else (
            url if url in PIP_INDEX_URLS else "自定义 PyPI 源"
        )
        print(f"  正在尝试依赖源：{source}", flush=True)
        try:
            if subprocess.call([*cmd, "-i", url, *pkgs]) == 0:
                return True
        except OSError as e:
            print(f"  安装命令没能运行：{e}")
    print("  依赖安装失败。请检查网络，或设置 LNPCR_PIP_INDEX 指定可用的 PyPI 源后重试。")
    return False


def ensure(retry_optional: bool = False) -> bool:
    """确保依赖齐全。返回 False 表示必装的没装上。retry_optional 为兼容旧调用保留。"""
    need = [pkg for mod, pkg in CORE if not has(mod)]
    if need:
        print(f"  [3/3] 安装依赖：{'、'.join(need)}（需要联网，一两分钟）")
        pip_install(need)
        importlib.invalidate_caches()
        still = [pkg for mod, pkg in CORE if not has(mod)]
        if still:
            print("")
            print(f"  这些依赖没装上：{'、'.join(still)}")
            print("  多半是网络问题。检查网络后再双击一次“龙娘pcr.exe”就会接着装。")
            return False
    return True


if __name__ == "__main__":
    sys.exit(0 if ensure("--retry" in sys.argv) else 1)
