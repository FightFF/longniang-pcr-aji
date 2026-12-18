"""Damage multipliers shared by normal attacks and skill hits."""

from .labyrinth_env import attenuate_damage


def defense_multiplier(defense: float, penetration: float) -> float:
    """Apply penetration to the damage prevented by the target's defense."""
    defense = max(0.0, defense)
    return (100.0 + min(defense, max(0.0, penetration))) / (100.0 + defense)


def log_barrier_hit(normal, critical, chance, forced_weight, forced_hit, previous):
    """Evaluate the shield on each action total and allocate damage to this hit."""
    low_hit = critical if forced_hit else normal
    low_total = normal + (critical - normal) * forced_weight
    high_hit = high_total = critical
    if chance == 0:
        high_hit, high_total = low_hit, low_total
    elif chance == 1:
        low_hit, low_total = high_hit, high_total

    def portion(before, total, hit):
        reduced = attenuate_damage(before + total) - attenuate_damage(before)
        return reduced * (hit / total) if total > 0 else 0.0

    low = portion(previous[0], low_total, low_hit)
    high = portion(previous[1], high_total, high_hit)
    return low + chance * (high - low), (low_hit, high_hit)
