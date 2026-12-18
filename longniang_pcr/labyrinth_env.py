"""CN labyrinth difficulty actor 299800, extracted from 770900101–770900501."""

from dataclasses import dataclass
from math import log1p


@dataclass(frozen=True)
class Difficulty:
    fixed_def: int = 0
    def_pct: int = 0
    damage_cut: int = 0
    damage_up: int = 0
    crit_down: int = 0
    life_steal_down: int = 0
    tp_cut: int = 0
    heal_down: int = 0


DIFFICULTIES = {
    "d1": Difficulty(fixed_def=50),
    "d2": Difficulty(fixed_def=100, def_pct=10, damage_cut=10, damage_up=20),
    "d3": Difficulty(fixed_def=175, def_pct=20, damage_cut=10, damage_up=30, crit_down=400),
    "d4": Difficulty(fixed_def=250, def_pct=35, damage_cut=20, damage_up=40, crit_down=800, life_steal_down=30),
    "d5": Difficulty(fixed_def=300, def_pct=50, damage_cut=30, damage_up=50, crit_down=1200,
                     life_steal_down=60, tp_cut=50, heal_down=20),
}
AREA_STAGES = {"a1", "a2", "a3", "a4", "a5", "hard"}
ENEMY_OPENING_MARK = 163  # CN action 299800102, all five difficulty actors
ENEMY_OPENING_MARK_DURATION = 120.0

# CN enemy descriptions and type 17 threshold actions agree for these skills.
HP_PHASE_SKILLS = {3044044, 3103085, 3025015, 3017014}

# CN labyrinth_enhance_node → labyrinth_enhance_data. Panel and formation
# percentages use basis points. Damage and mastery values use percent points.
ALPHA_FULL_STATS = {
    "hp": 4500, "atk": 5000, "matk": 5000, "pdef": 2500, "mdef": 2500,
    "crit": 5000, "mcrit": 5000, "cdmg": 50, "mcdmg": 50,
    "dealt_p": 15, "dealt_m": 15, "formation": 5000,
}
ALPHA_FULL_MASTERY = {"normal_attack": 50, "buff": 25, "debuff": 25, "heal": 25, "status_hit": 50}


def for_stage(stage: str) -> Difficulty | None:
    suffix = stage.rpartition("|")[2]
    return DIFFICULTIES.get("d5" if suffix in AREA_STAGES else suffix)


def attenuate_damage(amount: float) -> float:
    """CN 299800101 applies to the full damage action before hit weights."""
    scale = 1_000_000
    return scale * log1p(max(0.0, amount) / scale)
