"""Per-guild opening choices. Observed game pools supersede the catalog."""
import json
import os
from subprocess import SubprocessError
from pathlib import Path
from tempfile import NamedTemporaryFile

from . import paths


def read(path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}


def observed_path(root, guild):
    from .guilds import NAMES
    return paths.tag_scoring_data_dir(root) / "opening_pools" / f"{NAMES.index(guild)}.json"


def mode(settings):
    saved = settings.get("opening_mode")
    if saved in ("auto", "select"):
        return saved
    picks = settings.get("guild_picks", {}).values()
    if any(isinstance(p, list) for p in picks):
        return "select"
    legacy_pick = settings.get("walk", {}).get("pick")
    return "auto" if "auto" in picks or legacy_pick == "auto" else "select"


def observe(root, guild, names):
    from .guilds import NAMES
    if guild not in NAMES or len(names) < 3 or not all(names) or len(set(names)) != len(names):
        return
    path = observed_path(root, guild)
    previous = read(path)
    if previous and set(previous) == set(names):
        return
    write(path, list(names))


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf8", dir=path.parent, delete=False) as f:
        json.dump(value, f, ensure_ascii=False)
    try:
        os.replace(f.name, path)
    finally:
        Path(f.name).unlink(missing_ok=True)


def recommend(book, names, account_profiles=None):
    from . import abilities, recruit_account, strategy
    roles = [abilities.official_role(n) for n in names]
    unlisted = [book.owns(name) is False for name in names]
    profiles = []
    for name, outside in zip(names, unlisted):
        if outside:
            scores = recruit_account.loan_scores().get(name)
        else:
            panel = (account_profiles or {}).get(name)
            scores = panel["scores"] if panel and not panel["borrowed"] else None
        profiles.append(abilities.AccountRewardProfile(
            abilities.profile(name, outside) if scores is None else scores))
    return [names[i] for i in strategy.choose_start(
        list(zip(roles, (book.attrs.get(n) for n in names))), names=names,
        tags=[book.tags(n) for n in names], atks=[book.atk(n) for n in names],
        funcs=[book.role_as(n) for n in names], aids=[book.aid(n) for n in names],
        unlisted=unlisted, positions=[book.pos(n) for n in names], abilities=profiles)]


def pools(root):
    base = read(root / "data/guild_openings.json")
    return {g: read(observed_path(root, g)) or names for g, names in base.items()}


def defaults(root, options, mastery, *, cached_only=False):
    shared = root / "data/learned/portraits.json"
    source = shared if shared.is_file() else paths.tag_scoring_data_dir(root) / "portraits.json"
    if not source.is_file():
        return {}
    stamp = source.stat().st_mtime_ns
    revisions = []
    data = paths.PROJECT_ROOT / "data"
    inputs = [data / name for name in ("battle.json", "battle_timing.json", "battle_training.json",
                                       "ex_test_passives.json", "ability_tags.json", "rotation_scores.json",
                                       "ability_mastery.json", "ability_loan_scores.json", "knight_growth.json")]
    inputs.extend((source.with_name("account_growth.json"), root / "config/settings.json",
                   data / "battle_summons.json", paths.PROJECT_ROOT / "docs/alpha-cn-v1.json"))
    for path in inputs:
        try:
            info = path.stat()
            revisions.append([info.st_mtime_ns, info.st_size])
        except FileNotFoundError:
            revisions.append([0, 0])
    mastery_key = json.dumps(mastery, sort_keys=True)
    results, pending = {}, {}
    for guild, names in options.items():
        pool = observed_path(root, guild)
        cache = pool.parent.parent / "opening_defaults" / pool.name
        revision = ["account-panel-v3", revisions, stamp, sorted(names), mastery_key]
        previous = read(cache)
        if (isinstance(previous, dict) and previous.get("revision") == revision
                and isinstance(previous.get("names"), list)):
            results[guild] = previous["names"]
        else:
            pending[guild] = names, cache, revision
    if cached_only or not pending:
        return results

    from . import abilities, chars, mastery, recruit_account
    book = chars.CharBook(source, chars.load_table(root / "data"))
    if not book.owned():
        return results
    mastery.reload_settings()
    abilities._rotations.cache_clear()
    abilities._dataset.cache_clear()
    try:
        account_profiles = recruit_account.load_profiles(book)
    except (OSError, ValueError, SubprocessError):
        account_profiles = {}
    for guild, (names, cache, revision) in pending.items():
        results[guild] = recommend(book, names, account_profiles)
        if account_profiles:
            write(cache, {"revision": revision, "names": results[guild]})
    return results
