"""Convert verified CN labyrinth context into a single MZQ request."""
from __future__ import annotations

import gzip
import hashlib
import json
import re
import sqlite3
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Mapping
from contextlib import closing
from copy import deepcopy
from pathlib import Path

from .paths import PROJECT_ROOT
from .unique_equipment import SLOTS as UNIQUE_SLOTS, observed_level


ELEMENTS = ("fire", "water", "wind", "light", "dark")
ROLES = ("attack", "break", "buff", "debuff", "support", "heal", "tank", "jam")
EX_STATUS = {
    "生命值": 1, "HP": 1, "物理攻击力": 2, "物理防御力": 3, "魔法攻击力": 4,
    "魔法防御力": 5, "物理暴击": 6, "魔法暴击": 7, "物理防御贯穿": 12, "魔法防御贯穿": 13,
}
# The local service must observe action 100621101 during startup. Additional
# replacements can also be admitted by a paired action probe on that process.
STARTUP_PROBED_CN_RF = frozenset({(100601, 1006011, 1006211)})
RF_SKILL_SLOTS = (
    ("union_burst", "union_burst_evolution", 0),
    ("sp_union_burst", None, 0),
    *((f"main_skill_{index}", f"main_skill_evolution_{index}" if index <= 2 else None,
       index if index <= 2 else None) for index in range(1, 11)),
    *((f"sp_skill_{index}", f"sp_skill_evolution_{index}" if index <= 2 else None,
       index if index <= 2 else None) for index in range(1, 6)),
    *((f"ex_skill_{index}", f"ex_skill_evolution_{index}", 3) for index in range(1, 6)),
)


class MZQInputError(ValueError):
    """A missing, ambiguous or unsupported input makes a candidate group incomparable."""

    def __init__(self, field, message):
        self.field = field
        self.diagnostics = {"field": field, "message": message}
        super().__init__(f"{field}: {message}")


def player_observations_missing(player, source):
    """Fields that came from a reference or are unreadable in an owned build."""
    if source.get("ownership") == "npc":
        return ()
    missing = list(source["reference_fields"])
    missing.extend(f"专武{slot}" for slot, field in (("1", "uniqueEqLv"), ("2", "uniqueEq2Lv"))
                   if player[field] >= 0 and slot in source.get("reference_unique_slots", ()))
    if (not source["ex"].startswith("scan") or source.get("uncertain_ex_slots")
            or source.get("unmapped_ex_affixes")):
        missing.append("EX")
    return tuple(missing)


def _read(value, field):
    if isinstance(value, Mapping):
        return value
    try:
        value = json.loads(Path(value).read_bytes())
    except (OSError, TypeError, ValueError) as exc:
        raise MZQInputError(field, f"无法读取 JSON：{exc}") from exc
    if not isinstance(value, dict):
        raise MZQInputError(field, "需要 JSON 对象")
    return value


def _key(name):
    return "".join(unicodedata.normalize("NFKC", name).split())


def _base(name):
    return re.sub(r"\([^()]*\)$", "", _key(name))


def _integer(value, field, minimum=0, maximum=None):
    if type(value) is not int or value < minimum or (maximum is not None and value > maximum):
        raise MZQInputError(field, f"无效或缺失的数值：{value!r}")
    return value


def _db_indexes(db):
    waves = {
        wave: [enemy for enemy in enemies if enemy]
        for wave, *enemies in db.execute(
            "select wave_group_id,enemy_id_1,enemy_id_2,enemy_id_3,enemy_id_4,enemy_id_5 "
            "from labyrinth_wave_group_data")
    }
    quests = defaultdict(list)
    for quest, wave, seconds in db.execute(
        "select quest_id,wave_group_id,limit_time from labyrinth_quest_data"
    ):
        quests[wave].append((quest, seconds))
    gear = {
        (unit, rank): slots for unit, rank, *slots in db.execute(
            "select unit_id,promotion_level,equip_slot_1,equip_slot_2,equip_slot_3,"
            "equip_slot_4,equip_slot_5,equip_slot_6 from unit_promotion")
    }
    gold = {}
    for category, item in db.execute(
        "select category,ex_equipment_id from ex_equipment_data "
        "where rarity=3 and restriction_id=0 and clan_battle_equip_flag=0 "
        "order by (ex_equipment_id=4202303) desc,ex_equipment_id"
    ):
        gold.setdefault(category, item)
    subs = defaultdict(list)
    for item, status in db.execute(
        "select g.ex_equipment_id,s.status from ex_equipment_sub_status s "
        "join ex_equipment_sub_status_group g using(group_id) order by s.status"
    ):
        subs[item].append(status)
    rf = defaultdict(list)
    # As in the CN skill exporter: the highest applicable minimum level wins;
    # the table's id gives the stable order when minima match.
    for skill, replacement, low, high in db.execute(
        "select skill_id,rf_skill_id,min_lv,max_lv from unit_skill_data_rf "
        "order by skill_id,min_lv desc,id"
    ):
        rf[skill].append((replacement, low, high))
    rf_skills = rf.keys() | {replacement for rules in rf.values() for replacement, _, _ in rules}
    rf_actions = {skill: action for skill, action in db.execute("select skill_id,action_1 from skill_data")
                  if skill in rf_skills and action > 0}
    variants = db.execute("select * from unit_skill_data")
    columns = [column[0] for column in variants.description]
    skills = {}
    for row in variants:
        values = dict(zip(columns, row))
        skills[values.pop("unit_id")] = {key: value for key, value in values.items() if value}
    return {
        "waves": waves, "quests": dict(quests), "gear": gear, "gold": gold, "subs": dict(subs),
        "enemy_hp": dict(db.execute("select enemy_id,hp from labyrinth_enemy_parameter")),
        "npc": {unit for unit, in db.execute("select unit_id from labyrinth_npc_unit_data")},
        "ex_items": {item: category for item, category in db.execute(
            "select ex_equipment_id,category from ex_equipment_data")},
        "ex_slots": {unit: slots for unit, *slots in db.execute(
            "select unit_id,slot_category_1,slot_category_2,slot_category_3 from unit_ex_equipment_slot")},
        "talent_nodes": {node: sum(bool(level) for level in levels)
                         for node, *levels in db.execute(
            "select node_id,enhance_level_id_1,enhance_level_id_2,enhance_level_id_3,"
            "enhance_level_id_4,enhance_level_id_5 from talent_skill_node")},
        "master_nodes": {node for node, in db.execute("select node_id from team_skill_node")},
        "alpha_nodes": {node for node, in db.execute("select node_id from labyrinth_enhance_node")},
        "mastery": {(ROLES[role - 1], slot): key for key, role, slot in db.execute(
            "select mastery_id,unit_role_id,slot_id from unit_role_mastery_id where unit_role_id between 1 and 8")},
        "relics": {item: (series, points) for item, series, points in db.execute(
            "select r.relic_id,s.relic_mark_title,r.relic_mark_count from labyrinth_relic r "
            "left join labyrinth_relic_mark_series s using(relic_mark_id)")},
        "roster_relics": {item for item, in db.execute(
            "select distinct r.relic_id from labyrinth_relic r "
            "join labyrinth_relic_effect_group g on g.effect_group_id=r.effect_group_id "
            "join labyrinth_relic_effect e on e.effect_id in "
            "(g.effect_id_1,g.effect_id_2,g.effect_id_3,g.effect_id_4,g.effect_id_5) "
            "where e.effect_type=14 and (e.effect_value_3=1 or e.effect_value_3 between 10 and 29)")},
        "skills": skills, "rf": dict(rf), "rf_actions": rf_actions,
    }


def _load_cn(path, sha256):
    if path == PROJECT_ROOT/"reference-data"/"lab-mark-cn.db.gz" and sha256 == "0fad121b036faad1b4bc54e04c6d18f39fd5822ea3b34e9ee6b7ce9fcd4ecf95":
        import marshal
        data = (path.parent/"cn-opening-index.dat").read_bytes()
        if hashlib.sha256(data).hexdigest() != "72a523996562531d6b93184f1256295874c7f6b304013e9439b6579b0ac160b1":
            raise MZQInputError("cn_db","CN reference index mismatch")
        return marshal.loads(data)
    try:
        if path.suffix == ".gz":
            with gzip.open(path, "rb") as stream:
                raw = stream.read()
            if hashlib.sha256(raw).hexdigest() != sha256:
                raise MZQInputError("cn_db", "国服母库与角色索引指纹不一致")
            with closing(sqlite3.connect(":memory:")) as db:
                db.deserialize(raw)
                del raw
                return _db_indexes(db)
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != sha256:
                raise MZQInputError("cn_db", "国服母库与角色索引指纹不一致")
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            return _db_indexes(db)
    except (OSError, sqlite3.Error) as exc:
        raise MZQInputError("cn_db", str(exc)) from exc


class MZQInputs:
    """Read-only reference indexes shared by all candidates in an advisor run."""

    def __init__(self, profiles, stages, cn):
        self.profiles = {int(uid): profile for uid, profile in profiles.items()}
        self.stages = stages
        self.cn = cn
        self.names = defaultdict(list)
        for uid, profile in self.profiles.items():
            self.names[_key(profile["name"])].append(uid)
        self.bases = {_base(name) for name in self.names}
        self.enemy_stages = defaultdict(list)
        for key in stages:
            self.enemy_stages[key.rpartition("|")[0]].append(key)

    @classmethod
    def load(cls, data_dir, *, db_path=None):
        data_dir = Path(data_dir)
        # A learned/tag-scoring directory can be passed by the production advisor.
        battle_path = data_dir / "battle.json"
        if not battle_path.is_file() and (PROJECT_ROOT / "data") in data_dir.resolve().parents:
            battle_path = PROJECT_ROOT / "data" / "battle.json"
        reference_dir = battle_path.resolve().parent.parent / "reference-data"
        reference = _read(reference_dir / "mzq-profiles.json", "cn_profiles")
        path = Path(db_path).resolve() if db_path is not None else reference_dir / "lab-mark-cn.db.gz"
        return cls(reference["units"], _read(battle_path, "battle")["stages"],
                   _load_cn(path, reference["cn_master_sha256"]))

    def _uid(self, name):
        value = str(name)
        if value.isascii() and value.isdecimal():
            return int(value) if int(value) in self.profiles else None
        matches = self.names.get(_key(value), ())
        return matches[0] if len(matches) == 1 else None

    def knows(self, name):
        return self._uid(name) is not None

    def unit_id(self, name):
        """Map a specific character version to a CN unit ID."""
        uid = self._uid(name)
        if uid is None:
            raise MZQInputError("team", f"角色版本无法唯一映射：{name!r}")
        return uid

    def stage(self, enemy, area, *, levels=(), maximum_hp=None):
        """Resolve the exact observed formation; conflicting evidence never falls back."""
        keys = self.enemy_stages.get(enemy, ())
        levels = tuple(sorted(levels))
        observed = bool(levels) or maximum_hp is not None
        hard = [key for key in keys if key.endswith("|hard")] if area in (4, 5) or observed else []
        local = [key for key in keys if key.endswith(f"|a{area}")]
        if area is not None and any(re.search(r"\|a[1-5]$", key) for key in keys):
            keys = local + hard
        else:
            keys = [key for key in keys if not key.endswith("|hard")] + hard
        matches = []
        for key in keys:
            record = self.stages[key]
            foes = record.get("enemies") or ()
            if (not foes or record.get("wave") not in self.cn["waves"]
                    or len(self.cn["quests"].get(record["wave"], ())) != 1):
                continue
            if levels and tuple(sorted(foe["lv"] for foe in foes)) != levels:
                continue
            if maximum_hp is not None and (len(foes) != 1 or foes[0]["hp"] != maximum_hp):
                continue
            matches.append(key)
        return matches[0] if len(matches) == 1 and (observed or matches[0] not in hard) else None

    def _encounter(self, stage, mods):
        if isinstance(stage, str) and stage in self.stages:
            wave = self.stages[stage]["wave"]
        elif type(stage) is int or isinstance(stage, str) and stage.isascii() and stage.isdecimal():
            wave = int(stage)
        else:
            raise MZQInputError("stage", f"无法确定具体敌阵：{stage!r}")
        foes = self.cn["waves"].get(wave)
        choices = self.cn["quests"].get(wave, ())
        quest_id = mods.get("labyrinth_quest_id")
        if quest_id is not None:
            choices = [row for row in choices if row[0] == quest_id]
        if not foes or len(choices) != 1:
            raise MZQInputError("stage", f"wave {wave} 缺敌阵或无法唯一确定关卡 ID")
        quest, seconds = choices[0]
        suffix = stage.rpartition("|")[2] if isinstance(stage, str) else ""
        stage_difficulty = int(suffix[1:]) if re.fullmatch(r"d[1-5]", suffix) else None
        difficulty = _integer(mods.get("labyrinth_difficulty", stage_difficulty or 5),
                              "labyrinth_difficulty", 1, 5)
        if stage_difficulty is not None and stage_difficulty != difficulty:
            raise MZQInputError("labyrinth_difficulty", f"难度 {difficulty} 与 {stage} 冲突")
        return dict(WaveGroupId=wave, LabyrinthQuestId=quest, GuildEnemyList=list(foes),
                    LabyrinthDifficulty=difficulty, BattleTime=seconds)

    def relay_caps(self, stage, mods):
        encounter = self._encounter(stage, mods)
        hp = self.cn["enemy_hp"]
        return [[enemy, _integer(hp.get(enemy), f"relay.hp.{enemy}", 1)] for enemy in encounter["GuildEnemyList"]]

    def _account(self, growth, mods):
        knight = mods.get("knight") or {}
        levels = growth.get("levels", knight.get("levels")) or {}
        talent = {i: _integer(levels.get(element), f"account.levels.{element}")
                  for i, element in enumerate(ELEMENTS, 1)}
        nodes = self.cn["talent_nodes"]
        explicit = growth.get("talent_skill_node_levels")
        completed = growth.get("element_nodes")
        through = (growth.get("element_merge_estimate") or {}).get("completed_through")
        progress = growth.get("element_skill_progress") or {}
        if explicit is not None:
            talent_nodes = {}
            for key, value in explicit.items():
                node = _integer(int(key), "account.talent_skill_node_levels", 1)
                if node not in nodes:
                    raise MZQInputError("account.talent_skill_node_levels", f"未知国服节点 {node}")
                talent_nodes[node] = _integer(value, f"account.talent_skill_node_levels.{node}", 0, nodes[node])
            if type(completed) is int and completed != sum(bool(level) for level in talent_nodes.values()):
                raise MZQInputError("account.talent_skill_node_levels", "节点数与扫描总量冲突")
        elif ((completed in (None, len(nodes)) and through == len(nodes))
              or (completed == len(nodes) and progress.get("page") == 6
                  and progress.get("page_complete") is True)):
            talent_nodes = dict(nodes)
        elif completed is None and (knight.get("skill_page"), knight.get("skill_row")) == (6, 40):
            talent_nodes = dict(nodes)
        elif type(completed) is int and completed == 0:
            talent_nodes = {}
        else:
            raise MZQInputError("account.talent_skill_node_levels", "属性树进度不足以确定具体节点等级")
        master = _integer(growth.get("master_nodes", knight.get("master_nodes")),
                          "account.master_nodes", 0, len(self.cn["master_nodes"]))
        master_nodes = {node: 1 for node in range(1, master + 1)}
        if not master_nodes.keys() <= self.cn["master_nodes"]:
            raise MZQInputError("account.master_nodes", "国服伙伴强化节点缺失")
        snapshot = mods.get("alpha_snapshot")
        if snapshot is None and "alpha" in growth:
            from .alpha import for_run
            snapshot = for_run(growth)
        if snapshot is not None:
            if snapshot.get("status") != "complete" or snapshot.get("unknown_ids") or "active_ids" not in snapshot:
                raise MZQInputError("account.alpha_tree", "阿尔法节点未确认，禁止精确模拟")
            alpha = snapshot["active_ids"]
            if not isinstance(alpha, list):
                raise MZQInputError("account.alpha_tree", "阿尔法节点列表无效")
        else:
            alpha = growth.get("alpha_activated_node_ids", mods.get("alpha_activated_node_ids"))
        if alpha is None:
            if "alpha_tree_full" in growth:
                full = growth["alpha_tree_full"]
            elif "alpha_tree_full" in mods:
                full = mods["alpha_tree_full"]
            else:
                full = True
            if type(full) is not bool:
                raise MZQInputError("account.alpha_tree", "阿尔法树状态必须为布尔值")
            alpha = sorted(self.cn["alpha_nodes"]) if full else []
        elif (not isinstance(alpha, (list, tuple)) or any(type(node) is not int for node in alpha)
              or len(set(alpha)) != len(alpha) or not set(alpha) <= self.cn["alpha_nodes"]):
            raise MZQInputError("account.alpha_tree", "含重复或未知的国服阿尔法节点")
        from .alpha import next_nodes
        try:
            next_nodes(list(alpha))
        except ValueError as exc:
            raise MZQInputError("account.alpha_tree", str(exc)) from exc
        roles = growth.get("mastery_slots", mods.get("mastery_slots")) or {}
        mastery = {}
        for (role, slot), key in self.cn["mastery"].items():
            cards = roles.get(role) or {}
            card = cards.get(str(slot), cards.get(slot)) or {}
            field = f"account.mastery_slots.{role}.{slot}"
            mastery[key] = [_integer(card.get("level"), field + ".level", 1, 30),
                            _integer(card.get("stars"), field + ".stars", 0, 5)]
        if len(mastery) != 32:
            raise MZQInputError("account.mastery_slots", "国服职能强化映射不完整")
        return dict(TalentSkillLevels=talent, TalentSkillNodeLevels=talent_nodes,
                    MasterSkillNodeLevels=master_nodes, LabyrinthEnhancedNodeIds=sorted(alpha), RoleMastery=mastery)

    def _relics(self, ledger):
        if not isinstance(ledger, Mapping) or ledger.get("verified") is False or not isinstance(ledger.get("items"), Mapping):
            raise MZQInputError("relics", "缺少已确认的遗物库存")
        members = _integer(ledger.get("members"), "relics.members")
        coins = _integer(ledger.get("coins"), "relics.coins")
        counts, points = {}, Counter()
        for key, count in ledger["items"].items():
            if ((type(key) is not int and not (isinstance(key, str) and key.isascii() and key.isdecimal()))
                    or int(key) not in self.cn["relics"] or int(key) in counts):
                raise MZQInputError("relics.items", f"未知或重复的国服遗物 ID：{key!r}")
            item = int(key)
            counts[item] = _integer(count, f"relics.items.{item}")
            series, amount = self.cn["relics"][item]
            if series and amount:
                points[series] += amount * count
        observed_points = ledger.get("points")
        if observed_points is not None and (
            not isinstance(observed_points, Mapping)
            or Counter({key: value for key, value in observed_points.items() if value}) != +points
        ):
            raise MZQInputError("relics.points", "遗物库存推导的套装点数与观测冲突")
        return dict(LabyrinthRelicIds=[item for item, count in counts.items() for _ in range(count)],
                    LabyrinthOwnedUnitsCount=members, LabyrinthAlphaRupee=coins)

    def _roster(self, portraits):
        if portraits is None:
            return {}, (), False
        if hasattr(portraits, "sightings"):
            sightings, status = portraits.sightings, portraits.scan
        else:
            data = _read(portraits, "portraits")
            if data.get("version") != 2:
                raise MZQInputError("portraits", "需要 v2 角色扫描")
            sightings, status = data.get("sightings"), data.get("scan")
        if not isinstance(sightings, list):
            raise MZQInputError("portraits.sightings", "缺少角色扫描名单")
        roster, unknown = defaultdict(list), []
        for row in sightings:
            uid = self._uid(row.get("name"))
            if uid is not None:
                roster[uid].append(row)
                continue
            base = row.get("base")
            if not base and hasattr(portraits, "base_of_sighting"):
                base = portraits.base_of_sighting(row)
            unknown.append(_base(base or row.get("name") or ""))
        status = status or {}
        complete = (status.get("done") is True and bool(sightings)
                    and status.get("count", len(sightings)) == len(sightings))
        return roster, unknown, complete

    def _ex(self, uid, equipped, source):
        ids, levels, subs = [0] * 3, [0] * 3, {i: [-1] * 8 for i in range(3)}
        if equipped == []:
            source["ex"] = "cn_labyrinth_npc_empty" if source["ownership"] == "npc" else "scan_empty"
            return ids, levels, subs
        categories = self.cn["ex_slots"].get(uid)
        if equipped is None:
            if not categories or any(category not in self.cn["gold"] for category in categories):
                raise MZQInputError("players.ex", f"{uid} 缺少可装备的国服金装分类")
            source["ex"] = "estimated_cn_gold_ex"
            return [self.cn["gold"][category] for category in categories], [5] * 3, subs
        if not isinstance(equipped, (list, tuple)) or len(equipped) != 3:
            raise MZQInputError("players.ex", f"{uid} EX 槽必须为空列表或三槽")
        source["ex"] = "scan"
        source["uncertain_ex_slots"] = [slot for slot, item in enumerate(equipped, 1) if item is None]
        for slot, item in enumerate(equipped):
            if item is None or item == {}:
                continue
            item_id = _integer(item.get("id"), f"players.{uid}.ex[{slot}].id", 1)
            if not categories or self.cn["ex_items"].get(item_id) != categories[slot]:
                raise MZQInputError("players.ex", f"{uid} EX 槽 {slot + 1} 与国服装备 {item_id} 分类不符")
            ids[slot] = item_id
            levels[slot] = _integer(item.get("enhance_level"), f"players.{uid}.ex[{slot}].level", 0, 5)
            statuses = self.cn["subs"].get(item_id, ())
            for index, affix in enumerate(item.get("affixes") or (), 1):
                if not affix:
                    continue
                row, stat, grade = affix.get("row", index), EX_STATUS.get(affix.get("stat")), affix.get("grade")
                if type(row) is int and 1 <= row <= 4 and stat in statuses and grade in tuple("DCBAS"):
                    start = (row - 1) * 2
                    subs[slot][start:start + 2] = [statuses.index(stat), "DCBAS".index(grade)]
                else:
                    source.setdefault("unmapped_ex_affixes", []).append({"slot": slot + 1, "row": row})
        return ids, levels, subs

    def _player(self, uid, rows, loan, source):
        profile = self.profiles[uid]
        training, observed_unique, equipped = {}, {}, None
        source["ownership"] = "npc" if loan else "owned"
        if loan:
            if uid not in self.cn["npc"] or "loan" not in profile:
                raise MZQInputError("players.npc", f"{profile['name']} 没有国服黎明界 NPC 模板")
            # CN 2026-12-11 labyrinth_npc_unit_enhance_data, template 1002.
            six_star = frozenset({105601, 108801, 100101, 103301, 106501, 101001, 103801, 104201, 105101, 102801, 106001, 100501, 103701, 101401, 104601, 107801, 102301, 105501, 108701, 103201, 106401, 100901, 101801, 105001, 102701, 105901, 100401, 103601, 101301, 104501, 102201, 104701, 105401, 103101, 106301, 122301, 100801, 104001, 101701, 104901, 102601, 105801, 100301, 101201, 104401, 107601, 102101, 105301, 103001, 100701, 107101, 101601, 104801, 102501, 105701, 108901, 100201, 103401, 106601, 101101, 104301, 107501, 102001, 105201, 102901, 106101, 100601, 101501})
            level, rank, star = 320, 34, 6 if uid in six_star else 3
            equipment = profile["loan"]["equipment"]
            unique = [level or -1 for level in profile["loan"]["unique_levels"]]
            bond, equipped = {uid: 0}, []
        else:
            for row in rows:
                observed = row.get("training") or {}
                training.update({key: value for key, value in observed.items()
                                 if key in ("level", "rank", "star") and value is not None})
                for slot in UNIQUE_SLOTS:
                    item = (observed.get("unique") or {}).get(slot) or {}
                    if (value := observed_level(slot, item)) is not None:
                        observed_unique[slot] = value
                if row.get("ex_slots") is not None:
                    equipped = row["ex_slots"]
                elif "ex_slots" in row and equipped is None:
                    equipped = [None] * 3
            base = profile["stats"]
            source["reference_fields"] = [field for field in ("level", "rank", "star") if field not in training]
            source["reference_unique_slots"] = [slot for slot in UNIQUE_SLOTS if slot not in observed_unique]
            level = _integer(training.get("level", base["lv"]), f"players.{uid}.level", 1)
            rank = _integer(training.get("rank", base["rank"]), f"players.{uid}.rank", 1)
            star = _integer(training.get("star", base["star"]), f"players.{uid}.star", 1, 6)
            equipment = profile["equipment"]
            unique = [observed_unique.get(slot, reference or -1)
                      for slot, reference in zip(UNIQUE_SLOTS, profile["unique"])]
            bond = {unit: self.profiles[unit]["bond"] for unit in profile["bond_units"] if unit in self.profiles}
            bond[uid] = profile["bond"]
        if unique[0] < 1:
            unique[1] = -1
        slots = self.cn["gear"].get((uid, rank))
        if slots is None:
            raise MZQInputError("players.rank", f"国服母库没有 {uid} 的 Rank {rank}")
        gear = dict(equipment)
        ids, levels, subs = self._ex(uid, equipped, source)
        return dict(unitId=uid, level=level, rarity=star, rank=rank,
                    equipLevel=[gear.get(item, -1) for item in slots], skillLevel=[level] * 4,
                    uniqueEqLv=unique[0], uniqueEq2Lv=unique[1], playLoveDic=bond,
                    exEquip=ids, exEquipLevel=levels, exEquipSubs=subs)

    def _prepared_player(self, uid, rows, loan, source, cache):
        if cache is None:
            return self._player(uid, rows, loan, source)
        # Portraits contain image metadata as well as battle evidence. Only the fields
        # consumed by _player affect reuse, and row order determines observation priority.
        evidence = [{k: row[k] for k in ("training", "ex_slots") if k in row} for row in rows]
        saved = cache.get(uid)
        if saved is not None and saved[:2] == (loan, evidence):
            _, _, player, provenance = saved
            source.update(deepcopy(provenance))
            return deepcopy(player)
        player = self._player(uid, rows, loan, source)
        cache[uid] = (loan, deepcopy(evidence), deepcopy(player), deepcopy(source))
        return player

    def rf_requirements(self, players):
        """Return the active CN replacements and the evidence required by each slot."""
        for player in players:
            uid = player["unitId"]
            variants = self.cn["skills"].get(uid)
            if not variants:
                raise MZQInputError("players.rf_coverage", f"{uid} 缺少国服技能版本表")
            switches = (
                player["rarity"] >= 6, player["uniqueEqLv"] > 0,
                player["uniqueEq2Lv"] >= 0, player["rarity"] >= 5,
            )
            # Check the skill levels sent in the request even at lower ranks.
            for slot, evolution, index in RF_SKILL_SLOTS:
                if slot not in variants:
                    continue
                evolved = index is not None and switches[index]
                skill = (variants.get(evolution) if evolved else None) or variants[slot]
                level = player["skillLevel"][index] if index is not None else player["level"]
                match = next((rule for rule in self.cn["rf"].get(skill, ())
                              if rule[1] <= level and (rule[2] < 0 or level <= rule[2])), None)
                if match is None or not match[0]:
                    continue
                replacement, minimum, _ = match
                if (slot == "union_burst" and not evolved
                        and replacement == variants.get(evolution)):
                    continue
                yield (uid, skill, replacement), slot, level, minimum

    def check_rf(self, players, verified_rf=()):
        """Reject CN replacements missing from the active service's verified coverage."""
        covered = frozenset(verified_rf)
        missing = [f"{self.profiles[uid]['name']}({uid}) {slot} {skill}→{replacement}，Lv{level} ≥ {minimum}"
                   for (uid, skill, replacement), slot, level, minimum in self.rf_requirements(players)
                   if (uid, skill, replacement) not in covered]
        if missing:
            raise MZQInputError("players.rf_coverage", "未验证国服替换资源：" + "；".join(missing))

    def rf_probe_pairs(self, player, verified_rf):
        """Build a same-panel control below the active RF threshold."""
        levels = dict((slot, index) for slot, _, index in RF_SKILL_SLOTS)
        for key, slot, _, threshold in self.rf_requirements([player]):
            _, skill, replacement = key
            if key in verified_rf or threshold <= 1:
                continue
            low = threshold - 1
            # A lower-tier RF can already replace the same parent skill in the control.
            base = next((other for other, start, end in self.cn["rf"][skill]
                         if start <= low and (end < 0 or low <= end)), 0) or skill
            old_action, new_action = (self.cn["rf_actions"].get(sid) for sid in (base, replacement))
            if not old_action or not new_action or old_action == new_action:
                continue
            below = dict(player, skillLevel=list(player["skillLevel"]))
            index = levels[slot]
            if index is None:
                below.update(level=low, skillLevel=[min(level, low) for level in below["skillLevel"]])
            else:
                below["skillLevel"][index] = low
            yield key, (below, player, old_action, new_action)

    def build(self, team, stage, mods=None, *, portraits=None, account_growth=None, diagnostics=None,
              verified_rf=(), use_observed_ex=True, player_cache=None):
        """Make one fresh-battle request; raise MZQInputError on incomparable state.

        An optional diagnostics dict receives player fallback and uncertainty information
        only once the entire request has been built successfully. Live advice uses
        default gold EX for owned units; replays can use their recorded EX.
        A caller-owned player cache is scoped to one advisor and reference set.
        """
        mods = mods or {}
        sources = {}
        try:
            request = self._build(team, stage, mods, portraits, account_growth, sources, verified_rf,
                                  use_observed_ex=use_observed_ex, player_cache=player_cache)
        except MZQInputError:
            raise
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            raise MZQInputError("input", f"数据结构无效：{exc}") from exc
        if diagnostics is not None:
            diagnostics.update(players=sources)
        return request

    def _build(self, team, stage, mods, portraits, account_growth, sources, verified_rf, *, use_observed_ex, player_cache):
        if (mods.get("attempt", 0) or mods.get("team_no", 1) not in (None, 0, 1)
                or any(mods.get(key) is not None for key in ("enemy_start_hp", "player_start_tp", "player_start_hp"))):
            raise MZQInputError("battle_state", "仅支持无承接状态的单队初始战斗")
        encounter = self._encounter(stage, mods)
        players = self.player_panels(team, mods, portraits, sources, use_observed_ex=use_observed_ex,
                                    player_cache=player_cache, maximum=5)
        self.check_rf(players, verified_rf)
        growth = _read(account_growth, "account_growth") if account_growth is not None else {}
        relics = self._relics(mods.get("verified_relics"))
        if self.cn["roster_relics"].intersection(relics["LabyrinthRelicIds"]):
            names = mods.get("labyrinth_owned_units")
            owned = [self._uid(name) for name in names] if isinstance(names, (list, tuple)) else []
            uids = {r["unitId"] for r in players}
            if (None in owned or len(set(owned)) != len(owned) or len(owned) != relics["LabyrinthOwnedUnitsCount"]
                    or not uids.issubset(owned)):
                raise MZQInputError("relics.owned_units", "持有人数遗物需要完整且已确认的迷宫角色名单")
            relics["LabyrinthOwnedUnitIds"] = sorted(owned)
        return {
            **encounter, **self._account(growth, mods), **relics,
            "PlayerList": players, "CalcStats": 383, "IsGuildBattle": True, "IsSkipping": True,
            "IsSetMode": True, "IsAutoMode": False, "SetToggles": [True] * len(players),
            "RepeatCount": 1, "NeedOnceResult": True, "ActionProgressFrames": [],
            "UBExecTimeList": None, "TalentFullInfo": False,
            "Settings": {"UseFixedRandomSeed": True, "RandomSeed": 7},
        }

    def player_panels(self, team, mods, portraits, sources, *, use_observed_ex=True, player_cache=None, maximum=64):
        """Normalize a visible roster using the same evidence as battle requests."""
        uids = [self._uid(name) for name in team]
        if not 1 <= len(uids) <= maximum or None in uids or len(set(uids)) != len(uids):
            raise MZQInputError("team", f"需要 1 至 {maximum} 个可唯一映射且互异的国服角色版本")
        roster, unknown, complete = self._roster(portraits)
        training = mods.get("observed_training") or {}
        ex = (mods.get("observed_ex") or {}) if use_observed_ex else {}
        training = {self._uid(name): data for name, data in training.items()}
        ex = {self._uid(name): data for name, data in ex.items()}
        unlisted = {self._uid(name) for name in mods.get("unlisted") or ()}
        players = []
        for uid in sorted(uids, key=lambda key: (self.profiles[key]["range"], key)):
            name = self.profiles[uid]["name"]
            source = sources[uid] = {}
            rows = list(roster.get(uid, ()))
            if not rows and portraits is None and (uid in training or uid in ex) and uid not in unlisted:
                rows.append({})
            if rows:
                if not use_observed_ex:
                    rows = [{key: value for key, value in row.items() if key != "ex_slots"} for row in rows]
                evidence = {}
                if uid in training:
                    evidence["training"] = training[uid]
                if uid in ex:
                    evidence["ex_slots"] = ex[uid]
                players.append(self._prepared_player(uid, [*rows, evidence], False, source, player_cache))
            else:
                if not complete or any(base == _base(name) or base not in self.bases for base in unknown):
                    raise MZQInputError("players.ownership", f"{name} 的持有状态未确认")
                players.append(self._prepared_player(uid, [], True, source, player_cache))
        return players
