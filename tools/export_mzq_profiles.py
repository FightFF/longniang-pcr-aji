"""Project the public CN character reference to the game data used by MZQInputs."""

import argparse
import json
import sys
from pathlib import Path


def project(reference):
    units = {}
    for uid, unit in (reference["units"] | reference.get("additional_cn_playable_units", {})).items():
        owned = unit["reference"]
        bond = owned["default_bond"]
        units[uid] = {
            "name": unit["name"], "range": unit["range"],
            "stats": {key: owned["stats"][key] for key in ("lv", "rank", "star")},
            "equipment": owned["equipment"], "unique": owned["unique_levels"],
            "bond": bond["level"],
            "bond_units": sorted({story // 1000 * 100 + 1 for story in bond["story_ids"]}),
        }
        if "loan" in unit:
            units[uid]["loan"] = {key: unit["loan"][key] for key in ("equipment", "unique_levels")}
    return {"cn_master_sha256": reference["cn_master_sha256"], "units": units}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path, help="CN cn-character-combat.json")
    parser.add_argument("output", help="output JSON, or - for stdout")
    args = parser.parse_args()
    index = project(json.loads(args.reference.read_bytes()))
    header = json.dumps(index["cn_master_sha256"])
    rows = [f"    {json.dumps(uid)}: {json.dumps(unit, ensure_ascii=False, separators=(',', ':'))}"
            for uid, unit in index["units"].items()]
    content = f'{{"cn_master_sha256": {header}, "units": {{\n' + ",\n".join(rows) + "\n}}\n"
    if args.output == "-":
        sys.stdout.buffer.write(content.encode("utf-8"))
    else:
        Path(args.output).write_text(content, encoding="utf-8")


if __name__ == "__main__":
    main()
