"""Turn-bound finalizer declaration context and submission coordination.

Context publication and submission acceptance share one lock order so a
successful ``sase final submit`` cannot land against an already stale
context:

1. the in-process declaration mutex (threads in one interpreter)
2. ``final_declaration.lock`` flock (separate processes)

Both ``publish_final_context`` and ``submit_final_manifest`` take that
pair for the whole critical section. Submit re-reads the on-disk context
immediately before accepting so a lost race still fails closed.

This module remains the public facade. Manifest mechanics and recovery-turn
orchestration live in focused sibling modules.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
import os
from pathlib import Path
import secrets
from typing import Any, NamedTuple

from sase.core.finalizer_facade import (
    validate_finalizer_submission,
)
from sase.core.finalizer_wire import FinalizerPlanWire, finalizer_wire_to_json_dict
from sase.finalizers._declaration_context import (
    FinalContextPublication,
    LiveFinalizerContext,
    build_live_context,
)
from sase.finalizers._declaration_carry import synthesize_carry_declaration
from sase.finalizers.declaration_format import format_context_pretty
from sase.finalizers.declaration_deferrals import adjudicate_commit_deferrals
from sase.finalizers.declaration_manifest import (
    FINAL_CONTEXT_FILENAME,
    FINAL_SUBMISSION_ATTEMPTS_FILENAME,
    FINAL_SUBMISSION_FILENAME,
    append_attempt_record_locked,
    context_requires_submission,
    load_latest_finalizer_context,
    load_latest_finalizer_submission,
    normalize_submission_envelope,
    now_iso,
    read_final_manifest_from_path as read_manifest_file,
    safe_value_digest,
    validate_provider_payloads,
)
from sase.finalizers.declaration_recovery import (
    FINAL_DECLARATION_RECOVERY_EVIDENCE_FILENAME,
    FINAL_DECLARATION_RECOVERY_PROMPT_FILENAME,
    FINAL_DECLARATION_RECOVERY_RESPONSE_FILENAME,
    ensure_final_declaration_or_recover,
)
from sase.finalizers.declaration_store import (
    FINAL_CONTEXT_HOST_FILENAME,
    FINAL_DECLARATION_LOCK_FILENAME,
    FINAL_SUBMISSION_HOST_FILENAME,
    FinalizerDeclarationError,
    HostRepositoryRecord,
    accepted_context_from_submission,
    acquire_declaration_locks,
    load_accepted_host_repositories,
    read_host_repository_file,
    repository_obligation_id,
    repository_state_digest,
    write_host_repository_file,
    write_json_atomic,
)
from sase.finalizers.plan import (
    FinalizerPlanIntegrityError,
    authenticate_resolved_finalizer_plan,
)
from sase.telemetry.metrics import FINALIZER_SELECTED

SASE_FINAL_TURN_NONCE_ENV = "SASE_FINAL_TURN_NONCE"


def _declaration_sync_hook(_point: str) -> None:
    """Deterministic interleaving seam; production is a no-op."""


def _host_repository_record_set(
    records: tuple[HostRepositoryRecord, ...],
) -> frozenset[tuple[str, str, str, str]]:
    # `head` is intentionally excluded: a foreign commit landing on a shared
    # store between context and submit must not make the declaration stale.
    return frozenset(
        (record.obligation_id, record.kind, record.name, record.path)
        for record in records
    )


def _record_selected_metrics(payload: Mapping[str, Any]) -> None:
    selected = payload.get("selected_instances")
    if not isinstance(selected, list):
        return
    for item in selected:
        if not isinstance(item, Mapping):
            continue
        instance_id = item.get("instance_id")
        provider_ref = item.get("provider_ref")
        trigger = item.get("trigger")
        if not (
            isinstance(instance_id, str)
            and isinstance(provider_ref, str)
            and isinstance(trigger, str)
        ):
            continue
        FINALIZER_SELECTED.labels(
            provider=provider_ref,
            instance=instance_id,
            trigger=trigger,
        ).inc()


def _record_attempt_best_effort(
    *,
    code: str,
    message: str,
    content_digest: str,
) -> None:
    """Record a rejected attempt without masking the original input error."""

    try:
        root = require_artifacts_dir(None, "sase final submit")
        with hold_finalizer_declaration_lock(root):
            append_attempt_record_locked(
                root,
                accepted=False,
                code=code,
                message=message,
                content_digest=content_digest,
            )
    except Exception:
        return


def _verdict_provenance(envelope: Mapping[str, Any]) -> Any:
    """Record receipt provenance for an accepted declaration, nonblocking.

    Host completion threads eligibility evidence through its own receipt;
    ordinary ``sase final submit`` carries no covering receipt and records
    ``unverified`` instead of refusing the submission.
    """

    evidence = envelope.get("verdict_receipt")
    if isinstance(evidence, Mapping) and evidence.get("receipt_id"):
        return dict(evidence)
    return "unverified"


def _with_no_submission_guidance(
    exc: FinalizerDeclarationError,
    context: Any,
    envelope: Mapping[str, Any],
) -> FinalizerDeclarationError:
    """Append omission guidance when the context needs no submission.

    Decided from context and envelope structure, never by matching the
    Rust error text: when the context requires no submission and the
    envelope carried payloads, the agent tried to declare where omission
    was correct.
    """

    try:
        if context is None or not isinstance(envelope, Mapping):
            return exc
        payloads = envelope.get("payloads")
        if not isinstance(payloads, list) or not payloads:
            return exc
        if context_requires_submission(context):
            return exc
        from sase.finalizers.declaration_context_evidence import (
            omitted_submission_guidance,
        )

        guidance = omitted_submission_guidance(context)
        message = str(exc).rstrip()
        if "End the turn now" not in message:
            message = f"{message.rstrip('.')}. {guidance}. End the turn now."
        return FinalizerDeclarationError(message, code=exc.code)
    except Exception:
        return exc


@contextmanager
def hold_finalizer_declaration_lock(root: Path) -> Iterator[None]:
    """Hold the documented declaration lock order for *root*."""

    _declaration_sync_hook("before_declaration_lock")
    with acquire_declaration_locks(root):
        _declaration_sync_hook("holding_declaration_lock")
        yield


def mint_finalizer_turn_nonce() -> str:
    """Mint and publish a nonce for the active provider turn."""

    nonce = secrets.token_urlsafe(32)
    os.environ[SASE_FINAL_TURN_NONCE_ENV] = nonce
    return nonce


def publish_final_context(
    *,
    artifacts_dir: str | None = None,
) -> FinalContextPublication:
    """Recompute, validate, and atomically publish the current finalizer context."""

    root = require_artifacts_dir(artifacts_dir, "sase final context")
    with hold_finalizer_declaration_lock(root):
        live: LiveFinalizerContext = build_live_context(
            root, command="sase final context"
        )
        _record_selected_metrics(live.payload)
        _declaration_sync_hook("before_context_write")
        path = root / FINAL_CONTEXT_FILENAME
        write_json_atomic(path, live.payload)
        write_host_repository_file(
            root / FINAL_CONTEXT_HOST_FILENAME,
            context_digest=live.context.context_digest or "",
            records=live.host_records,
        )
        return FinalContextPublication(
            payload=live.payload,
            context=live.context,
            path=path,
        )


def submit_final_manifest(
    manifest: Mapping[str, Any],
    *,
    artifacts_dir: str | None = None,
    _synthesized_provenance: Mapping[str, Any] | None = None,
    _only_if_absent: bool = False,
) -> dict[str, Any]:
    """Validate and atomically publish one finalizer declaration manifest."""

    root = require_artifacts_dir(artifacts_dir, "sase final submit")
    content_digest = safe_value_digest(manifest)

    with hold_finalizer_declaration_lock(root):
        submission_path = root / FINAL_SUBMISSION_FILENAME
        if _only_if_absent and (
            submission_path.exists() or submission_path.is_symlink()
        ):
            raise FinalizerDeclarationError(
                "a finalizer submission already exists; preserve and validate it "
                "instead of replacing it with synthesized carry",
                code="submission_already_exists",
            )
        host_records = read_host_repository_file(root / FINAL_CONTEXT_HOST_FILENAME)
        context = None  # type: ignore[assignment]
        envelope: dict[str, Any] = {}
        try:
            plan = load_finalizer_plan(root)
            context = load_latest_finalizer_context(root)
            envelope = normalize_submission_envelope(manifest)
            if envelope.get("context_digest") != context.context_digest:
                raise FinalizerDeclarationError(
                    "finalizer context changed before the declaration could be "
                    "accepted; rerun `sase final context` and submit a manifest "
                    "built from the refreshed template",
                    code="stale_final_context",
                )
            validation = validate_finalizer_submission(plan, context, envelope)
            validate_provider_payloads(
                plan,
                context,
                envelope,
                host_records=host_records,
                artifacts_dir=root,
            )
        except FinalizerDeclarationError as exc:
            exc = _with_no_submission_guidance(exc, context, envelope)
            append_attempt_record_locked(
                root,
                accepted=False,
                code=exc.code,
                message=str(exc),
                content_digest=content_digest,
            )
            raise
        except Exception as exc:
            wrapped = FinalizerDeclarationError(str(exc), code="core_validation_failed")
            wrapped = _with_no_submission_guidance(wrapped, context, envelope)
            append_attempt_record_locked(
                root,
                accepted=False,
                code=wrapped.code,
                message=str(wrapped),
                content_digest=content_digest,
            )
            raise wrapped from exc

        _declaration_sync_hook("submit_after_validate")
        current = load_latest_finalizer_context(root)
        if current.context_digest != context.context_digest:
            stale = FinalizerDeclarationError(
                "finalizer context changed before the declaration could be accepted",
                code="stale_final_context",
            )
            append_attempt_record_locked(
                root,
                accepted=False,
                code=stale.code,
                message=str(stale),
                content_digest=content_digest,
            )
            raise stale

        host_records = read_host_repository_file(root / FINAL_CONTEXT_HOST_FILENAME)
        live = build_live_context(
            root,
            command="sase final submit",
            plan=plan,
        )
        if (
            live.context.context_digest != current.context_digest
            or _host_repository_record_set(live.host_records)
            != _host_repository_record_set(host_records)
        ):
            stale = FinalizerDeclarationError(
                "finalizer context is stale because repository state changed before "
                "the declaration could be accepted; rerun `sase final context` and "
                "submit a manifest built from the refreshed template",
                code="stale_final_context",
            )
            append_attempt_record_locked(
                root,
                accepted=False,
                code=stale.code,
                message=str(stale),
                content_digest=content_digest,
            )
            raise stale

        if _synthesized_provenance is not None:
            from sase.finalizers.commit_carry import carry_action_allowed_for_handoff

            if not _only_if_absent or not carry_action_allowed_for_handoff(
                current.handoff
            ):
                raise FinalizerDeclarationError(
                    "host-synthesized carry requires a legal unprepared staged handoff",
                    code="synthesized_carry_invalid",
                )

        try:
            accepted_deferrals = adjudicate_commit_deferrals(
                plan,
                current,
                envelope,
                root=root,
                host_records=host_records,
            )
        except FinalizerDeclarationError as exc:
            append_attempt_record_locked(
                root,
                accepted=False,
                code=exc.code,
                message=str(exc),
                content_digest=content_digest,
            )
            raise

        _declaration_sync_hook("before_submit_accept")
        if not validation.accepted_instances and not context_requires_submission(
            current
        ):
            from sase.finalizers.declaration_context_evidence import (
                omitted_submission_guidance,
            )

            guidance = omitted_submission_guidance(current)
            for stale_path in (
                root / FINAL_SUBMISSION_FILENAME,
                root / FINAL_SUBMISSION_HOST_FILENAME,
            ):
                try:
                    stale_path.unlink()
                except FileNotFoundError:
                    pass
                except OSError:
                    pass
            append_attempt_record_locked(
                root,
                accepted=True,
                code="omitted_not_required",
                message="omitted finalizer declaration; no submission required",
                content_digest=content_digest,
                submission_digest=validation.submission_digest,
                accepted_instances=(),
            )
            return {
                "omitted": True,
                "accepted_at": now_iso(),
                "accepted_context": finalizer_wire_to_json_dict(current),
                "submission": envelope,
                "validation": finalizer_wire_to_json_dict(validation),
                "accepted_deferrals": [item.to_json() for item in accepted_deferrals],
                "verdict_provenance": _verdict_provenance(envelope),
                "guidance": guidance,
            }
        submission_payload = {
            "schema_version": 1,
            "accepted_at": now_iso(),
            "accepted_context": finalizer_wire_to_json_dict(current),
            "submission": envelope,
            "validation": finalizer_wire_to_json_dict(validation),
            "accepted_deferrals": [item.to_json() for item in accepted_deferrals],
            "verdict_provenance": _verdict_provenance(envelope),
        }
        if _synthesized_provenance is not None:
            submission_payload["synthesized"] = dict(_synthesized_provenance)
        append_attempt_record_locked(
            root,
            accepted=True,
            code="accepted",
            message="accepted finalizer declaration",
            content_digest=content_digest,
            submission_digest=validation.submission_digest,
            accepted_instances=tuple(validation.accepted_instances),
        )
        write_json_atomic(root / FINAL_SUBMISSION_FILENAME, submission_payload)
        write_host_repository_file(
            root / FINAL_SUBMISSION_HOST_FILENAME,
            context_digest=current.context_digest or "",
            records=host_records,
        )
        return submission_payload


def read_final_manifest_from_path(path: str) -> Mapping[str, Any]:
    """Read one JSON manifest from a path or stdin marker."""

    return read_manifest_file(
        path,
        record_attempt=_record_attempt_best_effort,
    )


def final_submission_is_current(*, artifacts_dir: str | None = None) -> bool:
    """Return whether the latest accepted submission satisfies the latest context."""

    root = require_artifacts_dir(artifacts_dir, "finalizer declaration check")
    with hold_finalizer_declaration_lock(root):
        plan = load_finalizer_plan(root)
        context = load_latest_finalizer_context(root)
        submission_path = root / FINAL_SUBMISSION_FILENAME
        if not (submission_path.exists() or submission_path.is_symlink()):
            return not context_requires_submission(context)
        try:
            submission = load_latest_finalizer_submission(root)
            envelope = normalize_submission_envelope(submission["submission"])
            validate_finalizer_submission(plan, context, envelope)
            host_records = load_accepted_host_repositories(root)
            validate_provider_payloads(
                plan,
                context,
                envelope,
                host_records=host_records,
                artifacts_dir=root,
            )
            adjudicate_commit_deferrals(
                plan,
                context,
                envelope,
                root=root,
                host_records=host_records,
            )
        except Exception:
            return False
        return True


class _AcceptedFinalSubmission(NamedTuple):
    """An accepted final declaration that still satisfies the latest context."""

    accepted_at: str | None
    submission_digest: str
    payload: Mapping[str, Any]


def load_accepted_current_final_submission(
    root: Path,
) -> _AcceptedFinalSubmission | None:
    """Return the accepted submission when it satisfies the latest context.

    Lock-free read for host adjudication after the agent has stopped writing.
    ``None`` means no accepted submission exists, or the one on disk no longer
    validates against the latest context, so callers fail closed.
    """

    try:
        plan = load_finalizer_plan(root)
        context = load_latest_finalizer_context(root)
        submission = load_latest_finalizer_submission(root)
        envelope = normalize_submission_envelope(submission["submission"])
        validation = validate_finalizer_submission(plan, context, envelope)
        host_records = load_accepted_host_repositories(root)
        validate_provider_payloads(
            plan,
            context,
            envelope,
            host_records=host_records,
            artifacts_dir=root,
        )
        adjudicate_commit_deferrals(
            plan,
            context,
            envelope,
            root=root,
            host_records=host_records,
        )
    except Exception:
        return None
    accepted_at = submission.get("accepted_at")
    return _AcceptedFinalSubmission(
        accepted_at=accepted_at if isinstance(accepted_at, str) else None,
        submission_digest=validation.submission_digest,
        payload=submission,
    )


def require_artifacts_dir(value: str | None, command: str) -> Path:
    raw = value or os.environ.get("SASE_ARTIFACTS_DIR")
    if not raw:
        raise FinalizerDeclarationError(
            f"{command} requires SASE_ARTIFACTS_DIR",
            code="missing_artifacts_dir",
        )
    return Path(raw).expanduser().resolve(strict=False)


def load_finalizer_plan(root: Path) -> FinalizerPlanWire:
    try:
        return authenticate_resolved_finalizer_plan(str(root))
    except FinalizerPlanIntegrityError as exc:
        raise FinalizerDeclarationError(str(exc), code=exc.code) from exc


__all__ = [
    "FINAL_CONTEXT_FILENAME",
    "FINAL_CONTEXT_HOST_FILENAME",
    "FINAL_DECLARATION_LOCK_FILENAME",
    "FINAL_DECLARATION_RECOVERY_EVIDENCE_FILENAME",
    "FINAL_DECLARATION_RECOVERY_PROMPT_FILENAME",
    "FINAL_DECLARATION_RECOVERY_RESPONSE_FILENAME",
    "FINAL_SUBMISSION_ATTEMPTS_FILENAME",
    "FINAL_SUBMISSION_FILENAME",
    "FINAL_SUBMISSION_HOST_FILENAME",
    "FinalContextPublication",
    "FinalizerDeclarationError",
    "HostRepositoryRecord",
    "SASE_FINAL_TURN_NONCE_ENV",
    "accepted_context_from_submission",
    "ensure_final_declaration_or_recover",
    "final_submission_is_current",
    "format_context_pretty",
    "hold_finalizer_declaration_lock",
    "load_accepted_current_final_submission",
    "load_accepted_host_repositories",
    "load_finalizer_plan",
    "load_latest_finalizer_context",
    "load_latest_finalizer_submission",
    "mint_finalizer_turn_nonce",
    "normalize_submission_envelope",
    "publish_final_context",
    "read_final_manifest_from_path",
    "repository_obligation_id",
    "repository_state_digest",
    "require_artifacts_dir",
    "submit_final_manifest",
    "synthesize_carry_declaration",
    "validate_provider_payloads",
]
