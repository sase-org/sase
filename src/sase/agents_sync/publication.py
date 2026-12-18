"""Public API for targeted and full owner-sharded hood publication."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from sase._interruptions import PublicationDrainTimedOut
from sase.agents_sync.git import GitRunner, run_git
from sase.agents_sync.inventory import (
    ProjectHoodInventory,
    build_project_hood_inventory,
)
from sase.agents_sync.io import AgentsSyncFormatError, AgentsSyncRepositoryFormatError
from sase.agents_sync.models import ProjectTarget
from sase.agents_sync.publication_planning import (
    migration_repository_error,
    plan_hoods,
    plan_targeted_hoods,
)
from sase.agents_sync.publication_hoods import publication_hood
from sase.agents_sync.publication_timing import DrainTiming
from sase.agents_sync.v2_io import (
    MAX_PAYLOAD_BYTES,
    apply_payload_atomic,
    apply_payload_batched_atomic,
)
from sase.agents_sync.v2_models import V2PublicationCounts
from sase.core.agent_identity_facade import (
    AgentIdentitySnapshot,
    AgentOwnerIdentity,
    normalize_agent_archive_name,
    normalize_owned_agent_name,
)
from sase.sase_agent import SaseAgentRef, sase_agent_ref_for_name


def publish_agent_hood(
    target: ProjectTarget,
    repo_root: Path,
    committing_agent: str,
    *,
    identity: AgentIdentitySnapshot | None = None,
    inventory: ProjectHoodInventory | None = None,
    git_runner: GitRunner = run_git,
    drain_timing: DrainTiming | None = None,
) -> V2PublicationCounts:
    """Refresh exactly the committing sase agent's complete publication hood.

    ``committing_agent`` names a sase agent: either a solo agent, which is
    also a run, or a session container, which never is. Both spellings are
    accepted deliberately, and a concrete agent-turn name is still tolerated
    for legacy callers.
    """

    snapshot = identity or AgentIdentitySnapshot.current()
    owner = _owner(snapshot)
    local_name = normalize_agent_archive_name(
        normalize_owned_agent_name(committing_agent, snapshot)
    )
    agent_ref: SaseAgentRef = sase_agent_ref_for_name(local_name, snapshot)
    hood = publication_hood(agent_ref.local_name, snapshot)
    project_inventory = inventory or build_project_hood_inventory(
        target,
        snapshot,
        git_runner=git_runner,
        requested_hoods=frozenset({hood}),
    )
    if agent_ref.is_agent_session:
        # An agent-session sase agent is a container, not a run, so only its hood
        # decides whether there is anything to publish.
        publishable = bool(project_inventory.hood_runs(hood))
    else:
        publishable = any(
            run.local_name == local_name for run in project_inventory.runs
        ) or bool(project_inventory.hood_runs(hood))
    if not publishable:
        # Load-bearing message: publication queue retirement matches on it.
        raise AgentsSyncFormatError(f"hood {hood!r} has no publishable runs")
    return _publish_hoods(
        target,
        repo_root,
        project_inventory,
        (hood,),
        owner,
        targeted=True,
        drain_timing=drain_timing,
    )


def reconcile_agent_hoods(
    target: ProjectTarget,
    repo_root: Path,
    *,
    identity: AgentIdentitySnapshot | None = None,
    inventory: ProjectHoodInventory | None = None,
    git_runner: GitRunner = run_git,
    batch_budget_bytes: int = MAX_PAYLOAD_BYTES,
    requested_hoods: Iterable[str] = (),
) -> V2PublicationCounts:
    """Publish eligible hoods and requested linked hoods with local runs."""

    snapshot = identity or AgentIdentitySnapshot.current()
    owner = _owner(snapshot)
    project_inventory = inventory or build_project_hood_inventory(
        target, snapshot, git_runner=git_runner
    )
    eligible = set(project_inventory.eligible_hoods())
    eligible.update(
        hood for hood in requested_hoods if project_inventory.hood_runs(hood)
    )
    return _publish_hoods(
        target,
        repo_root,
        project_inventory,
        tuple(sorted(eligible)),
        owner,
        batch_budget_bytes=batch_budget_bytes,
        bounded_apply=True,
    )


def _publish_hoods(
    target: ProjectTarget,
    repo_root: Path,
    inventory: ProjectHoodInventory,
    hoods: tuple[str, ...],
    owner: AgentOwnerIdentity,
    *,
    batch_budget_bytes: int = MAX_PAYLOAD_BYTES,
    bounded_apply: bool = False,
    targeted: bool = False,
    drain_timing: DrainTiming | None = None,
) -> V2PublicationCounts:
    if targeted:
        payload, counts = plan_targeted_hoods(
            target,
            repo_root,
            inventory,
            hoods,
            owner,
            drain_timing=drain_timing,
        )
    else:
        payload, counts = plan_hoods(
            target,
            repo_root,
            inventory,
            hoods,
            owner,
        )

    def apply() -> None:
        try:
            _apply_payload(
                repo_root,
                payload,
                counts,
                bounded_apply=bounded_apply,
                batch_budget_bytes=batch_budget_bytes,
            )
        except PublicationDrainTimedOut:
            raise
        except AgentsSyncRepositoryFormatError as exc:
            if counts.legacy_migrated:
                raise migration_repository_error(target, exc) from exc
            raise
        except Exception as exc:
            if counts.legacy_migrated:
                raise migration_repository_error(target, exc) from exc
            raise

    if drain_timing is not None and counts.legacy_migrated:
        previous_stage = drain_timing.stage
        try:
            with drain_timing.record_stage("research_migration_apply"):
                apply()
        finally:
            drain_timing.stage = previous_stage
    else:
        apply()
    return counts


def _apply_payload(
    repo_root: Path,
    payload: dict[str, bytes],
    counts: V2PublicationCounts,
    *,
    bounded_apply: bool,
    batch_budget_bytes: int,
) -> None:
    if bounded_apply:
        apply_payload_batched_atomic(
            repo_root,
            payload,
            batch_budget_bytes=batch_budget_bytes,
            deletions=counts.deleted_paths,
        )
    else:
        apply_payload_atomic(repo_root, payload, deletions=counts.deleted_paths)


def _owner(identity: AgentIdentitySnapshot) -> AgentOwnerIdentity:
    if identity.owner is None:
        raise AgentsSyncFormatError("v2 publication requires an owner identity")
    return identity.owner


# Explicit aliases for callers that prefer the plan's terminology.
publish_targeted_hood = publish_agent_hood
reconcile_all_hoods = reconcile_agent_hoods


__all__ = [
    "publish_agent_hood",
    "publish_targeted_hood",
    "reconcile_agent_hoods",
    "reconcile_all_hoods",
]
