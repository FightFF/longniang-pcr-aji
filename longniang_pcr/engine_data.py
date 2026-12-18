"""Battle inputs shared by the live runner and the isolated profile process."""
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import warnings

ENGINE_DATA = Path(__file__).resolve().parents[1] / "data"


def rotation_inputs(root):
    inputs = {"model": "cn-gold5-neutral-mastery-action-timing-ub-log-alpha-hit-crit-status"}
    for name in ("battle.json", "ability_tags.json", "battle_timing.json", "battle_summons.json"):
        path = root / name
        if name in ("battle_timing.json", "battle_summons.json") and not path.is_file():
            continue
        if name == "battle_summons.json":
            # Git checks this text file out with platform-dependent newlines.
            inputs[name] = hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
            continue
        with path.open("rb") as stream:
            inputs[name] = hashlib.file_digest(stream, "sha256").hexdigest()
    return inputs


@lru_cache(maxsize=1)
def rotations():
    root = ENGINE_DATA
    path = root / "rotation_scores.json"
    if not path.exists():
        return {}
    document = json.loads(path.read_text(encoding="utf8"))
    expected = rotation_inputs(root)
    stored = document.get("inputs") or {}
    if stored != expected:
        changed = sorted(k for k in expected.keys() | stored.keys() if expected.get(k) != stored.get(k))
        warnings.warn(f"模拟输出分与当前角色资料版本不符，本次使用静态标签。差异项：{'、'.join(changed)}")
        return {}
    return document["scores"]


@lru_cache(maxsize=1)
def ability_dataset() -> dict:
    path = ENGINE_DATA / "ability_tags.json"
    try:
        with path.open(encoding="utf-8") as file:
            data = json.load(file)
        for name, modes in rotations().items():
            for mode, scores in modes.items():
                panel = data["profiles"].get(name, {}).get(mode)
                if panel and not panel.get("opening_environment"):
                    panel["scores"].update(scores)
        return data
    except FileNotFoundError:
        return {}
