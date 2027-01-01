"""Best-effort lifecycle maintenance for the agent artifact index.

This module keeps the original import surface while the schema, projection-input,
and row-mutation responsibilities live in focused sibling modules.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

from sase.core.agent_cleanup_wire import (
    AgentCleanupIdentityWire,
    agent_cleanup_wire_to_json_dict,
)
from sase.core.agent_artifact_index_lifecycle_common import (
    AgentIdentityLike,
    DismissedProjectionInputs,
    _INDEX_ERRORS,
    _LIFECYCLE_SCAN_OPTIONS,
    default_agent_artifact_projects_root,
)
from sase.core.agent_artifact_index_lifecycle_mutations import (
    delete_agent_artifact_index_artifacts,
    delete_agent_artifact_index_artifacts_bounded,
    update_agent_artifact_index_for_marker_mutation,
    upsert_agent_artifact_index_artifacts,
)
from sase.core.agent_artifact_index_lifecycle_projection import (
    DismissedBundleVerification,
    identity_to_wire,
    build_dismissed_agent_projection_inputs,
    dismissed_projection_source_signatures,
    read_dismissed_projection_inputs,
    verify_dismissed_bundle_source,
)
from sase.core.agent_artifact_index_lifecycle_schema import (
    read_agent_artifact_index_schema_status,
    refresh_agent_artifact_index_if_schema_stale,
)
from sase.core.agent_scan_facade import (
    default_agent_artifact_index_path,
    rebuild_agent_artifact_index,
    terminalize_stale_active_agent_artifact_index_rows,
    update_agent_artifact_index_dismissals,
)
from sase.core.agent_scan_wire import (
    AgentArtifactIndexDismissalReconcileWire,
    AgentArtifactIndexDismissalResultWire,
)

log = logging.getLogger(__name__)

_DISMISSED_PROJECTION_META_VERSION = 2
# Tries to apply one full sync before giving up. Every retry rereads the cheap
# sources only, never the bundle archive.
_MAX_SYNC_ATTEMPTS = 5
_STALE_ACTIVE_TERMINALIZE_AFTER_SECONDS = 24 * 60 * 60
_STALE_ACTIVE_TERMINALIZE_MAX_ROWS = 10_000

_INDEX_MISSING = "the artifact index does not exist"
_INDEX_UNAVAILABLE = "the artifact index is busy or cannot be used"

# SQLite error messages that indicate on-disk corruption (as opposed to
# transient lock/timeout failures, which must never trigger a quarantine).
_CORRUPTION_MARKERS = (
    "database disk image is malformed",
    "file is not a database",
    "not a database",
    "malformed database schema",
    "database corruption",
    "unsupported file format",
)


class _CorruptArtifactIndexError(Exception):
    """Internal signal that the artifact index reported on-disk corruption."""


def _is_corruption_error(error: BaseException) -> bool:
    """Return whether *error* signals on-disk corruption.

    Matches corruption messages surfaced through the Rust facade's
    ``RuntimeError``. Transient errors (locked/busy timeouts) never match.
    """
    message = " ".join(str(arg) for arg in getattr(error, "args", ())).lower()
    return any(marker in message for marker in _CORRUPTION_MARKERS)


@dataclass(frozen=True)
class DismissedProjectionSyncReport:
    """Outcome of one dismissed-projection sync pass.

    ``changed`` is True when the set of hidden identities changed, so callers
    can decide whether dismissed-visibility state may have drifted. A healed
    or terminalized index also counts as changed. ``healed`` is
    True when a corrupt index was quarantined and rebuilt during the
    sync; ``quarantined_path`` then points at the preserved corrupt copy.

    ``failure`` says why ``synced`` is False. ``dismissed_identities``,
    ``skipped_bundle_rows`` and ``reconcile`` describe a full sync that wrote
    the table: the identities it read, the bundles it could not index, and the
    core's counts for the session members.
    """

    synced: bool
    failure: str | None = None
    changed: bool = False
    healed: bool = False
    quarantined_path: Path | None = None
    dismissal_agent_session_rows_backfilled: int = 0
    dismissal_agent_session_rows_skipped_live_or_unknown: int = 0
    terminalized_active_rows: int = 0
    hidden_terminal_rows_retained: int = 0
    hidden_terminal_rows_pruned: int = 0
    dismissed_identities: int = 0
    skipped_bundle_rows: int = 0
    reconcile: AgentArtifactIndexDismissalReconcileWire | None = None


def _failed(reason: str) -> DismissedProjectionSyncReport:
    return DismissedProjectionSyncReport(synced=False, failure=reason)


def sync_dismissed_agent_artifact_index(
    dismissed: Iterable[AgentIdentityLike] | None = None,
    *,
    added: Iterable[AgentIdentityLike] | None = None,
    index_path: Path | str | None = None,
    force: bool = False,
    run_active_tier_maintenance: bool = True,
) -> bool:
    """Best-effort sync of dismissed identities into the SQLite artifact index.

    Bool-returning wrapper around
    :func:`sync_dismissed_agent_artifact_index_report` for callers that
    only care about success.
    """
    return sync_dismissed_agent_artifact_index_report(
        dismissed,
        added=added,
        index_path=index_path,
        force=force,
        run_active_tier_maintenance=run_active_tier_maintenance,
    ).synced


def sync_dismissed_agent_artifact_index_report(
    dismissed: Iterable[AgentIdentityLike] | None = None,
    *,
    added: Iterable[AgentIdentityLike] | None = None,
    index_path: Path | str | None = None,
    force: bool = False,
    run_active_tier_maintenance: bool = True,
) -> DismissedProjectionSyncReport:
    """Sync dismissed identities into the artifact index, reporting outcome.

    Callers persist their change to the dismissed-agents file first. This
    reads that file when the work begins, so a snapshot that waited in a queue
    cannot undo a newer kill or wipe. Passing ``dismissed`` and ``added``
    together asks for the quick form for a full set, which can also carry
    removals: it reads the bundle index but does not verify it against the
    archive. Every other call verifies the archive when the sources changed.

    Use :func:`update_dismissed_agent_artifact_index` when the exact added and
    removed identities are known.

    A corrupt index (e.g. ``database disk image is malformed``) is
    quarantined to ``<index>.corrupt-<UTC timestamp>``, rebuilt from
    source artifacts, and re-synced; transient lock errors never trigger
    that heal.
    """
    index = _resolve_index_path(index_path)
    if not index.is_file():
        return _failed(_INDEX_MISSING)

    verify_bundles = added is None or dismissed is None
    try:
        report = _sync_projection(index, verify_bundles=verify_bundles, force=force)
        if not run_active_tier_maintenance:
            return report
        return _run_active_tier_maintenance(index, report)
    except _CorruptArtifactIndexError:
        return _heal_corrupt_index_and_resync(index)


def update_dismissed_agent_artifact_index(
    *,
    added: Iterable[AgentIdentityLike] = (),
    removed: Iterable[AgentIdentityLike] = (),
    index_path: Path | str | None = None,
) -> DismissedProjectionSyncReport:
    """Apply one cleanup's or wipe's own dismissal changes to the index.

    The cost follows the size of the change, not of the archive. Unrelated
    identities stay as they are. It runs no active-tier maintenance.

    Persist the change first: ``added`` must already be in the dismissed-agents
    file, and each ``removed`` identity must be confirmed gone from that file,
    the bundle files and the bundle index. When the index has no verified
    starting table, or the change is ambiguous, this falls back to a full sync
    from those sources.

    ``synced`` is false when the index is missing, busy, or could not be
    synced. Only corruption quarantines and rebuilds the index.
    """
    index = _resolve_index_path(index_path)
    if not index.is_file():
        return _failed(_INDEX_MISSING)
    request = {
        "operation": "update",
        "added": _identities_to_json(identity_to_wire(row) for row in added),
        "removed": _identities_to_json(identity_to_wire(row) for row in removed),
    }
    if not request["added"] and not request["removed"]:
        return DismissedProjectionSyncReport(synced=True)
    try:
        result = _dismissal_operation(index, request)
        if result is None:
            return _failed(_INDEX_UNAVAILABLE)
        if result.needs_full_sync:
            return _sync_projection(index, verify_bundles=True, force=False)
        return _report_from_result(result)
    except _CorruptArtifactIndexError:
        return _heal_corrupt_index_and_resync(index)


def maintain_agent_artifact_index_active_tier(
    *,
    index_path: Path | str | None = None,
) -> DismissedProjectionSyncReport:
    """Retire stale active rows without syncing the dismissed projection.

    Can take several seconds on a large archive, so run it in the background.
    It reads no dismissed identities. Only corruption leads to a full sync,
    after the index was quarantined and rebuilt.
    """
    index = _resolve_index_path(index_path)
    if not index.is_file():
        return _failed(_INDEX_MISSING)
    try:
        return _run_active_tier_maintenance(
            index, DismissedProjectionSyncReport(synced=True)
        )
    except _CorruptArtifactIndexError:
        return _heal_corrupt_index_and_resync(index)


def _resolve_index_path(index_path: Path | str | None) -> Path:
    if index_path is None:
        return default_agent_artifact_index_path()
    return Path(index_path).expanduser()


def _sync_projection(
    index: Path,
    *,
    verify_bundles: bool,
    force: bool,
) -> DismissedProjectionSyncReport:
    """Run one full projection sync, raising on index corruption.

    The archive check comes first because it can take a minute. The sources and
    the index generation are read after it, and the core refuses the result if
    another writer changed the dismissals in between.
    """
    if not force:
        state = _dismissal_operation(index, {"operation": "state"})
        if state is None:
            return _failed(_INDEX_UNAVAILABLE)
        if _projection_is_current(state, require_verified=verify_bundles):
            return DismissedProjectionSyncReport(synced=True, changed=False)

    verification = (
        verify_dismissed_bundle_source()
        if verify_bundles
        else DismissedBundleVerification(ok=False)
    )
    for attempt in range(1, _MAX_SYNC_ATTEMPTS + 1):
        state = _dismissal_operation(index, {"operation": "state"})
        if state is None:
            return _failed(_INDEX_UNAVAILABLE)
        try:
            inputs = read_dismissed_projection_inputs()
        except (OSError, ValueError):
            log.warning("dismissed agents file is unreadable", exc_info=True)
            return _failed("the dismissed agents file is unreadable")
        if verify_bundles and not inputs.bundle_identities_known:
            # Replacing the table now would drop every bundle-only identity.
            log.warning("dismissed bundle index is unreadable; sync skipped")
            return _failed("the dismissed bundle index is unreadable")

        sources_unchanged = dismissed_projection_source_signatures() == (
            inputs.dismissed_agents_signature,
            inputs.dismissed_bundle_index_signature,
        )
        if not sources_unchanged and attempt < _MAX_SYNC_ATTEMPTS:
            continue
        result = _dismissal_operation(
            index,
            {
                "operation": "sync",
                "expected_generation": state.generation,
                "identities": _identities_to_json(inputs.identities),
                "complete": inputs.bundle_identities_known
                and (verification.ok or state.baseline_ready),
                # Without a proof the rows are used, and the next full sync
                # looks at the sources again.
                "projection": (
                    _projection_proof(
                        inputs,
                        verified=_bundles_are_verified(inputs, verification, state),
                    )
                    if sources_unchanged
                    else None
                ),
                "force": force,
            },
        )
        if result is None:
            return _failed(_INDEX_UNAVAILABLE)
        if not result.conflict:
            return replace(
                _report_from_result(result),
                dismissed_identities=len(inputs.identities),
                skipped_bundle_rows=verification.skipped_bundle_rows,
            )
    log.warning("agent artifact index dismissed sync lost %s races", _MAX_SYNC_ATTEMPTS)
    return _failed("other processes kept changing the dismissed agents")


def _dismissal_operation(
    index: Path,
    request: dict[str, object],
) -> AgentArtifactIndexDismissalResultWire | None:
    """Run one core dismissal operation, or return ``None`` when it failed.

    A busy lock is an ordinary failure. Only corruption raises, so the entry
    point can heal the index.
    """
    try:
        return update_agent_artifact_index_dismissals(index, request)
    except _INDEX_ERRORS as error:
        if _is_corruption_error(error):
            raise _CorruptArtifactIndexError from error
        log.debug(
            "agent artifact index dismissal %s failed",
            request["operation"],
            exc_info=True,
        )
        return None


def _report_from_result(
    result: AgentArtifactIndexDismissalResultWire,
) -> DismissedProjectionSyncReport:
    reconcile = result.reconcile
    return DismissedProjectionSyncReport(
        synced=True,
        changed=result.changed,
        dismissal_agent_session_rows_backfilled=(
            0 if reconcile is None else reconcile.rows_backfilled
        ),
        dismissal_agent_session_rows_skipped_live_or_unknown=(
            0 if reconcile is None else reconcile.rows_skipped_live_or_unknown
        ),
        reconcile=reconcile,
    )


def _heal_corrupt_index_and_resync(
    index: Path,
) -> DismissedProjectionSyncReport:
    """Quarantine a corrupt artifact index, rebuild it, and force a resync."""
    quarantined = _quarantine_corrupt_index(index)
    if quarantined is None:
        # Another process won the quarantine race (or the rename failed);
        # a missing index is skipped harmlessly, exactly like today.
        return _failed("the artifact index is corrupt and could not be moved aside")
    log.warning(
        "agent artifact index corrupt; quarantined to %s and rebuilding",
        quarantined,
    )
    try:
        rebuild_agent_artifact_index(index, default_agent_artifact_projects_root())
        report = _sync_projection(index, verify_bundles=True, force=True)
        report = _run_active_tier_maintenance(index, report)
    except (_CorruptArtifactIndexError, *_INDEX_ERRORS):
        log.exception("agent artifact index rebuild after quarantine failed")
        return replace(
            _failed("the corrupt artifact index could not be rebuilt"),
            healed=True,
            quarantined_path=quarantined,
        )
    return replace(report, changed=True, healed=True, quarantined_path=quarantined)


def _run_active_tier_maintenance(
    index: Path,
    report: DismissedProjectionSyncReport,
) -> DismissedProjectionSyncReport:
    """Drain stale no-marker rows from the active tier after startup sync."""
    try:
        update = terminalize_stale_active_agent_artifact_index_rows(
            index,
            default_agent_artifact_projects_root(),
            stale_after_seconds=_STALE_ACTIVE_TERMINALIZE_AFTER_SECONDS,
            max_rows=_STALE_ACTIVE_TERMINALIZE_MAX_ROWS,
            options=_LIFECYCLE_SCAN_OPTIONS,
        )
    except _INDEX_ERRORS as error:
        if _is_corruption_error(error):
            raise _CorruptArtifactIndexError from error
        log.debug("agent artifact index active-tier maintenance failed", exc_info=True)
        return report
    terminalized = update.rows_indexed
    pruned = update.hidden_terminal_rows_pruned
    retained = update.hidden_terminal_rows_retained
    log.debug(
        "agent artifact index terminalization examined=%s source_done=%s "
        "synthesized=%s skipped_live=%s skipped_claim=%s skipped_fresh=%s "
        "skipped_unknown=%s skipped_race=%s wrapped=%s",
        update.terminalization_rows_examined,
        update.terminalization_source_done_repairs,
        update.terminalization_synthesized_rows,
        update.terminalization_skipped_live,
        update.terminalization_skipped_claim,
        update.terminalization_skipped_fresh,
        update.terminalization_skipped_unknown,
        update.terminalization_skipped_race,
        update.terminalization_wrapped,
    )
    if terminalized <= 0 and pruned <= 0:
        return report
    return replace(
        report,
        changed=True,
        terminalized_active_rows=terminalized,
        hidden_terminal_rows_retained=retained,
        hidden_terminal_rows_pruned=pruned,
    )


def _quarantine_corrupt_index(index: Path) -> Path | None:
    """Atomically move a corrupt index aside; first renamer wins.

    The atomic rename doubles as the cross-process heal lock: a
    concurrent healer that loses the race sees a missing index and skips.
    At most one quarantine copy is kept. WAL sidecars are renamed next to
    the quarantined database instead of unlinked so live mappings are not
    invalidated inside the current process.
    """
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    quarantined = index.with_name(f"{index.name}.corrupt-{timestamp}")
    try:
        index.rename(quarantined)
    except OSError:
        log.debug("agent artifact index quarantine rename failed", exc_info=True)
        return None
    for sidecar_suffix in ("-wal", "-shm"):
        sidecar = Path(f"{index}{sidecar_suffix}")
        quarantined_sidecar = Path(f"{quarantined}{sidecar_suffix}")
        try:
            sidecar.rename(quarantined_sidecar)
        except FileNotFoundError:
            continue
        except OSError:
            log.debug("agent artifact index sidecar quarantine failed", exc_info=True)
    for stale in index.parent.glob(f"{index.name}.corrupt-*"):
        if stale == quarantined or stale.name.startswith(f"{quarantined.name}-"):
            continue
        try:
            stale.unlink()
        except OSError:
            log.debug("stale quarantine copy cleanup failed", exc_info=True)
    return quarantined


def _projection_is_current(
    state: AgentArtifactIndexDismissalResultWire,
    *,
    require_verified: bool,
) -> bool:
    """Return whether the stored proof still describes both sources."""
    proof = _parse_projection_proof(state.projection)
    if proof is None:
        return False
    agents_signature, bundle_signature = dismissed_projection_source_signatures()
    if proof.get("dismissed_agents_signature") != _json_signature(
        agents_signature
    ) or proof.get("dismissed_bundle_index_signature") != _json_signature(
        bundle_signature
    ):
        return False
    return not require_verified or (
        state.baseline_ready and proof.get("verified") is True
    )


def _bundles_are_verified(
    inputs: DismissedProjectionInputs,
    verification: DismissedBundleVerification,
    state: AgentArtifactIndexDismissalResultWire,
) -> bool:
    """Return whether an archive check covers exactly the bundle rows read."""
    signature = inputs.dismissed_bundle_index_signature
    if verification.ok:
        return signature == verification.signature
    # A quick sync keeps an earlier check when no bundle changed since.
    proof = _parse_projection_proof(state.projection)
    return (
        state.baseline_ready
        and proof is not None
        and proof.get("verified") is True
        and proof.get("dismissed_bundle_index_signature") == _json_signature(signature)
    )


def _parse_projection_proof(raw: str | None) -> dict[str, object] | None:
    if raw is None:
        return None
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if (
        not isinstance(value, dict)
        or value.get("version") != _DISMISSED_PROJECTION_META_VERSION
    ):
        return None
    return value


def _projection_proof(inputs: DismissedProjectionInputs, *, verified: bool) -> str:
    return json.dumps(
        {
            "version": _DISMISSED_PROJECTION_META_VERSION,
            "dismissed_agents_signature": _json_signature(
                inputs.dismissed_agents_signature
            ),
            "dismissed_bundle_index_signature": _json_signature(
                inputs.dismissed_bundle_index_signature
            ),
            "verified": verified,
            "projected_identity_count": len(inputs.identities),
            "synced_at": datetime.now(UTC).isoformat(),
        },
        sort_keys=True,
    )


def _json_signature(signature: tuple[int, ...] | None) -> list[int] | None:
    return list(signature) if signature is not None else None


def _identities_to_json(identities: Iterable[AgentCleanupIdentityWire]) -> object:
    return agent_cleanup_wire_to_json_dict(list(identities))


__all__ = [
    "DismissedProjectionSyncReport",
    "build_dismissed_agent_projection_inputs",
    "delete_agent_artifact_index_artifacts",
    "delete_agent_artifact_index_artifacts_bounded",
    "maintain_agent_artifact_index_active_tier",
    "read_agent_artifact_index_schema_status",
    "refresh_agent_artifact_index_if_schema_stale",
    "sync_dismissed_agent_artifact_index",
    "sync_dismissed_agent_artifact_index_report",
    "update_agent_artifact_index_for_marker_mutation",
    "update_dismissed_agent_artifact_index",
    "upsert_agent_artifact_index_artifacts",
]
