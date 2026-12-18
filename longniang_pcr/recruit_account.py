"""Read published loan scores and calculate labels from the scanned account panels."""
from functools import lru_cache
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from .paths import PROJECT_ROOT


@lru_cache(maxsize=1)
def loan_scores():
    return json.loads((PROJECT_ROOT / "data/ability_loan_scores.json").read_text(encoding="utf8"))


def load_profiles(book):
    paths = [getattr(book, key, None) for key in ("seed_path", "path")]
    source = next((Path(p) for p in paths if p and Path(p).is_file()), None)
    if source is None or not book.roster:
        return {}
    with tempfile.TemporaryDirectory() as tmp:
        args = [sys.executable, "-B", "-X", "utf8", str(PROJECT_ROOT / "tools/ability_lab/run.py"),
                "--scan", str(source), "--output", tmp, "--live-settings"]
        growth = source.with_name("account_growth.json")
        if growth.is_file():
            args.extend(["--account", str(growth)])
        result = subprocess.run(args, capture_output=True, timeout=90,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if result.returncode:
            reason = result.stderr.decode("utf8", errors="replace").strip().splitlines()
            detail = reason[-1][-500:] if reason else "无错误详情"
            raise subprocess.SubprocessError(f"练度计算退出码 {result.returncode}，{detail}")
        return json.loads((Path(tmp) / "ability-preview-profiles.json").read_text(encoding="utf8"))
