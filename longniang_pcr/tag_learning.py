"""Persist actual battle profiles and explicitly attributed tag observations.

Use stable snapshot, attempt and evidence IDs across retries. Ratios are
observed / uncorrected expected from appropriate battle evidence. For
normalized shares, compute the expected shares again without learned
weights so the denominator also comes from the uncorrected lineup.
"""
from __future__ import annotations

from collections.abc import Collection, Mapping
from contextlib import closing, contextmanager
from dataclasses import dataclass
import json
import math
from pathlib import Path
import sqlite3
from statistics import median
from typing import Any


PERSONAL_STEP = 0.15
TEAM_STEP = 0.03
MIN_CORRECTION = 0.5
MAX_CORRECTION = 1.5
TagValues = Mapping[str | int | None, Mapping[str, float | None]]
Attribution = Mapping[str | int | None, Collection[str]]
METADATA_FIELDS = frozenset({
    "seconds", "game_seconds", "cause", "opening_hp", "final_hp", "damage",
    "damage_source", "source", "team_size", "same_team", "conditions", "front_need",
    "hp_team_verified", "hp_order", "early_deaths", "damage_survivor_conditioned",
})
PROTECTION_TAGS = frozenset({"heal", "shield", "patkdown", "matkdown"})
FRONT_SURVIVAL_TAGS = {"ptank", "mtank", "selfheal"}
SUPPORT_TAGS = PROTECTION_TAGS | {"pbreak", "mbreak", "pbuff", "mbuff", "speed", "tpopen"}
SURVIVAL_LOSSES = frozenset({"protection", "front", "collapse", "wiped"})


@dataclass(frozen=True)
class Scope:
    """Learning partition. Use stable identifiers for enemy, tier and team."""

    kind: str
    enemy: str | int | None = None
    tier: str | int | None = None
    team: str | int | None = None

    def __post_init__(self):
        object.__setattr__(self, "kind", _identifier(self.kind))
        if self.kind in ("normal", "ordinary"):
            object.__setattr__(self, "kind", "normal")
            object.__setattr__(self, "enemy", None)
        for field in ("enemy", "tier", "team"):
            value = getattr(self, field)
            if value is not None:
                object.__setattr__(self, field, _identifier(value))

    def key(self) -> str:
        return _json([self.kind, self.enemy, self.tier, self.team])


def _identifier(value: str | int) -> str:
    if isinstance(value, bool) or not isinstance(value, (str, int)) or not str(value).strip():
        raise ValueError("expected a nonempty identifier")
    return str(value)


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


class TagLearning:
    """SQLite storage for one learning book. Public mutations are atomic."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS snapshots (
                    id TEXT PRIMARY KEY,
                    scope TEXT NOT NULL,
                    profiles TEXT NOT NULL,
                    enemy_profile TEXT
                );
                CREATE TABLE IF NOT EXISTS attempts (
                    id TEXT PRIMARY KEY,
                    snapshot_id TEXT NOT NULL REFERENCES snapshots(id),
                    result TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS evidence (
                    id TEXT NOT NULL UNIQUE,
                    attempt_id TEXT NOT NULL REFERENCES attempts(id),
                    tag TEXT NOT NULL,
                    subject TEXT NOT NULL,
                    ratio REAL NOT NULL,
                    attributable INTEGER NOT NULL,
                    UNIQUE (attempt_id, tag, subject)
                );
                CREATE TABLE IF NOT EXISTS protection_observations (
                    attempt_id TEXT NOT NULL REFERENCES attempts(id),
                    subject TEXT NOT NULL,
                    PRIMARY KEY (attempt_id, subject)
                );
                CREATE TABLE IF NOT EXISTS attempt_metadata (
                    attempt_id TEXT PRIMARY KEY REFERENCES attempts(id),
                    payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS early_death_observations (
                    attempt_id TEXT NOT NULL REFERENCES attempts(id),
                    subject TEXT NOT NULL,
                    rank INTEGER NOT NULL,
                    position TEXT NOT NULL,
                    second INTEGER NOT NULL,
                    hit_type TEXT,
                    PRIMARY KEY (attempt_id, subject)
                );
                CREATE TABLE IF NOT EXISTS composition_contrasts (
                    scope TEXT NOT NULL,
                    conditions TEXT NOT NULL,
                    winner_team TEXT NOT NULL,
                    loser_team TEXT NOT NULL,
                    winner_id TEXT NOT NULL REFERENCES attempts(id),
                    loser_id TEXT NOT NULL REFERENCES attempts(id),
                    evidence TEXT NOT NULL,
                    PRIMARY KEY (scope, conditions, winner_team, loser_team)
                );
                CREATE INDEX IF NOT EXISTS tag_snapshots_scope ON snapshots(scope);
                CREATE INDEX IF NOT EXISTS tag_attempts_snapshot ON attempts(snapshot_id);
            """)

            # Existing evidence describes the pre-mastery panels. Keep the historical
            # snapshots and results, but learn weights only from the new baseline.
            db.execute("BEGIN IMMEDIATE")
            if "mastery_baseline" not in {row[1] for row in db.execute("PRAGMA table_info(snapshots)")}:
                db.execute("ALTER TABLE snapshots ADD COLUMN mastery_baseline INTEGER NOT NULL DEFAULT 0")
                db.execute("DELETE FROM composition_contrasts")

    @contextmanager
    def _connect(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            yield db

    def save_snapshot(
        self, snapshot_id: str, scope: Scope, profiles: dict[str | int, dict],
        *, enemy_profile: dict | None = None,
    ) -> bool:
        """Freeze actual profiles keyed by unit ID. Identical retries return False."""
        with self._connect() as db:
            return self._save_snapshot(db, snapshot_id, scope, profiles, enemy_profile)

    def _save_snapshot(self, db, snapshot_id, scope, profiles, enemy_profile):
        snapshot_id = _identifier(snapshot_id)
        normalized = {_identifier(unit): profile for unit, profile in profiles.items()}
        if len(normalized) != len(profiles) or any(not isinstance(p, dict) for p in normalized.values()):
            raise ValueError("profiles must map distinct unit IDs to profile objects")
        enemy = None if scope.kind == "normal" or enemy_profile is None else _json(enemy_profile)
        payload = (scope.key(), _json(normalized), enemy)
        inserted = db.execute(
            "INSERT INTO snapshots (id, scope, profiles, enemy_profile, mastery_baseline) VALUES (?, ?, ?, ?, 2) ON CONFLICT(id) DO NOTHING",
            (snapshot_id, *payload),
        ).rowcount
        if not inserted:
            stored = db.execute(
                "SELECT scope, profiles, enemy_profile FROM snapshots WHERE id=?", (snapshot_id,),
            ).fetchone()
            if stored != payload:
                raise ValueError(f"snapshot {snapshot_id!r} already has different data")
        return bool(inserted)

    def get_snapshot(self, snapshot_id: str) -> dict | None:
        """Read a detached copy of a frozen snapshot."""
        with self._connect() as db:
            row = db.execute(
                "SELECT scope, profiles, enemy_profile FROM snapshots WHERE id=?",
                (_identifier(snapshot_id),),
            ).fetchone()
        if row is None:
            return None
        return {"scope": Scope(*json.loads(row[0])), "profiles": json.loads(row[1]),
                "enemy_profile": json.loads(row[2]) if row[2] is not None else None}

    def upsert_attempt(self, attempt_id: str, snapshot_id: str, result: str) -> None:
        """Set or update the result. An existing attempt retains its original snapshot."""
        with self._connect() as db:
            self._upsert_attempt(db, attempt_id, snapshot_id, result)

    def _upsert_attempt(self, db, attempt_id, snapshot_id, result):
        attempt_id, snapshot_id, result = map(_identifier, (attempt_id, snapshot_id, result))
        changed = db.execute("""
            INSERT INTO attempts VALUES (?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET result=CASE
                WHEN excluded.result IN ('pending', 'unknown')
                     AND attempts.result NOT IN ('pending', 'unknown') THEN attempts.result
                ELSE excluded.result END
            WHERE attempts.snapshot_id=excluded.snapshot_id
        """, (attempt_id, snapshot_id, result)).rowcount
        if not changed:
            raise ValueError(f"attempt {attempt_id!r} already has a different snapshot")

    def record_attempt(
        self, attempt_id: str, scope: Scope, profiles: dict[str | int, dict],
        result: str, *, enemy_profile: dict | None = None,
        observed: TagValues | None = None, expected: TagValues | None = None,
        attribution: Attribution | None = None,
        protection: Mapping[str | int, bool] | None = None,
        early_deaths: Mapping[str, Mapping[str, Any]] | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> None:
        """Freeze profiles and store the result and optional evidence atomically.

        Legacy protection flags store an untyped count. Early deaths require
        a verified full HP roster and suppress damage-share learning for that attempt.
        Metadata merges by field; absent and None values preserve earlier data.
        """
        if not (observed is expected is attribution is None) and (
            observed is None or expected is None or attribution is None
        ):
            raise ValueError("supply observed, expected and attribution together")
        with self._connect() as db:
            self._save_snapshot(db, attempt_id, scope, profiles, enemy_profile)
            self._upsert_attempt(db, attempt_id, attempt_id, result)
            attempt_id = _identifier(attempt_id)
            self._merge_metadata(db, attempt_id, metadata)
            if early_deaths is not None:
                self._record_early_deaths(db, attempt_id, early_deaths)
            if observed is not None and expected is not None and attribution is not None:
                self._enrich_attempt(db, attempt_id, observed, expected, attribution)
            if protection:
                stored_profiles = self._attempt_profiles(db, attempt_id)
                for unit_id, confirmed in protection.items():
                    subject = _identifier(unit_id)
                    if subject not in stored_profiles or not isinstance(confirmed, bool):
                        raise ValueError("protection requires a snapshot unit and a boolean observation")
                    if confirmed:
                        db.execute("""
                            INSERT INTO protection_observations VALUES (?, ?)
                            ON CONFLICT(attempt_id, subject) DO NOTHING
                        """, (attempt_id, subject))
            if scope.kind in ("boss", "extreme") and scope.enemy:
                self._compare_composition(db, scope, attempt_id)

    def _record_early_deaths(self, db, attempt_id, observations):
        profiles = self._attempt_profiles(db, attempt_id)
        metadata = self._metadata(db, attempt_id)
        size = metadata.get("team_size")
        if (metadata.get("hp_team_verified") is not True or type(size) is not int
                or size != len(profiles) or not 2 <= size <= 5 or not all(profiles.values())):
            raise ValueError("early deaths require a verified complete combat team")
        previous = {name for (name,) in db.execute(
            "SELECT subject FROM early_death_observations WHERE attempt_id=?", (attempt_id,))}
        current = {_identifier(unit_id) for unit_id in observations}
        if previous != current:
            # Inferred shares from the old cohort have different denominators.
            db.execute("""DELETE FROM evidence WHERE attempt_id=? AND tag IN ('d1', 'd3')
                          AND id LIKE 'inferred:%'""", (attempt_id,))
        for name in previous - current:
            db.execute("DELETE FROM early_death_observations WHERE attempt_id=? AND subject=?", (attempt_id, name))
            db.execute("DELETE FROM protection_observations WHERE attempt_id=? AND subject=?", (attempt_id, name))
        for unit_id, value in observations.items():
            name = _identifier(unit_id)
            rank, second = value.get("rank"), value.get("second")
            if (name not in profiles or type(rank) is not int or not 1 <= rank <= size
                    or type(second) is not int or not 1 <= second <= 15):
                raise ValueError("invalid early death subject, rank or game second")
            position = "front" if rank == 1 else "back" if rank == size else "middle"
            hit_type = value.get("hit_type")
            if hit_type not in (None, "phys", "magic", "mixed"):
                raise ValueError("invalid early death hit type")
            db.execute("""
                INSERT INTO early_death_observations VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(attempt_id, subject) DO UPDATE SET rank=excluded.rank,
                    position=excluded.position, second=excluded.second, hit_type=excluded.hit_type
            """, (attempt_id, name, rank, position, second, hit_type))
            db.execute("""
                INSERT INTO protection_observations VALUES (?, ?)
                ON CONFLICT(attempt_id, subject) DO NOTHING
            """, (attempt_id, name))
        saved = {
            name: {"rank": rank, "second": second, "hit_type": hit_type}
            for name, rank, second, hit_type in db.execute("""
                SELECT subject, rank, second, hit_type FROM early_death_observations WHERE attempt_id=?
            """, (attempt_id,))
        }
        self._merge_metadata(db, attempt_id, {"early_deaths": saved})

    def scope_early_deaths(self, scope: Scope) -> list[dict]:
        """Read verified opening deaths in this exact team scope."""
        with self._connect() as db:
            rows = db.execute("""
                SELECT e.subject, e.rank, e.position, e.second, e.hit_type, a.result
                FROM snapshots s JOIN attempts a ON a.snapshot_id=s.id
                JOIN early_death_observations e ON e.attempt_id=a.id
                WHERE s.scope=? AND a.result IN ('win', 'lose')
                ORDER BY a.rowid DESC, e.rank
            """, (scope.key(),))
            return [dict(name=name, rank=rank, position=position, second=second,
                         hit_type=hit_type, result=result)
                    for name, rank, position, second, hit_type, result in rows]

    def _compare_composition(self, db, scope, attempt_id):
        current = db.execute("""
            SELECT a.rowid, a.result, s.profiles, m.payload
            FROM attempts a JOIN snapshots s ON s.id=a.snapshot_id
            JOIN attempt_metadata m ON m.attempt_id=a.id WHERE a.id=? AND s.mastery_baseline=2
        """, (attempt_id,)).fetchone()
        if current is None:
            return
        order, result, profiles, metadata = current
        roster = _composition(profiles, metadata, result)
        if roster is None:
            return
        context, team, scores, cause = roster
        candidates = []
        for rank, other_id, outcome, other_profiles, other_metadata in db.execute("""
            SELECT a.rowid, a.id, a.result, s.profiles, m.payload
            FROM snapshots s JOIN attempts a ON a.snapshot_id=s.id
            JOIN attempt_metadata m ON m.attempt_id=a.id
            WHERE s.scope=? AND s.mastery_baseline=2 AND a.result=? AND a.id<>?
        """, (scope.key(), "lose" if result == "win" else "win", attempt_id)):
            other = _composition(other_profiles, other_metadata, outcome)
            if other is None:
                continue
            other_context, other_team, other_scores, other_cause = other
            swaps = len(team - other_team)
            if context == other_context and len(team) == len(other_team) and 1 <= swaps <= 2:
                candidates.append((swaps, abs(order - rank), -rank, other_id, other_team, other_scores, other_cause))
        if not candidates:
            return
        _, _, _, other_id, other_team, other_scores, other_cause = min(candidates)
        current_team = (attempt_id, team, scores)
        previous_team = (other_id, other_team, other_scores)
        if result == "win":
            (win_id, win_team, win_scores), (loss_id, loss_team, loss_scores) = current_team, previous_team
            loss_cause = other_cause
        else:
            (win_id, win_team, win_scores), (loss_id, loss_team, loss_scores) = previous_team, current_team
            loss_cause = cause
        shared = win_scores.keys() & loss_scores.keys()
        if loss_cause in SURVIVAL_LOSSES:
            shared &= PROTECTION_TAGS | FRONT_SURVIVAL_TAGS
        else:
            shared -= FRONT_SURVIVAL_TAGS
        gains = {
            tag: 1.0 - loss_scores[tag] / win_scores[tag] for tag in shared
            if win_scores[tag] > loss_scores[tag] and win_scores[tag] >= loss_scores[tag] * 1.05
        }
        if not gains:
            return
        scale = TEAM_STEP / max(1.0, sum(gains.values()))
        factors = {tag: 1.0 + scale * gain for tag, gain in gains.items()}
        db.execute("""
            INSERT INTO composition_contrasts VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(scope, conditions, winner_team, loser_team) DO NOTHING
        """, (scope.key(), context, _json(sorted(win_team)), _json(sorted(loss_team)),
              win_id, loss_id, _json(factors)))

    def composition_evidence(self, scope: Scope) -> list[dict]:
        """Return unique historical lineup contrasts for team selection."""
        with self._connect() as db:
            return [
                {"winner_id": winner, "loser_id": loser, "conditions": json.loads(context),
                 "weights": json.loads(evidence)}
                for winner, loser, context, evidence in db.execute("""
                    SELECT c.winner_id, c.loser_id, c.conditions, c.evidence
                    FROM composition_contrasts c JOIN attempts w ON w.id=c.winner_id
                    JOIN attempts l ON l.id=c.loser_id
                    JOIN snapshots ws ON ws.id=w.snapshot_id AND ws.mastery_baseline=2
                    JOIN snapshots ls ON ls.id=l.snapshot_id AND ls.mastery_baseline=2
                    WHERE c.scope=? AND w.result='win' AND l.result='lose' ORDER BY c.rowid DESC
                """, (scope.key(),))
            ]

    def composition_confidence(self, scope: Scope, attempt_id: str) -> str | None:
        """A verified winning roster has one outcome before any matched contrast."""
        if scope.kind not in ("boss", "extreme") or not scope.enemy:
            return None
        with self._connect() as db:
            row = db.execute("""
                SELECT s.profiles, m.payload FROM attempts a
                JOIN snapshots s ON s.id=a.snapshot_id JOIN attempt_metadata m ON m.attempt_id=a.id
                WHERE a.id=? AND s.scope=? AND a.result='win'
            """, (_identifier(attempt_id), scope.key())).fetchone()
        if row and _composition(*row, "win") is not None:
            return "observed_win"
        return None

    def scope_protection(self, scope: Scope) -> dict[str, int]:
        """Return confirmed opening-death attempt counts for this exact scope."""
        with self._connect() as db:
            return dict(db.execute("""
                SELECT p.subject, COUNT(*)
                FROM snapshots s
                JOIN attempts a ON a.snapshot_id=s.id
                JOIN protection_observations p ON p.attempt_id=a.id
                WHERE s.scope=?
                GROUP BY p.subject
            """, (scope.key(),)))

    def get_attempt(self, attempt_id: str) -> dict | None:
        attempt_id = _identifier(attempt_id)
        with self._connect() as db:
            row = db.execute(
                """SELECT a.snapshot_id, a.result, m.payload FROM attempts a
                   LEFT JOIN attempt_metadata m ON m.attempt_id=a.id WHERE a.id=?""",
                (attempt_id,),
            ).fetchone()
        if row is None:
            return None
        return {"snapshot_id": row[0], "result": row[1], "metadata": json.loads(row[2]) if row[2] else {}}

    def scope_attempts(self, scope: Scope, *, limit: int = 20) -> list[dict]:
        """Read recent actual rosters, outcomes and conditions for this scope."""
        if type(limit) is not int or limit < 1:
            raise ValueError("limit must be a positive integer")
        with self._connect() as db:
            rows = db.execute("""
                SELECT a.id, a.snapshot_id, a.result, m.payload, s.profiles, s.enemy_profile
                FROM snapshots s
                JOIN attempts a ON a.snapshot_id=s.id
                LEFT JOIN attempt_metadata m ON m.attempt_id=a.id
                WHERE s.scope=?
                ORDER BY a.rowid DESC LIMIT ?
            """, (scope.key(), limit))
            return [
                {"attempt_id": attempt_id, "snapshot_id": snapshot_id, "result": result,
                 "metadata": json.loads(metadata) if metadata else {}, "profiles": json.loads(profiles),
                 "enemy_profile": json.loads(enemy) if enemy is not None else None}
                for attempt_id, snapshot_id, result, metadata, profiles, enemy in rows
            ]

    def _metadata(self, db, attempt_id):
        row = db.execute("SELECT payload FROM attempt_metadata WHERE attempt_id=?", (attempt_id,)).fetchone()
        return json.loads(row[0]) if row else {}

    def clear_speed(self, scope, area, series, lineup=None):
        """Compare repeated actual wins against matched opposition and series bonuses."""
        if (scope is None or scope.kind not in ("normal", "extreme", "boss") or not area
                or (scope.kind == "boss" and area != 3)):
            return {}
        if scope.kind == "normal" and not lineup:
            return {}
        samples, losses = {}, set()
        for row in self.scope_attempts(scope, limit=120):
            meta, profiles = row["metadata"], row["profiles"]
            conditions = meta.get("conditions") or {}
            if (conditions.get("area") != area or conditions.get("series") != series
                    or conditions.get("attempt") != 0 or meta.get("same_team") is False
                    or not profiles or len(profiles) != meta.get("team_size")):
                continue
            if scope.kind == "normal":
                other = conditions.get("road_lineup")
                if not other or len(other) != len(lineup):
                    continue
                if (int(other, 16) ^ int(lineup, 16)).bit_count() > 12:
                    continue
            team = tuple(sorted((name, bool(p.get("unlisted"))) for name, p in profiles.items()))
            if row["result"] == "lose":
                losses.add(team)
            seconds = meta.get("game_seconds")
            if row["result"] == "win" and type(seconds) in (int, float) and 0 < seconds <= 90:
                samples.setdefault(team, []).append(seconds)
        times = {team: median(values) for team, values in samples.items()
                 if len(values) >= 2 and team not in losses}
        bonuses = {}
        for size in {len(team) for team in times}:
            group = {team: sec for team, sec in times.items() if len(team) == size}
            reference = median(group.values())
            for team, sec in group.items():
                if reference - sec >= 2:
                    key = "|".join(("?" if loan else "") + name for name, loan in team)
                    bonuses[key] = min(8.0, reference - sec)
        return bonuses

    def _merge_metadata(self, db, attempt_id, metadata):
        if not metadata:
            return
        fields = {key: value for key, value in metadata.items()
                  if key in METADATA_FIELDS and value is not None}
        if fields:
            updated = {**self._metadata(db, attempt_id), **fields}
            db.execute("""
                INSERT INTO attempt_metadata VALUES (?, ?)
                ON CONFLICT(attempt_id) DO UPDATE SET payload=excluded.payload
            """, (attempt_id, _json(updated)))

    def _team_attributable(self, db, attempt_id, profiles):
        metadata = self._metadata(db, attempt_id)
        size = metadata.get("team_size")
        return (metadata.get("same_team") is True and type(size) is int
                and size == len(profiles) and size >= 2 and all(profiles.values()))

    def record_evidence(
        self, evidence_id: str, attempt_id: str, tag: str, ratio: float,
        *, unit_id: str | int | None = None, attributable: bool = False,
    ) -> bool:
        """Store one observation per attempt, tag and subject.

        Set attributable=True only when the evidence isolates this tag and
        subject. With no unit_id, the evidence targets the scoped team tag.
        """
        evidence_id, attempt_id, tag = map(_identifier, (evidence_id, attempt_id, tag))
        subject = "" if unit_id is None else _identifier(unit_id)
        if not isinstance(attributable, bool):
            raise ValueError("attributable must be a bool")
        if isinstance(ratio, bool) or not math.isfinite(ratio) or ratio < 0:
            raise ValueError("ratio must be finite and nonnegative")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            profiles = self._attempt_profiles(db, attempt_id)
            if subject and subject not in profiles:
                raise ValueError(f"unit {subject!r} is absent from the actual snapshot")
            if not subject and attributable and not self._team_attributable(db, attempt_id, profiles):
                return False
            return self._add_evidence(db, evidence_id, attempt_id, tag, subject, ratio, attributable)

    def _attempt_profiles(self, db, attempt_id):
        row = db.execute("""
            SELECT s.profiles FROM attempts a JOIN snapshots s ON s.id=a.snapshot_id
            WHERE a.id=?
        """, (attempt_id,)).fetchone()
        if row is None:
            raise ValueError(f"unknown attempt {attempt_id!r}")
        return json.loads(row[0])

    def _add_evidence(self, db, evidence_id, attempt_id, tag, subject, ratio, attributable):
        payload = (attempt_id, tag, subject, float(ratio), int(attributable))
        stored = db.execute("""
            SELECT attempt_id, tag, subject, ratio, attributable FROM evidence
            WHERE id=? OR (attempt_id=? AND tag=? AND subject=?)
        """, (evidence_id, attempt_id, tag, subject)).fetchall()
        if stored:
            if any(item != payload for item in stored):
                raise ValueError("evidence ID or attempt/tag/subject already has different data")
            return False
        db.execute("INSERT INTO evidence VALUES (?, ?, ?, ?, ?, ?)", (evidence_id, *payload))
        return True

    def enrich_attempt(
        self, attempt_id: str, *,
        observed: TagValues, expected: TagValues, attribution: Attribution,
        metadata: Mapping[str, Any] | None = None,
    ) -> int:
        """Infer observed/expected for allowed subjects/tags with usable values.

        None denotes the scoped team. Missing/nonfinite values and nonpositive
        expectations provide no evidence. Repeated evidence is a no-op and
        conflicting evidence rolls back the entire enrichment.
        """
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            attempt_id = _identifier(attempt_id)
            self._attempt_profiles(db, attempt_id)
            self._merge_metadata(db, attempt_id, metadata)
            return self._enrich_attempt(db, attempt_id, observed, expected, attribution)

    def _enrich_attempt(self, db, attempt_id, observed, expected, attribution):
        observed = _by_subject(observed)
        expected = _by_subject(expected)
        allowed = _by_subject(attribution)
        inserted = 0
        profiles = self._attempt_profiles(db, attempt_id)
        for subject, tags in allowed.items():
            if not subject and not self._team_attributable(db, attempt_id, profiles):
                continue
            if subject and subject not in profiles:
                raise ValueError(f"unit {subject!r} is absent from the actual snapshot")
            if isinstance(tags, str):
                raise ValueError("attribution tags must be a collection of tag names")
            for tag in sorted({_identifier(tag) for tag in tags}):
                actual = observed.get(subject, {}).get(tag)
                baseline = expected.get(subject, {}).get(tag)
                if not _usable(actual) or not _usable(baseline) or baseline == 0:
                    continue
                ratio = actual / baseline
                if math.isfinite(ratio):
                    evidence_id = "inferred:" + _json([attempt_id, subject, tag])
                    inserted += self._add_evidence(db, evidence_id, attempt_id, tag, subject, ratio, True)
        return inserted

    def correction(self, scope: Scope, tag: str, *, unit_id: str | int | None = None) -> float:
        subject = None if unit_id is None else _identifier(unit_id)
        return self.scope_weights(scope).get(subject, {}).get(_identifier(tag), 1.0)

    def scope_weights(self, scope: Scope) -> dict[str | None, dict[str, float]]:
        """Move toward each observed baseline ratio by at most one bounded step."""
        weights: dict[str | None, dict[str, float]] = {}
        with self._connect() as db:
            ratios = db.execute("""
                SELECT e.subject, e.tag, e.ratio FROM snapshots s
                JOIN attempts a ON a.snapshot_id=s.id
                JOIN evidence e ON e.attempt_id=a.id
                LEFT JOIN attempt_metadata m ON m.attempt_id=a.id
                WHERE s.scope=? AND (s.mastery_baseline=2 OR
                      (s.mastery_baseline=1 AND e.tag NOT IN ('d1', 'd3', 'short_d3')))
                  AND e.attributable=1
                  AND (e.tag NOT IN ('d1', 'd3') OR NOT EXISTS (
                    SELECT 1 FROM early_death_observations p WHERE p.attempt_id=a.id
                    AND (p.subject=e.subject OR e.subject='' OR e.id NOT LIKE 'inferred:%'
                         OR COALESCE(json_extract(m.payload, '$.damage_survivor_conditioned'), 0) != 1)
                  ))
                ORDER BY e.rowid
            """, (scope.key(),))
            for subject, tag, ratio in ratios:
                tags = weights.setdefault(subject or None, {})
                step = PERSONAL_STEP if subject else TEAM_STEP
                previous = tags.get(tag, 1.0)
                target = min(MAX_CORRECTION, max(MIN_CORRECTION, ratio))
                tags[tag] = min(previous * (1.0 + step), max(previous * (1.0 - step), target))
        contrasts = self.composition_evidence(scope)
        if contrasts:
            # Average the bounded team signals, including neutral values when
            # a tag did not change. Repeated identical matchups never add rows.
            gains: dict[str, float] = {}
            for contrast in contrasts:
                for tag, factor in contrast["weights"].items():
                    gains[tag] = gains.get(tag, 0.0) + (factor - 1.0)
            team = weights.setdefault(None, {})
            for tag, gain in gains.items():
                team[tag] = min(MAX_CORRECTION, team.get(tag, 1.0) * (1.0 + gain / len(contrasts)))
        return weights


def _by_subject(values):
    normalized = {"" if key is None else _identifier(key): value for key, value in values.items()}
    if len(normalized) != len(values):
        raise ValueError("duplicate subject IDs")
    return normalized


def _usable(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def _composition(profiles_json, metadata_json, outcome):
    profiles = json.loads(profiles_json)
    metadata = json.loads(metadata_json)
    conditions = metadata.get("conditions")
    if not isinstance(conditions, dict):
        return None
    size = metadata.get("team_size")
    area, series, targets = (conditions.get(key) for key in ("area", "series", "targets"))
    cause = metadata.get("cause")
    if (type(size) is not int or size != len(profiles) or size < 2 or not all(profiles.values())
            or area is None or not isinstance(series, dict) or targets not in (None, "single", "multi")
            or metadata.get("same_team") is False
            or (outcome == "lose" and cause not in SURVIVAL_LOSSES | {"timeout"})):
        return None
    damage = "d3" if targets == "multi" else "d1"
    tags = SUPPORT_TAGS | {damage}
    if metadata.get("early_deaths"):
        tags -= {damage}
    vector = {}
    for tag in tags:
        scores = [(p.get("scores") or {}).get(tag) for p in profiles.values()]
        if all(_usable(score) and score <= 100 for score in scores):
            if tag == damage:
                vector[tag] = sum(scores)
            else:
                # Match the selection scoring's diminishing duplicate coverage.
                vector[tag] = sum(score * 0.5**rank for rank, score in enumerate(sorted(scores, reverse=True)))
    # Only the actual foremost member's personal survival protects that slot.
    # A tied or incomplete formation cannot identify a unique recipient.
    members = list(profiles.values())
    if all(_usable(p.get("pos")) for p in members):
        first = min(p["pos"] for p in members)
        front = [p for p in members if p["pos"] == first]
        if len(front) == 1:
            scores = front[0].get("scores") or {}
            resistance = {"phys": "ptank", "magic": "mtank"}.get(conditions.get("hit_type"))
            for tag in ("selfheal", resistance):
                if tag and _usable(scores.get(tag)) and scores[tag] <= 100:
                    vector[tag] = scores[tag]
    return _json([area, series, targets, conditions.get("relic_mods"), 2]), set(profiles), vector, cause
