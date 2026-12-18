"""Only the replay CLI loads these overrides; reuse unchanged application modules."""
from pathlib import Path

__path__.append(str(Path(__file__).resolve().parents[4] / "longniang_pcr"))
