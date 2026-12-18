"""Prepare and verify publication payloads for a commit transaction."""

from __future__ import annotations

from sase._interruptions import PublicationDrainTimedOut
from sase.agents_sync.git import GitRunner
from sase.agents_sync.inventory import ProjectHoodInventory
from sase.agents_sync.io import AgentsSyncFormatError, AgentsSyncRepositoryFormatError
from sase.agents_sync.models import ProjectTarget
from sase.agents_sync.prompt_archive.deferred import (
    prepare_deferred_prompt_archive,
    prompt_runs_by_request,
)
from sase.agents_sync.publication_outbox import AgentPublicationOutboxItem
from sase.agents_sync.publication_planning import shared_targeted_planning
from sase.agents_sync.publication_protection import PublicationProtectionScope
from sase.agents_sync.publication_snapshot import settlement_error_for_withheld_request
from sase.agents_sync.publication_timing import DrainTiming
from sase.agents_sync.v2_io import read_owner_manifest
from sase.agents_sync.v2_models import V2ProjectIdentity, V2PublicationCounts
from sase.agents_sync._commit_publication_transaction_types import (
    PublicationTransactionHooks,
)
from sase.core.agent_identity_facade import AgentIdentitySnapshot, AgentOwnerIdentity


def protection_scope(target: ProjectTarget) -> PublicationProtectionScope:
    """Build the transcript pre-stage verification scope for one project."""

    return PublicationProtectionScope(
        project_key=target.project_key,
        repository_identity=target.remote_url,
    )


def prepare_publications(
    target: ProjectTarget,
    owner: AgentOwnerIdentity,
    requests: tuple[AgentPublicationOutboxItem, ...],
    identity: AgentIdentitySnapshot,
    inventory: ProjectHoodInventory,
    git_runner: GitRunner,
    *,
    hooks: PublicationTransactionHooks,
    timer: DrainTiming | None = None,
) -> tuple[
    tuple[AgentPublicationOutboxItem, ...],
    tuple[str, ...],
    tuple[tuple[str, str], ...],
    tuple[tuple[str, str], ...],
]:
    repo = target.sidecar_path
    requests_by_hood: dict[str, list[AgentPublicationOutboxItem]] = {}
    prepared: list[AgentPublicationOutboxItem] = []
    errors: list[str] = []
    withheld_runs: list[tuple[str, str]] = []
    withheld_hoods: list[tuple[str, str]] = []
    prompt_runs = prompt_runs_by_request(inventory, identity)
    for request in requests:
        requests_by_hood.setdefault(request.local_hood, []).append(request)

    published_by_hood: dict[str, list[AgentPublicationOutboxItem]] = {}
    # Targeted hood plans share validated snapshots within this prepare so
    # several selected hoods do not each re-read every snapshot file. The
    # retry path below invalidates before rebuilding from fresh upstream.
    with shared_targeted_planning():
        for hood_requests in requests_by_hood.values():
            request = hood_requests[0]
            if timer is not None:
                timer.active_keys = tuple(item.logical_key for item in hood_requests)
            try:
                if timer is not None:
                    with timer.record_stage(f"hood_publish:{request.local_hood}"):
                        counts = hooks.publish_hood(
                            target,
                            repo,
                            request.local_agent,
                            identity=identity,
                            inventory=inventory,
                            git_runner=git_runner,
                            drain_timing=timer,
                        )
                else:
                    counts = hooks.publish_hood(
                        target,
                        repo,
                        request.local_agent,
                        identity=identity,
                        inventory=inventory,
                        git_runner=git_runner,
                    )
                hood_runs, hood_withheld = _withheld_from_counts(counts)
                withheld_runs.extend(hood_runs)
                withheld_hoods.extend(hood_withheld)
                if request.local_hood in {name for name, _reason in hood_withheld}:
                    prepared.extend(hood_requests)
                    continue
                if timer is not None:
                    with timer.record_stage(
                        f"prompt_archive_prepare:{request.local_hood}"
                    ):
                        for hood_request in hood_requests:
                            prepare_deferred_prompt_archive(
                                target,
                                hood_request,
                                git_runner,
                                prompt_runs=prompt_runs,
                            )
                else:
                    for hood_request in hood_requests:
                        prepare_deferred_prompt_archive(
                            target,
                            hood_request,
                            git_runner,
                            prompt_runs=prompt_runs,
                        )
                published_by_hood[request.local_hood] = hood_requests
            except PublicationDrainTimedOut:
                raise
            except AgentsSyncRepositoryFormatError as exc:
                if errors:
                    exc.item_errors = (*errors, *exc.item_errors)
                raise
            except Exception as exc:  # noqa: BLE001 - durable auxiliary boundary
                error = f"could not publish agent hood {request.local_hood!r}: {exc}"
                hooks.update_publications(
                    target.project_key,
                    (item.logical_key for item in hood_requests),
                    error=error,
                    increment_attempts=True,
                    quarantine_threshold=hooks.configured_max_attempts(),
                    terminal_reason=error
                    if isinstance(exc, AgentsSyncFormatError)
                    else None,
                )
                errors.append(error)

    if timer is not None:
        timer.stage = "manifest_verify"
    try:
        if timer is not None:
            with timer.record_stage("manifest_verify"):
                entries = (
                    read_owner_manifest(
                        repo,
                        owner,
                        V2ProjectIdentity(target.project_key, target.project),
                    ).by_hood()
                    if published_by_hood
                    else {}
                )
        else:
            entries = (
                read_owner_manifest(
                    repo,
                    owner,
                    V2ProjectIdentity(target.project_key, target.project),
                ).by_hood()
                if published_by_hood
                else {}
            )
    except (PublicationDrainTimedOut, AgentsSyncRepositoryFormatError):
        raise
    except Exception as exc:  # noqa: BLE001 - durable auxiliary boundary
        # Shared manifest validation is repository-wide: report without charging.
        error = f"could not verify agent publication manifest: {exc}"
        raise AgentsSyncRepositoryFormatError(
            error,
            item_errors=tuple(errors),
        ) from exc
    for hood, hood_requests in published_by_hood.items():
        request = hood_requests[0]
        try:
            entry = entries.get(hood)
            if entry is None:
                raise RuntimeError(f"published hood {hood!r} is absent from manifest")
            # Record the digest without clearing the prior error: a repeat
            # refusal must still match it on the next drain so an identical
            # deterministic refusal retires after one confirming retry
            # instead of quarantining after three attempts.
            for hood_request in hood_requests:
                hooks.update_publications(
                    target.project_key,
                    (hood_request.logical_key,),
                    hood_digest=entry.digest,
                    error=hood_request.last_error,
                )
            prepared.extend(hood_requests)
        except PublicationDrainTimedOut:
            raise
        except Exception as exc:  # noqa: BLE001 - durable auxiliary boundary
            error = f"could not publish agent hood {request.local_hood!r}: {exc}"
            hooks.update_publications(
                target.project_key,
                (item.logical_key for item in hood_requests),
                error=error,
                increment_attempts=True,
                quarantine_threshold=hooks.configured_max_attempts(),
            )
            errors.append(error)
    prepared_keys = {item.logical_key for item in prepared}
    return (
        tuple(item for item in requests if item.logical_key in prepared_keys),
        tuple(errors),
        tuple(dict.fromkeys(withheld_runs)),
        tuple(dict.fromkeys(withheld_hoods)),
    )


def _withheld_from_counts(
    counts: object,
) -> tuple[tuple[tuple[str, str], ...], tuple[tuple[str, str], ...]]:
    if isinstance(counts, V2PublicationCounts):
        return counts.withheld_runs, counts.withheld_hoods
    return (), ()


def acknowledge_completed(
    target: ProjectTarget,
    owner: AgentOwnerIdentity,
    git_runner: GitRunner,
    identity: AgentIdentitySnapshot,
    inventory: ProjectHoodInventory,
    prepared: list[AgentPublicationOutboxItem] | tuple[AgentPublicationOutboxItem, ...],
    *,
    hooks: PublicationTransactionHooks,
    timer: DrainTiming | None = None,
    withheld_runs: tuple[tuple[str, str], ...] = (),
    withheld_hoods: tuple[tuple[str, str], ...] = (),
) -> tuple[
    tuple[tuple[str, str], ...],
    tuple[str, ...],
    tuple[tuple[str, str], ...],
    tuple[tuple[str, str], ...],
    tuple[str, ...],
]:
    """Acknowledge only requests whose page, revision, and prompt are complete.

    A rejected push or interruption leaves requests durable; only verified
    requests are removed. Unfulfilled requests are charged once as hood
    failures so a later drain can retry them. Withheld and uncharged
    prompt-protection rows are parked without acknowledging: they keep no
    attempt charge and are excluded from selection until the Rust recheck
    predicate says they are due. Parks are not job errors; the caller
    reports one aggregated error per newly parked row batch.
    """

    from sase.agents_sync.prompt_archive.deferred import (
        restore_deferred_prompt_archives,
    )
    from sase.agents_sync.publication_completion import (
        publication_refusal_message,
        publication_request_completion,
    )
    from sase.agents_sync.prompt_archive.preparation import PreparedPromptArchive
    from sase.agents_sync.prompt_archive.publish import (
        record_prompt_archive_side_effects,
    )

    if not prepared:
        return (), (), (), (), ()
    prepared_tuple = tuple(prepared)
    prepared_archives: dict[tuple[str, str], PreparedPromptArchive] = {}
    try:
        prompt_failures = restore_deferred_prompt_archives(
            target,
            prepared_tuple,
            git_runner,
            identity=identity,
            inventory=inventory,
            prepared_archives=prepared_archives,
        )
    except PublicationDrainTimedOut:
        raise
    except Exception:  # noqa: BLE001 - prompt check must not fail a drain.
        prompt_failures = {}
    ackable: list[tuple[str, str]] = []
    gate_errors: list[str] = []
    parked_keys: list[tuple[str, str]] = []
    newly_parked_keys: list[tuple[str, str]] = []
    newly_parked_details: list[str] = []
    parked_reasons: dict[tuple[str, str], str] = {}
    before_parked = {
        item.logical_key: item.parked_reason is not None for item in prepared_tuple
    }
    by_key = {item.logical_key: item for item in prepared_tuple}
    try:
        from sase.agents_sync.publication_outbox_operations import (
            current_scanner_rules_version,
        )

        current_rules_version = current_scanner_rules_version()
    except Exception:  # noqa: BLE001 - parking still records without a version.
        current_rules_version = None
    import time as _time

    park_now = _time.time()

    def _park_one(key: tuple[str, str], reason: str) -> None:
        parked_keys.append(key)
        parked_reasons[key] = reason
        if not before_parked.get(key, False):
            newly_parked_keys.append(key)
            item = by_key.get(key)
            agent = item.global_agent if item is not None else key[0]
            revision = key[1]
            newly_parked_details.append(f"{agent}@{revision[:12]}: {reason}")

    for item in prepared_tuple:
        withheld_error = settlement_error_for_withheld_request(
            global_agent=item.global_agent,
            local_hood=item.local_hood,
            withheld_runs=withheld_runs,
            withheld_hoods=withheld_hoods,
        )
        if withheld_error is not None:
            _park_one(item.logical_key, withheld_error)
            continue
        prompt_failure = prompt_failures.get(item.logical_key)
        if prompt_failure is not None:
            if prompt_failure.pending:
                continue
            prompt_error = prompt_failure.message
            from sase.agents_sync.prompt_archive.protection import (
                should_charge_prompt_protection_failure,
            )

            charge = should_charge_prompt_protection_failure(prompt_error)
            if not charge:
                _park_one(item.logical_key, prompt_error)
                continue
            # A terminal unrecoverable prompt retires with an audit record
            # instead of quarantining forever: it stops retries, releases pool
            # protection, and never counts as success.
            terminal_failure = prompt_failure.terminal
            updated_rows = hooks.update_publications(
                target.project_key,
                (item.logical_key,),
                error=prompt_error,
                increment_attempts=True,
                quarantine_threshold=(
                    None if terminal_failure else hooks.configured_max_attempts()
                ),
                terminal_reason=prompt_error if terminal_failure else None,
            )
            if terminal_failure:
                from sase.agents_sync.prompt_archive.terminal import (
                    record_terminal_prompt_transition,
                )

                updated_items = updated_rows if isinstance(updated_rows, tuple) else ()
                retired = next(
                    (
                        row
                        for row in updated_items
                        if getattr(row, "logical_key", None) == item.logical_key
                    ),
                    None,
                )
                if retired is not None:
                    record_terminal_prompt_transition(
                        project_key=target.project_key,
                        before=item,
                        after=retired,
                    )
            gate_errors.append(prompt_error)
            continue
        try:
            decision = publication_request_completion(target, item, owner)
        except PublicationDrainTimedOut:
            raise
        except Exception as exc:  # noqa: BLE001 - durable auxiliary boundary
            error = f"could not verify publication request {item.global_agent!r}: {exc}"
            hooks.update_publications(
                target.project_key,
                (item.logical_key,),
                error=error,
                increment_attempts=True,
                quarantine_threshold=hooks.configured_max_attempts(),
            )
            gate_errors.append(error)
            continue
        if not decision.fulfilled:
            error = publication_refusal_message(item, decision)
            hooks.update_publications(
                target.project_key,
                (item.logical_key,),
                error=error,
                increment_attempts=True,
                quarantine_threshold=hooks.configured_max_attempts(),
                terminal_reason=error,
            )
            gate_errors.append(error)
            continue
        prompt_archive = prepared_archives.get(item.logical_key)
        if prompt_archive is not None:
            side_effect_error = record_prompt_archive_side_effects(
                target,
                prompt_archive,
                global_agent=item.global_agent,
                publication_agent=item.local_agent,
                run_id=item.run_id,
            )
            if side_effect_error is not None:
                hooks.update_publications(
                    target.project_key,
                    (item.logical_key,),
                    error=side_effect_error,
                    increment_attempts=True,
                    quarantine_threshold=hooks.configured_max_attempts(),
                )
                gate_errors.append(side_effect_error)
                continue
        ackable.append(item.logical_key)
    if parked_reasons:
        if hooks.park_publications is not None:
            hooks.park_publications(
                target.project_key,
                dict(parked_reasons),
                now=park_now,
                rules_version=current_rules_version,
            )
        else:
            for key, reason in parked_reasons.items():
                hooks.update_publications(
                    target.project_key,
                    (key,),
                    error=reason,
                    increment_attempts=False,
                    quarantine_threshold=None,
                )
    if not ackable:
        return (
            (),
            tuple(gate_errors),
            tuple(parked_keys),
            tuple(newly_parked_keys),
            tuple(newly_parked_details),
        )
    if timer is not None:
        with timer.record_stage("verify"):
            hooks.acknowledge_publications(target.project_key, ackable)
    else:
        hooks.acknowledge_publications(target.project_key, ackable)
    return (
        tuple(ackable),
        tuple(gate_errors),
        tuple(parked_keys),
        tuple(newly_parked_keys),
        tuple(newly_parked_details),
    )
