"""Handler for ``sase questions '<json>'`` CLI subcommand."""

from __future__ import annotations

import json
import sys
from typing import NoReturn

from sase.agent.pending_handoff_write import PendingHandoffError, handoff_guard


def _validate_questions(questions: list[dict]) -> list[dict]:  # type: ignore[type-arg]
    """Validate questions JSON schema.

    Raises ValueError with a descriptive message on invalid input.
    """
    if not isinstance(questions, list) or len(questions) == 0:
        raise ValueError("questions must be a non-empty list")

    for i, q in enumerate(questions):
        if not isinstance(q, dict):
            raise ValueError(f"question[{i}] must be an object")
        if "question" not in q or not isinstance(q["question"], str):
            raise ValueError(f"question[{i}] must have a 'question' string field")
        if "options" in q:
            if not isinstance(q["options"], list):
                raise ValueError(f"question[{i}].options must be a list")
            for j, opt in enumerate(q["options"]):
                if not isinstance(opt, dict):
                    raise ValueError(f"question[{i}].options[{j}] must be an object")
                if "label" not in opt or not isinstance(opt["label"], str):
                    raise ValueError(
                        f"question[{i}].options[{j}] must have a 'label' string"
                    )
        if "multiSelect" in q and not isinstance(q["multiSelect"], bool):
            raise ValueError(f"question[{i}].multiSelect must be a boolean")

    from sase.core.question_copy_facade import normalize_questions_copy

    return normalize_questions_copy(questions)


def handle_questions_command(
    questions_json: str,
    *,
    forward_category: str | None = None,
) -> NoReturn:
    """Ask the user questions (used by /sase_questions skill).

    1. Guard: verify SASE_AGENT and SASE_ARTIFACTS_DIR env vars
    2. Parse and validate questions JSON
    3. Reserve the handoff slot, validate the declaration state, and stage the
       questions or floor-escalation handoff before returning successfully.
    """
    try:
        artifacts_dir = handoff_guard(command="sase questions")
    except PendingHandoffError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)

    from sase.agent.staged_handoff import (
        StagedHandoffError,
        acquire_staging_reservation,
        release_staging_reservation,
    )

    try:
        reservation_id = acquire_staging_reservation(
            artifacts_dir=artifacts_dir,
            command="sase questions",
        )
    except StagedHandoffError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)

    try:
        _handle_questions_after_guard(
            questions_json,
            artifacts_dir=artifacts_dir,
            reservation_id=reservation_id,
            forward_category=forward_category,
        )
    finally:
        if reservation_id is not None:
            release_staging_reservation(
                reservation_id,
                artifacts_dir=artifacts_dir,
            )


def _handle_questions_after_guard(
    questions_json: str,
    *,
    artifacts_dir: str,
    reservation_id: str,
    forward_category: str | None = None,
) -> NoReturn:
    """Parse, validate, and stage after the one-handoff reservation."""
    try:
        questions = json.loads(questions_json)
    except json.JSONDecodeError as e:
        print(f"Error: Invalid JSON: {e}", file=sys.stderr)
        sys.exit(1)

    try:
        questions = _validate_questions(questions)
    except ValueError as e:
        print(f"Error: Invalid questions schema: {e}", file=sys.stderr)
        sys.exit(1)

    from sase.agent.escalation_stage import StagedBoundary, stage_question_handoff
    from sase.agent.staged_handoff import (
        StagedHandoffError,
        write_staged_handoff,
    )

    boundary: StagedBoundary = stage_question_handoff(
        artifacts_dir=artifacts_dir,
        questions=questions,
        forward_category=forward_category,
    )
    try:
        write_staged_handoff(
            boundary.record,
            artifacts_dir=artifacts_dir,
            command="sase questions",
            reservation_id=reservation_id,
        )
    except StagedHandoffError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)
    if boundary.forward_incident_id:
        from sase.agent.escalation_stage import forward_escalation_incident

        forward_escalation_incident(
            boundary.forward_incident_id,
            category=boundary.forward_category,
        )
    print(boundary.message)
    sys.exit(0)
