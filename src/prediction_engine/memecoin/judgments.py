"""Storage of recorded model judgments (V2 hook). V1 never calls a model.

A judgment is a pure function of its snapshot and is computed in batch afterwards; replay reads the
stored result, so replays stay deterministic and make no API calls.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime

from pydantic import ConfigDict, Field

from prediction_engine.domain.common import DomainModel
from prediction_engine.storage import Database

from .labels import Label


class Judgment(DomainModel):
    # `model_version` would otherwise collide with pydantic's protected `model_` namespace.
    model_config = ConfigDict(protected_namespaces=())

    snapshot_id: int
    model: str = Field(min_length=1)
    model_version: str = Field(min_length=1)
    state_hash: str = Field(min_length=1)
    questions: dict[str, object]
    answers: dict[str, object]
    latency_ms: int | None = None
    computed_at: datetime


class JudgmentRepository:
    def __init__(self, database: Database):
        self.database = database

    def record(self, judgment: Judgment) -> int:
        cursor = self.database.connection.execute(
            """INSERT INTO meme_judgments(snapshot_id, model, model_version, state_hash, judgment_json, computed_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (judgment.snapshot_id, judgment.model, judgment.model_version, judgment.state_hash,
             judgment.model_dump_json(), judgment.computed_at.astimezone(UTC).isoformat()),
        )
        return int(cursor.lastrowid)

    def for_model(self, model: str, model_version: str) -> list[Judgment]:
        rows = self.database.connection.execute(
            "SELECT judgment_json FROM meme_judgments WHERE model = ? AND model_version = ? ORDER BY judgment_id",
            (model, model_version),
        )
        return [Judgment.model_validate_json(row["judgment_json"]) for row in rows]


def calibration_pairs(
    judgments: Sequence[Judgment], labels_by_snapshot: dict[int, Label], question: str,
    outcome: Callable[[Label], bool | None],
) -> list[tuple[float, int]]:
    """(predicted probability, observed outcome) for every Noul answer with a label; others are skipped."""
    pairs: list[tuple[float, int]] = []
    for judgment in judgments:
        answer = judgment.answers.get(question)
        label = labels_by_snapshot.get(judgment.snapshot_id)
        if not isinstance(answer, dict) or answer.get("type") != "noul" or label is None:
            continue
        observed = outcome(label)
        if observed is None:
            continue
        pairs.append((float(answer["probability"]), 1 if observed else 0))
    return pairs
