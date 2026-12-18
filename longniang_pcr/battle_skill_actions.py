"""Prepare the action graph for battle skill effects."""


def hp_branch_children(action, by_id):
    """Find type-23 HP branches targeting the parent's own hit group."""
    condition, yes, no = action["d"]
    if action["t"] != 23 or not 901 <= condition <= 999:
        return None
    keys = ("ta", "ar", "rg", "tt", "tn", "tc")
    children = [by_id.get(value) for value in (yes, no) if value]
    if not children or any(
        child is None or child.get("dep") != action["id"]
        or any(child.get(key) != action.get(key) for key in keys)
        for child in children
    ):
        return None
    return yes, no


def plan_skill_actions(skill, timing):
    acts = skill.get("acts") or []
    children = set()
    field_branches = {}
    for act in acts:
        if act["t"] in (23, 28):
            children.update(int(x) for x in act["d"][1:3] if x)
        elif act["t"] == 53 and (tuple(act["v"][:2]) in ((0, 1), (1, 0), (1, 2))
                                 or act["d"][0] == 131600102):  # 莉莉（夏日）的大招治疗领域
            field_branches[act["id"]] = act["d"]
        elif act["t"] == 114:
            children.update(act["d"][:2])
        elif act["t"] == 133:
            children.add(int(act["d"][0]))
    field_children = {child for _, yes, no in field_branches.values() for child in (yes, no) if child}
    field_dependents = set(field_children)
    while linked := {act["id"] for act in acts if act.get("dep") in field_dependents} - field_dependents:
        field_dependents.update(linked)
    children.update(field_children)
    # 数值修正的动作在技能里常常排在被修正的动作后面：先把它们算掉
    def priority(act):
        if act["id"] in field_branches:
            return -2.0
        if act["t"] in (26, 27, 74) and act["tt"] == 7:
            return -1.0
        hits = timing.get(str(act["id"]))
        return hits[0][0] if hits else 0.0

    acts = sorted(acts, key=priority)
    queue = [act for act in acts if act["id"] not in children]
    return acts, queue, children, field_branches, field_dependents, priority
