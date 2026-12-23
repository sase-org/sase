"""Wire encoding and decoding for a bead return record.

``return`` crosses the same surfaces ``snooze`` does: Rust outcome dicts
read by :mod:`sase.core.bead_wire` and the JSON column of ``sase bead show
--format json``. Key order and omitted-when-absent optional keys mirror
``BeadReturnWire`` in sase-core (wire key ``return``). Schema version 1.
"""

from __future__ import annotations

from typing import Any

from sase.bead.model import (
    BEAD_RETURN_WIRE_SCHEMA_VERSION,
    BeadReturn,
    ReturnOutcome,
)

BEAD_RETURN_FACTS_SCHEMA_VERSION = 1


def return_from_dict(value: object) -> BeadReturn | None:
    """Decode a return record, tolerating absence and unusable payloads.

    A payload that is not a mapping decodes to ``None`` rather than raising:
    every caller here is reading persisted state, and a bead that cannot be
    listed at all is worse than one whose return is unreadable.
    """
    if not isinstance(value, dict):
        return None
    outcome_raw = str(value.get("outcome", "done"))
    try:
        outcome = ReturnOutcome(outcome_raw)
    except ValueError:
        return None
    evidence = tuple(
        str(reference)
        for reference in value.get("evidence") or []
        if reference is not None
    )
    no_evidence = value.get("no_evidence")
    answer_digest = value.get("answer_digest")
    run = value.get("run")
    schema_version = value.get("schema_version", BEAD_RETURN_WIRE_SCHEMA_VERSION)
    try:
        schema = int(schema_version)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        schema = BEAD_RETURN_WIRE_SCHEMA_VERSION
    return BeadReturn(
        schema_version=schema,
        outcome=outcome,
        summary="" if value.get("summary") is None else str(value["summary"]),
        verify="" if value.get("verify") is None else str(value["verify"]),
        evidence=evidence,
        no_evidence=None if no_evidence is None else str(no_evidence),
        answer_digest=None if answer_digest is None else str(answer_digest),
        recorded_by=(
            "" if value.get("recorded_by") is None else str(value["recorded_by"])
        ),
        recorded_at=(
            "" if value.get("recorded_at") is None else str(value["recorded_at"])
        ),
        run=None if run is None else str(run),
    )


def return_to_wire_dict(record: BeadReturn) -> dict[str, Any]:
    """Encode a return record with the core wire's sparse optional keys."""
    payload: dict[str, Any] = {
        "schema_version": record.schema_version,
        "outcome": record.outcome.value,
        "summary": record.summary,
        "verify": record.verify,
    }
    if record.evidence:
        payload["evidence"] = list(record.evidence)
    if record.no_evidence is not None:
        payload["no_evidence"] = record.no_evidence
    if record.answer_digest is not None:
        payload["answer_digest"] = record.answer_digest
    payload["recorded_by"] = record.recorded_by
    payload["recorded_at"] = record.recorded_at
    if record.run is not None:
        payload["run"] = record.run
    return payload


__all__ = [
    "return_from_dict",
    "return_to_wire_dict",
]
