"""Host adapters for the core-owned staged-finalizer settlement rule."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any


def finalizer_settlement_refusal(
    staged_record: Mapping[str, Any],
    *,
    artifacts_dir: str,
    run_metadata: Mapping[str, Any],
) -> str | None:
    """Return why core cannot prove finalizer settlement for this staged turn.

    Python gathers host-owned observations such as current repository dirt and
    the authenticated finalizer plan. Rust core owns the acceptance decision.
    """

    root = Path(artifacts_dir)
    from sase.finalizers.plan import authenticate_resolved_finalizer_plan

    try:
        plan = authenticate_resolved_finalizer_plan(str(root))
    except Exception as exc:  # noqa: BLE001 - malformed evidence must hold adoption.
        return f"finalizer plan is unreadable: {exc}"

    project_dir = run_metadata.get("workspace_dir")
    if not isinstance(project_dir, str) or not project_dir:
        return "persisted workspace identity is missing"

    from sase.finalizers.declaration_store import repository_obligation_id
    from sase.llm_provider.commit_finalizer_state import collect_dirty_state

    try:
        dirty_state = collect_dirty_state(project_dir, artifact_root=root)
        dirty_ids = [repository_obligation_id(repo) for repo in dirty_state.repos]
    except Exception as exc:  # noqa: BLE001 - an incomplete host observation holds.
        return f"remaining repository work could not be inspected: {exc}"

    plan_digest = str(getattr(plan, "plan_digest", "") or "")
    plan_entries: list[dict[str, str]] = [
        {
            "instance_id": str(getattr(entry, "instance_id", "") or ""),
            "provider_ref": str(getattr(entry, "provider_ref", "") or ""),
        }
        for entry in getattr(plan, "entries", ())
    ]
    plan_payload: dict[str, Any] = {
        "plan_digest": plan_digest,
        "entries": plan_entries,
    }

    context_payload = _read_persisted_context(root, plan_digest)
    has_persisted_context = context_payload is not None
    if context_payload is None and plan_payload["entries"]:
        return "finalizer context is missing its persisted context"
    if context_payload is None:
        context_payload = {}

    from sase.finalizers.declaration import FINAL_SUBMISSION_FILENAME

    has_submission = (root / FINAL_SUBMISSION_FILENAME).is_file()
    if dirty_ids and not has_submission and not has_persisted_context:
        return "remaining repository work has no accepted final declaration"

    current_context: object | None = None
    if dirty_ids:
        from sase.finalizers.declaration import load_latest_finalizer_context

        try:
            current_context = load_latest_finalizer_context(root)
        except Exception as exc:  # noqa: BLE001 - malformed context holds adoption.
            return f"finalizer context is unreadable: {exc}"
        _merge_typed_context(context_payload, current_context)

    from sase.finalizers.declaration import (
        final_submission_is_current,
        load_latest_finalizer_submission,
    )

    submission: Mapping[str, Any] | None = None
    submission_current = False
    if has_submission:
        try:
            submission = load_latest_finalizer_submission(root)
        except Exception as exc:  # noqa: BLE001 - unreadable declarations hold.
            return f"accepted final declaration is unreadable: {exc}"
        submission_current = final_submission_is_current(artifacts_dir=str(root))

    request = {
        "staged_record": dict(staged_record),
        "artifacts_dir": str(root),
        "run_metadata": dict(run_metadata),
        "plan": plan_payload,
        "dirty_repository_ids": dirty_ids,
        "context": context_payload if context_payload else None,
        "has_submission": has_submission,
        "submission": dict(submission) if submission is not None else None,
        "submission_current": submission_current,
    }
    from sase.core.rust import require_rust_binding

    try:
        evaluate = require_rust_binding("staged_finalizer_settlement_refusal")
        refusal = evaluate(request)
    except Exception as exc:  # noqa: BLE001 - Rust/API skew must hold adoption.
        return f"core finalizer settlement check is unavailable: {exc}"
    return refusal if isinstance(refusal, str) and refusal else None


def _read_persisted_context(root: Path, plan_digest: str) -> dict[str, Any] | None:
    context_path = root / "final_context.json"
    if not context_path.is_file():
        return None
    try:
        payload = json.loads(context_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    context = payload.get("context") if isinstance(payload, Mapping) else None
    if not isinstance(context, Mapping):
        return None
    result = dict(context)
    result["_expected_plan_digest"] = plan_digest
    return result


def _merge_typed_context(payload: dict[str, Any], context: object) -> None:
    obligations = []
    for obligation in getattr(context, "obligations", ()):
        obligations.append(
            {
                "kind": getattr(obligation, "kind", ""),
                "obligation_id": getattr(obligation, "obligation_id", ""),
                "digest": getattr(obligation, "digest", "") or "",
            }
        )
    payload["obligations"] = obligations
    handoff = getattr(context, "handoff", None)
    if handoff is not None:
        payload["handoff"] = {
            key: getattr(handoff, key, None)
            for key in (
                "kind",
                "staged_ref",
                "successor_workspace",
                "carry_allowed",
                "prepared_intent_ref",
            )
        }


__all__ = ["finalizer_settlement_refusal"]
