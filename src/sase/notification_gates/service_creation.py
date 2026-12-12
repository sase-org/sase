"""Durable gate creation lifecycle for notification gates.

Owns :func:`create_gate` (re-exported through the ``service`` facade) and
the start/resume/resolve/complete lifecycle behind it. Envelope assembly
lives in :mod:`sase.notification_gates.service_assembly`, automatic-gate
evaluation in :mod:`sase.notification_gates.service_evaluation`, and the
shared journal/hash/lookup primitives in
:mod:`sase.notification_gates._service_shared`.
"""

from __future__ import annotations

import dataclasses
import logging
import shutil
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from sase.notification_gates._service_shared import (
    find_notification,
    notification_exists,
    optional_json,
    spec_fingerprint,
    write_journal,
)
from sase.notification_gates.durability import (
    atomic_write_json,
    file_lock,
    fsync_dir,
    materialize_resource,
    read_json_object,
    sha256_bytes,
    sha256_file,
)
from sase.notification_gates.executor import execute_gate_selection
from sase.notification_gates.models import GateCreationResult, GateError, GateSpec
from sase.notification_gates.paths import (
    bundle_paths,
    interaction_requests_dir,
    owned_resource_path,
)
from sase.notification_gates.registry import (
    GateAdapter,
    adapter_for_kind,
    validate_gate_spec,
)
from sase.notification_gates.service_assembly import (
    build_gate_creation_result,
    build_gate_envelope,
    build_gate_notification,
)
from sase.notification_gates.service_evaluation import (
    apply_frozen_auto_state,
    effective_auto_state,
)
from sase.notifications.models import Notification

log = logging.getLogger(__name__)


def create_gate(
    spec_value: Mapping[str, Any] | GateSpec,
    *,
    frozen_auto: Mapping[str, Any] | None = None,
    resource_bytes: Mapping[str, bytes] | None = None,
    notification_id: str | None = None,
) -> GateCreationResult:
    """Create or repair one durable gate, idempotently by request id.

    ``frozen_auto`` is the preparation-time evaluation snapshot. When
    provided, creation consumes it instead of evaluating autonomy again.
    ``resource_bytes`` overlays snapshot bytes onto source-backed resources
    so publication never reopens mutable relative source paths.

    ``notification_id`` adopts an existing notification row instead of
    appending a new one. A successor gate that re-presents the question a
    pending gate already asks refreshes that row's content in place, so its
    read, dismissed, mute, and snooze state survive and no second row, toast,
    or unread count appears. A missing row is created. Automatic gates
    publish no row and ignore it. The caller owns retiring the superseded
    gate without settling the shared row.
    """
    spec = (
        spec_value
        if isinstance(spec_value, GateSpec)
        else GateSpec.from_mapping(spec_value)
    )
    adapter = adapter_for_kind(spec.kind)
    validate_gate_spec(spec, adapter)
    request_id = spec.request_id or f"{adapter.kind}-{uuid4()}"
    paths = bundle_paths(adapter.kind, request_id)
    with file_lock(_creation_lock_path(adapter.kind, request_id)):
        journal = optional_json(paths.journal)
        if paths.creation_result.is_file():
            _refuse_request_id_conflict(
                spec,
                adapter,
                paths,
                journal,
                frozen_auto=frozen_auto,
                resource_bytes=resource_bytes,
            )
            return GateCreationResult.from_mapping(
                read_json_object(paths.creation_result)
            )
        if journal.get("state") in {"initializing", "failed"}:
            shutil.rmtree(paths.root, ignore_errors=True)
            journal = {}

        if journal:
            return _resume_gate_creation(
                spec,
                adapter,
                paths,
                journal,
                frozen_auto=frozen_auto,
                resource_bytes=resource_bytes,
            )
        return _start_gate_creation(
            spec,
            adapter,
            paths,
            frozen_auto=frozen_auto,
            resource_bytes=resource_bytes,
            adopt_notification_id=notification_id or None,
        )


def reconcile_gate_creation(kind: str, request_id: str) -> GateCreationResult | None:
    """Return the finished creation for *request_id*, clearing an unfinished one.

    For callers that replay a request id but cannot rebuild the identical
    specification, which :func:`create_gate` would refuse as a conflict. An
    interrupted creation is retired here, so the caller may create it afresh
    without ever leaving two notification rows.
    """
    paths = bundle_paths(kind, request_id)
    with file_lock(_creation_lock_path(kind, request_id)):
        if paths.creation_result.is_file():
            return GateCreationResult.from_mapping(
                read_json_object(paths.creation_result)
            )
        notification_id = optional_json(paths.journal).get("notification_id")
        if isinstance(notification_id, str) and notification_exists(notification_id):
            _compensate_published_gate(notification_id, paths)
        elif paths.root.is_dir():
            shutil.rmtree(paths.root, ignore_errors=True)
        return None


def _creation_lock_path(kind: str, request_id: str) -> Path:
    return interaction_requests_dir() / ".locks" / kind / f"{request_id}.lock"


def _start_gate_creation(
    spec: GateSpec,
    adapter: GateAdapter,
    paths: Any,
    *,
    frozen_auto: Mapping[str, Any] | None = None,
    resource_bytes: Mapping[str, bytes] | None = None,
    adopt_notification_id: str | None = None,
) -> GateCreationResult:
    if frozen_auto is not None:
        effective, decision, policy_block, auto_execute = apply_frozen_auto_state(
            spec, frozen_auto
        )
    else:
        effective, decision, policy_block, auto_execute = effective_auto_state(
            spec, adapter, request_id=paths.root.name
        )
    adopted = adopt_notification_id is not None and not auto_execute
    notification_id = None if auto_execute else (adopt_notification_id or str(uuid4()))
    adoption = {"notification_adopted": True} if adopted else {}
    paths.root.mkdir(parents=True, exist_ok=False)
    fsync_dir(paths.root.parent)
    write_journal(
        paths.journal,
        state="initializing",
        request_id=paths.root.name,
        kind=adapter.kind,
        notification_id=notification_id,
        **adoption,
    )
    published = False
    adopting = False
    previous: Notification | None = None
    try:
        for resource in effective.resources:
            overlay: bytes | None = None
            if resource_bytes is not None and resource.source is not None:
                overlay = resource_bytes.get(resource.path)
                if overlay is None:
                    raise GateError(
                        "missing_snapshot",
                        resource.path,
                        "staged gate publication cannot reopen a source path; "
                        f"snapshot missing for {resource.path}",
                    )
            materialize_resource(paths.root, resource, content_bytes=overlay)
        resource_hashes = {
            resource.path: sha256_file(owned_resource_path(paths.root, resource.path))
            for resource in effective.resources
        }
        envelope = build_gate_envelope(
            effective,
            adapter,
            request_id=paths.root.name,
            notification_id=notification_id,
            resource_hashes=resource_hashes,
            policy_block=policy_block,
        )
        fingerprint = spec_fingerprint(effective, adapter, resource_hashes)
        atomic_write_json(paths.request, envelope)
        write_journal(
            paths.journal,
            state="bundle_written",
            request_id=paths.root.name,
            kind=adapter.kind,
            notification_id=notification_id,
            spec_sha256=fingerprint,
            **adoption,
        )
        if auto_execute:
            return _resolve_auto_gate(
                effective,
                adapter,
                paths,
                envelope,
                fingerprint,
                decision,
                policy_block,
            )

        assert notification_id is not None
        write_journal(
            paths.journal,
            state="notification_prepared",
            request_id=paths.root.name,
            kind=adapter.kind,
            notification_id=notification_id,
            spec_sha256=fingerprint,
            **adoption,
        )
        notification = build_gate_notification(
            effective, adapter, paths, notification_id
        )
        if adopted:
            previous = find_notification(notification_id)
            adopting = True
            _adopt_gate_notification(notification)
        else:
            from sase.notifications.store import append_notification_strict

            append_notification_strict(notification)
        published = True
        return _complete_manual_gate(
            effective,
            adapter,
            paths,
            envelope,
            fingerprint,
            notification_id,
            policy_block,
        )
    except BaseException:
        if adopted and previous is not None:
            # The row predates this gate and still belongs to the gate it
            # supersedes: put its content back rather than dismissing it.
            _restore_adopted_notification(previous, paths)
            raise
        if adopted and not adopting:
            # The adopted row is still the superseded gate's; leave it alone.
            shutil.rmtree(paths.root, ignore_errors=True)
            raise
        row_exists = notification_id is not None and notification_exists(
            notification_id
        )
        if published or row_exists:
            _compensate_published_gate(notification_id, paths)
        else:
            shutil.rmtree(paths.root, ignore_errors=True)
        raise


def _persisted_policy_block(envelope: dict[str, Any]) -> dict[str, Any] | None:
    """Return the durable policy snapshot from a persisted gate envelope, if any."""
    try:
        auto = envelope.get("auto")
        if not isinstance(auto, dict):
            return None
        policy = auto.get("policy")
        return dict(policy) if isinstance(policy, dict) and policy else None
    except Exception:
        return None


def _effective_from_persisted_policy(
    spec: GateSpec, adapter: GateAdapter, policy_block: dict[str, Any]
) -> tuple[GateSpec, dict[str, Any], dict[str, Any], bool]:
    """Rebuild the effective creation state from a persisted policy snapshot.

    Reuses the first evaluation's decision instead of evaluating again, so
    journal recovery never appends a duplicate decision-log row and the
    request/result/response policy identity stays consistent. The adapter
    decline check still applies, so a declined gate keeps parking for a
    human on resume instead of retrying an auto-resolution it cannot
    execute.
    """
    from sase.notification_gates.service_evaluation import should_auto_execute

    decision = dict(policy_block)
    auto_execute = should_auto_execute(spec, adapter, decision)
    if auto_execute:
        return spec, decision, dict(policy_block), True
    return (
        dataclasses.replace(
            spec,
            auto=dataclasses.replace(
                spec.auto, enabled=False, argument=None, policy=spec.auto.policy
            ),
        ),
        decision,
        dict(policy_block),
        False,
    )


def _resource_hashes_for_replay(
    spec: GateSpec,
    paths: Any,
    resource_bytes: Mapping[str, bytes] | None,
) -> dict[str, str]:
    """Hash replay resources from overlays, owned files, then the spec."""
    hashes: dict[str, str] = {}
    for resource in spec.resources:
        overlay = None if resource_bytes is None else resource_bytes.get(resource.path)
        if overlay is not None:
            hashes[resource.path] = sha256_bytes(overlay)
            continue
        owned = owned_resource_path(paths.root, resource.path)
        if owned.is_file():
            hashes[resource.path] = sha256_file(owned)
            continue
        if resource.content is not None:
            hashes[resource.path] = sha256_bytes(resource.content.encode("utf-8"))
        elif resource.source is not None:
            hashes[resource.path] = sha256_file(resource.source)
    return hashes


def _effective_spec_for_replay(
    spec: GateSpec,
    adapter: GateAdapter,
    paths: Any,
    *,
    frozen_auto: Mapping[str, Any] | None,
) -> tuple[GateSpec, dict[str, Any], dict[str, Any], bool]:
    """Rebuild the effective spec used to fingerprint a replayed request."""
    envelope: dict[str, Any] = {}
    if paths.request.is_file():
        envelope = read_json_object(paths.request)
    persisted = _persisted_policy_block(envelope)
    if persisted is not None:
        return _effective_from_persisted_policy(spec, adapter, persisted)
    if frozen_auto is not None:
        return apply_frozen_auto_state(spec, frozen_auto)
    return effective_auto_state(spec, adapter, request_id=paths.root.name)


def _refuse_request_id_conflict(
    spec: GateSpec,
    adapter: GateAdapter,
    paths: Any,
    journal: Mapping[str, Any],
    *,
    frozen_auto: Mapping[str, Any] | None,
    resource_bytes: Mapping[str, bytes] | None,
) -> None:
    """Refuse a replay whose payload does not match the stored specification."""
    stored = journal.get("spec_sha256")
    if not isinstance(stored, str) or not stored:
        return
    effective, _decision, _policy, _auto = _effective_spec_for_replay(
        spec, adapter, paths, frozen_auto=frozen_auto
    )
    candidate = spec_fingerprint(
        effective,
        adapter,
        _resource_hashes_for_replay(effective, paths, resource_bytes),
    )
    if candidate != stored:
        raise GateError(
            "request_id_conflict",
            paths.root.name,
            "request id already belongs to a different gate specification",
        )


def _resume_gate_creation(
    spec: GateSpec,
    adapter: GateAdapter,
    paths: Any,
    journal: dict[str, Any],
    *,
    frozen_auto: Mapping[str, Any] | None = None,
    resource_bytes: Mapping[str, bytes] | None = None,
) -> GateCreationResult:
    state = journal.get("state")
    if state not in {"bundle_written", "notification_prepared"}:
        raise GateError(
            "invalid_creation_state", str(paths.journal), f"unknown gate state: {state}"
        )
    envelope = read_json_object(paths.request)
    persisted = _persisted_policy_block(envelope)
    if persisted is not None:
        effective, decision, policy_block, auto_execute = (
            _effective_from_persisted_policy(spec, adapter, persisted)
        )
    elif frozen_auto is not None:
        effective, decision, policy_block, auto_execute = apply_frozen_auto_state(
            spec, frozen_auto
        )
    else:
        effective, decision, policy_block, auto_execute = effective_auto_state(
            spec, adapter, request_id=paths.root.name
        )
    _refuse_request_id_conflict(
        spec,
        adapter,
        paths,
        journal,
        frozen_auto=frozen_auto,
        resource_bytes=resource_bytes,
    )
    candidate_fingerprint = spec_fingerprint(
        effective,
        adapter,
        _resource_hashes_for_replay(effective, paths, resource_bytes),
    )
    if auto_execute:
        return _resolve_auto_gate(
            effective,
            adapter,
            paths,
            envelope,
            candidate_fingerprint,
            decision,
            policy_block,
        )
    notification_id = journal.get("notification_id")
    if not isinstance(notification_id, str) or not notification_id:
        raise GateError(
            "invalid_creation_state",
            str(paths.journal),
            "manual gate journal has no notification id",
        )
    if journal.get("notification_adopted") is True:
        _adopt_gate_notification(
            build_gate_notification(effective, adapter, paths, notification_id)
        )
    elif notification_exists(notification_id):
        from sase.notifications.pending_actions import register_notification

        notification = find_notification(notification_id)
        assert notification is not None
        register_notification(notification)
    else:
        notification = build_gate_notification(
            effective, adapter, paths, notification_id
        )
        from sase.notifications.store import append_notification_strict

        append_notification_strict(notification)
    return _complete_manual_gate(
        effective,
        adapter,
        paths,
        envelope,
        candidate_fingerprint,
        notification_id,
        policy_block,
    )


def _resolve_auto_gate(
    spec: GateSpec,
    adapter: GateAdapter,
    paths: Any,
    envelope: dict[str, Any],
    fingerprint: str,
    decision: dict[str, Any],
    policy_block: dict[str, Any],
) -> GateCreationResult:
    selected_option_ids = tuple(decision.get("option_ids") or ())

    gate_turn = None
    if spec.shell is not None:
        from sase.gate_turn.store import find_gate_turn_by_gate_id

        gate_turn = find_gate_turn_by_gate_id(None, paths.root.name)

    execution_kwargs: dict[str, Any] = {}
    if gate_turn is not None:
        from sase.gate_turn.log import bind_gate_turn_execution_callbacks

        execution_kwargs = bind_gate_turn_execution_callbacks(
            gate_turn.artifacts_dir
        ).as_kwargs()

    execution = execute_gate_selection(
        paths.root,
        selected_option_ids,
        adapter.automatic_input(spec, decision),
        source="auto_resolution",
        **execution_kwargs,
    )
    _write_auto_policy_response(paths, adapter.kind, policy_block)

    if gate_turn is not None:
        from sase.gate_turn.settlement import settle_gate_turn

        # `creator_live=True`: creation-time auto-resolution always runs
        # inline in the creating agent's own process/turn, which already
        # owns the lane and workspace (and, via `prev_artifacts_timestamp`
        # pointing at that same creator, the agent session's runner-slot claim) --
        # never a separate answering process. No follow-up may launch and
        # no claim may be disposed of here.
        settle_gate_turn(
            gate_turn,
            gate_state="answered",
            reason="gate resolved automatically",
            creator_live=True,
        )

    result = build_gate_creation_result(
        spec,
        adapter,
        paths,
        envelope,
        notification_id=None,
        auto_state="resolved",
        auto_selected_option_ids=selected_option_ids,
        policy_block=policy_block,
    )
    atomic_write_json(paths.creation_result, result.to_dict())
    write_journal(
        paths.journal,
        state="auto_resolved",
        request_id=paths.root.name,
        kind=adapter.kind,
        notification_id=None,
        spec_sha256=fingerprint,
        response_selected_option_ids=execution.response.get("selected_option_ids"),
    )
    return result


def _write_auto_policy_response(
    paths: Any, kind: str, policy_block: dict[str, Any]
) -> None:
    """Record the deciding policy block on an automatic gate's response.

    Every plan, epic, and question gate created by an agent carries the
    block that decided it; ``response.json`` carries it for automatic
    outcomes.
    """
    from sase.autonomy.gates import POLICY_BLOCK_KINDS

    if kind not in POLICY_BLOCK_KINDS:
        return
    try:
        response = read_json_object(paths.response)
    except GateError:
        return
    if not isinstance(response, dict):
        return
    response["policy"] = dict(policy_block)
    atomic_write_json(paths.response, response)


def _complete_manual_gate(
    spec: GateSpec,
    adapter: GateAdapter,
    paths: Any,
    envelope: dict[str, Any],
    fingerprint: str,
    notification_id: str,
    policy_block: dict[str, Any],
) -> GateCreationResult:
    result = build_gate_creation_result(
        spec,
        adapter,
        paths,
        envelope,
        notification_id=notification_id,
        auto_state="disabled",
        auto_selected_option_ids=None,
        policy_block=policy_block,
    )
    atomic_write_json(paths.creation_result, result.to_dict())
    write_journal(
        paths.journal,
        state="complete",
        request_id=paths.root.name,
        kind=adapter.kind,
        notification_id=notification_id,
        spec_sha256=fingerprint,
    )
    return result


def _adopt_gate_notification(notification: Notification) -> None:
    """Point an existing row at this gate, keeping its inbox state.

    Only the reconciler-owned content fields are copied, so read, dismissed,
    timestamp, and +1 history stay as they are on disk; a missing row is
    created. A gate born snoozed re-applies its wake time, because the
    adopted row may still carry the superseded gate's.
    """
    from sase.notifications.pending_actions import register_notification
    from sase.notifications.store import mark_snoozed, reconcile_notification_rows

    reconcile_notification_rows([notification], refresh_files=True)
    if notification.snooze_until is not None:
        mark_snoozed(
            notification.id,
            datetime.fromisoformat(notification.snooze_until.replace("Z", "+00:00")),
        )
    register_notification(notification)


def _restore_adopted_notification(previous: Notification, paths: Any) -> None:
    """Return an adopted row to its superseded gate after a failed creation.

    A restore that itself fails leaves the journal where it was, so retrying
    the same request id resumes the adoption idempotently.
    """
    try:
        from sase.notifications.pending_actions import register_notification
        from sase.notifications.store import reconcile_notification_rows

        reconcile_notification_rows([previous], refresh_files=True)
        register_notification(previous)
        write_journal(
            paths.journal,
            state="failed",
            request_id=paths.root.name,
            kind=paths.root.parent.name,
            notification_id=previous.id,
            notification_adopted=True,
        )
    except Exception:
        log.warning(
            "Failed to restore adopted notification %s", previous.id, exc_info=True
        )


def _compensate_published_gate(notification_id: str | None, paths: Any) -> None:
    if notification_id is None:
        return
    from sase.notifications.pending_actions import unregister_notification
    from sase.notifications.store import mark_dismissed

    unregister_notification(notification_id)
    mark_dismissed(notification_id)
    try:
        write_journal(
            paths.journal,
            state="failed",
            request_id=paths.root.name,
            kind=paths.root.parent.name,
            notification_id=notification_id,
        )
    except OSError:
        pass


__all__ = ["create_gate", "reconcile_gate_creation"]
