"""Frame-based straight projectile geometry used by the replay trial."""

from math import ceil, hypot


FRAME_RATE = 60
WORLD_SCALE = 1 / 540
# Model scale used by the reference simulator. The current CN runtime has not
# been measured against the video viewport.
TRIAL_SPINE_SCALE = 0.675 * WORLD_SCALE


def normal_launches(projectiles):
    """Accept the common single-shot, owner-to-target linear normal route."""
    launches = {}
    for uid, unit in projectiles.items():
        records = unit.get("normal_attack", ())
        if len(records) != 1:
            continue
        record = records[0]
        route = record["route"]
        if (route["EffectTarget"] != 0 or route["TargetBone"] not in (0, 2, 3, 4)
                or route["FireArmEndTarget"] != 2 or route["FireArmEndTargetBone"] not in (0, 2, 3)
                or route["IsAbsoluteFireArm"] or route["TrackType"] or route["TrackTarget"]
                or len(record["seconds_from_skill_start"]) != 1):
            continue
        assets = [record[side] for side in ("left", "right")]
        if any(asset["parameters"]["MoveType"] != 0 or asset["parameters"]["MoveRate"] <= 0
               or "local_position" not in asset.get("prefab_geometry", {}) for asset in assets):
            continue
        launches[uid] = record
    return launches


def _anchor(actor_x, pose, direction, bone):
    bx, by = pose["center_bone"] if bone else (0, 0)
    return actor_x * WORLD_SCALE + direction * bx * TRIAL_SPINE_SCALE, by * TRIAL_SPINE_SCALE


def normal_impact_frames(launch, source, target, source_pose, target_pose, launched_at):
    """Yield simulation timestamps until impact, using current target x for collision."""
    route = launch["route"]
    direction = 1 if source.side == 0 else -1
    asset = launch["right" if direction > 0 else "left"]
    speed = asset["parameters"]["MoveRate"]
    geometry = asset["prefab_geometry"]
    x, y = _anchor(source.x, source_pose, direction, route["TargetBone"])
    x += geometry["local_position"]["x"]
    y += geometry["local_position"]["y"]
    aim_x, aim_y = _anchor(target.x, target_pose, -direction, route["FireArmEndTargetBone"])
    distance = hypot(aim_x - x, aim_y - y)
    step = speed / FRAME_RATE
    dx = (aim_x - x) * step / distance if distance else 0
    low, _, high, _ = next(iter(target_pose["center_boxes"].values()))
    target_center = -direction * (low + high) * TRIAL_SPINE_SCALE / 4
    target_half_width = (high - low) * TRIAL_SPINE_SCALE / 4
    projectile_center = geometry["collider_center"]["x"]
    contact_width = target_half_width + geometry["collider_extent"]["x"] / 2
    for frame in range(1, ceil((distance + 1) / step) + 1):
        center = x + dx * frame + projectile_center
        if abs(center - (target.x * WORLD_SCALE + target_center)) <= contact_width:
            hit_delay = ceil((0.2 / speed) * FRAME_RATE) / FRAME_RATE
            yield launched_at + (frame - 1) / FRAME_RATE + hit_delay
            return target.alive
        yield launched_at + frame / FRAME_RATE
        if not target.alive:
            return False
    return False
