"""Read named observations from either roster export."""


def merge_known(current, incoming):
    for key, value in incoming.items():
        if isinstance(value, dict):
            merge_known(current.setdefault(key, {}), value)
        elif value is not None:
            current[key] = value


def merge_equipment(equipment, observations):
    for name, slots in observations.items():
        if not isinstance(slots, list) or len(slots) != 3:
            raise ValueError(f"{name}: expected three EX slots")
        previous = equipment.setdefault(name, [None] * 3)
        for i, item in enumerate(slots):
            if item is not None:
                previous[i] = {"stats": {}} if item == {} else item


def snapshot(scan, overrides=None):
    training, equipment = {}, {}

    for row in scan.get("sightings", []) + scan.get("roster", []):
        name = row.get("name")
        if not name:
            continue
        merge_known(training.setdefault(name, {}), row.get("training") or {})
        if row.get("ex_slots") is not None:
            merge_equipment(equipment, {name: row["ex_slots"]})
    merge_equipment(equipment, overrides or {})
    return training, equipment
