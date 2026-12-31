"""Dismissed-identity inputs for artifact-index lifecycle maintenance."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from sase.core.agent_cleanup_wire import AgentCleanupIdentityWire
from sase.core.agent_artifact_index_lifecycle_common import (
    AgentIdentityLike,
    DismissedAgentsSignature,
    DismissedBundleIndexSignature,
    DismissedProjectionInputs,
)

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class DismissedBundleVerification:
    """Outcome of comparing the bundle index with every bundle file.

    ``signature`` is the index version that the check covers. A later
    signature means somebody wrote the index since.
    """

    ok: bool
    signature: DismissedBundleIndexSignature = None
    skipped_bundle_rows: int = 0


def dismissed_projection_source_signatures() -> tuple[
    DismissedAgentsSignature,
    DismissedBundleIndexSignature,
]:
    """Return the cheap versions of both dismissed-identity sources."""
    from sase.ace.dismissed_agents import (
        dismissed_agents_file_signature,
        dismissed_bundle_index_signature,
    )

    return dismissed_agents_file_signature(), dismissed_bundle_index_signature()


def verify_dismissed_bundle_source() -> DismissedBundleVerification:
    """Check the bundle index against every bundle, rebuilding it if needed.

    This reads the whole archive and can take a minute. Never hold an index
    transaction across it.
    """
    from sase.ace.dismissed_agents import (
        dismissed_bundle_index_signature,
        rebuild_dismissed_bundle_index,
        verify_dismissed_bundle_index,
    )

    signature = dismissed_bundle_index_signature()
    skipped_bundle_rows = 0
    try:
        if not bool(verify_dismissed_bundle_index().get("ok", False)):
            _, skipped_bundle_rows = rebuild_dismissed_bundle_index()
            signature = dismissed_bundle_index_signature()
    except (OSError, RuntimeError, ValueError):
        log.debug("dismissed bundle index verification failed", exc_info=True)
        return DismissedBundleVerification(ok=False)
    return DismissedBundleVerification(
        ok=signature is not None,
        signature=signature,
        skipped_bundle_rows=skipped_bundle_rows,
    )


def read_dismissed_projection_inputs(
    *,
    skipped_bundle_rows: int = 0,
) -> DismissedProjectionInputs:
    """Read both dismissed-identity sources as they are on disk now.

    The signatures are taken before the reads. If a source changes during a
    read, its stored signature is already out of date and a later sync looks
    again.

    Raises:
        OSError: If the dismissed-agents file could not be read.
        ValueError: If the dismissed-agents file is damaged.
    """
    from sase.ace.dismissed_agents import dismissed_bundles_dir, read_dismissed_agents
    from sase.ace.dismissed_bundle_index import query_summary_identities

    agents_signature, bundle_signature = dismissed_projection_source_signatures()
    identities = {identity_to_wire(identity) for identity in read_dismissed_agents()}
    bundle_identities = query_summary_identities(dismissed_bundles_dir())
    identities.update(
        identity_to_wire(identity) for identity in bundle_identities or ()
    )
    return DismissedProjectionInputs(
        identities=sorted(
            identities,
            key=lambda row: (row.agent_type, row.cl_name, row.raw_suffix or ""),
        ),
        dismissed_agents_signature=agents_signature,
        dismissed_bundle_index_signature=bundle_signature,
        bundle_identities_known=bundle_identities is not None,
        skipped_bundle_rows=skipped_bundle_rows,
    )


def build_dismissed_agent_projection_inputs() -> DismissedProjectionInputs:
    """Verify the bundle index, then read both dismissed-identity sources."""
    verification = verify_dismissed_bundle_source()
    return read_dismissed_projection_inputs(
        skipped_bundle_rows=verification.skipped_bundle_rows
    )


def identity_to_wire(identity: AgentIdentityLike) -> AgentCleanupIdentityWire:
    agent_type, cl_name, raw_suffix = identity
    return AgentCleanupIdentityWire(
        agent_type=str(getattr(agent_type, "value", agent_type)),
        cl_name=str(cl_name),
        raw_suffix=None if raw_suffix is None else str(raw_suffix),
    )
