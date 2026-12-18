"""Observe published sidecar state and decide whether a request is fulfilled."""

from __future__ import annotations

from pathlib import Path

from sase._interruptions import PublicationDrainTimedOut
from sase.agents_sync.models import ProjectTarget
from sase.agents_sync.publication_outbox_models import (
    PUBLICATION_SCOPE_REVISION,
    AgentPublicationOutboxItem,
)
from sase.agents_sync.publication_validation import snapshot_path
from sase.agents_sync.publication_hoods import sharded_hood_root
from sase.agents_sync.v2_io import validate_component
from sase.agents_sync.v2_io import read_hood_snapshot
from sase.agents_sync.v2_models import SESSION_CONTAINER_KINDS, V2HoodSnapshot
from sase.core.agent_identity_facade import AgentOwnerIdentity
from sase.core.agent_publication_recovery import (
    PublicationCompletionDecision,
    decide_publication_request_completion,
)
from sase.sase_agent import agent_session_page_path


def publication_request_completion(
    target: ProjectTarget,
    item: AgentPublicationOutboxItem,
    owner: AgentOwnerIdentity,
) -> PublicationCompletionDecision:
    """Return the full completion decision for *item*.

    Callers that refuse a request should record
    :func:`publication_refusal_message` so the outbox names the real reason
    instead of a generic materialization failure.
    """

    return _publication_request_completion(target, item, owner)


def publication_refusal_message(
    item: AgentPublicationOutboxItem,
    decision: PublicationCompletionDecision,
) -> str:
    """Render the refusal error for a request the completion gate rejected."""

    return (
        f"agent publication for {item.global_agent!r} not acknowledged: "
        f"{decision.reason} (page {decision.required_page}, "
        f"scope {item.scope}, revision {item.primary_revision[:12]})"
    )


def stale_requested_revision_rows(
    target: ProjectTarget,
    items: tuple[AgentPublicationOutboxItem, ...],
    owner: AgentOwnerIdentity,
) -> tuple[AgentPublicationOutboxItem, ...]:
    """Return revision-scope rows absent from their published run's commits.

    Each returned row names a requested revision that no matching published
    run carries even though the required page exists, so the ack gate will
    keep refusing it until a `sase agent sync --repair-revisions` or
    `sase agent sync --repair-planner-scopes` report classifies it. The latter
    only changes rows with planner metadata or nearby planner-archive commit
    evidence. Snapshots that cannot be read are skipped, never counted.
    """

    stale: list[AgentPublicationOutboxItem] = []
    # Cache decoded authorities separately from per-item legacy-root membership so
    # an absent sibling never suppresses a later matching request in the same shard.
    authorities: dict[str, tuple[bool, V2HoodSnapshot | None]] = {}
    observed: dict[str, tuple[list[dict[str, object]], list[dict[str, object]]]] = {}
    for item in items:
        if item.scope != PUBLICATION_SCOPE_REVISION:
            continue
        cached = authorities.get(item.local_hood)
        if cached is None:
            cached = _read_exact_hood_snapshot(
                target.sidecar_path,
                owner,
                item.local_hood,
            )
            authorities[item.local_hood] = cached
        present, snapshot = cached
        authority_hood = item.local_hood
        if not present and (
            sharded_hood_root(item.local_hood) == "research"
            and item.local_hood != "research"
        ):
            legacy_cached = authorities.get("research")
            if legacy_cached is None:
                legacy_cached = _read_exact_hood_snapshot(
                    target.sidecar_path,
                    owner,
                    "research",
                )
                authorities["research"] = legacy_cached
            _, legacy_snapshot = legacy_cached
            if legacy_snapshot is not None and _snapshot_contains_request(
                legacy_snapshot, item
            ):
                snapshot = legacy_snapshot
                authority_hood = "research"
        if snapshot is None:
            continue
        if authority_hood not in observed:
            observed[authority_hood] = _completion_observations(snapshot)
        run_observations, container_observations = observed[authority_hood]
        decision = decide_publication_request_completion(
            global_agent=item.global_agent,
            local_agent=item.local_agent,
            primary_revision=item.primary_revision,
            pages=_completion_pages(target.sidecar_path, item),
            runs=run_observations,
            containers=container_observations,
            scope=item.scope,
        )
        if (
            not decision.fulfilled
            and decision.reason
            == "required page exists without the requested primary revision"
        ):
            stale.append(item)
    return tuple(stale)


def _publication_request_completion(
    target: ProjectTarget,
    item: AgentPublicationOutboxItem,
    owner: AgentOwnerIdentity,
) -> PublicationCompletionDecision:
    """Classify one request against validated snapshot identity and page paths."""

    snapshot = _load_request_snapshot(target.sidecar_path, owner, item.local_hood)
    run_observations: list[dict[str, object]] = []
    container_observations: list[dict[str, object]] = []
    if snapshot is not None:
        run_observations, container_observations = _completion_observations(snapshot)
    return decide_publication_request_completion(
        global_agent=item.global_agent,
        local_agent=item.local_agent,
        primary_revision=item.primary_revision,
        pages=_completion_pages(target.sidecar_path, item),
        runs=run_observations,
        containers=container_observations,
        scope=item.scope,
    )


def _completion_pages(
    repo: Path,
    item: AgentPublicationOutboxItem,
) -> list[dict[str, object]]:
    """Return the required-page observations for one request."""

    candidates = (
        f"agents/{item.global_agent}/README.md",
        agent_session_page_path(item.global_agent),
        f"families/{item.global_agent}.md",
    )
    return [
        {
            "path": path,
            "exists": _safe_sidecar_file(repo, path).is_file(),
        }
        for path in candidates
    ]


def _completion_observations(
    snapshot: V2HoodSnapshot,
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    """Return the run and container observations for one hood snapshot."""

    runs_by_id = {run.source_run_id: run for run in snapshot.runs}
    run_observations: list[dict[str, object]] = [
        {
            "global_name": run.global_name,
            "local_name": run.local_name,
            "commit_shas": [commit.sha for commit in run.commits],
            "has_prompt_file": any(kind == "prompt" for kind, _ref in run.files),
        }
        for run in snapshot.runs
    ]
    container_observations: list[dict[str, object]] = [
        {
            "kind": container.kind,
            "global_name": container.global_name,
            "member_global_names": [
                runs_by_id[member_id].global_name
                for member_id in container.member_source_run_ids
                if member_id in runs_by_id
            ],
            "commit_shas": [commit.sha for commit in container.commits],
        }
        for container in snapshot.containers
        if container.kind in SESSION_CONTAINER_KINDS
    ]
    return run_observations, container_observations


def snapshot_prompt_file_present(
    target: ProjectTarget,
    item: AgentPublicationOutboxItem,
    owner: AgentOwnerIdentity,
) -> bool | None:
    """Return whether the published run for *item* includes a prompt file.

    ``None`` means the snapshot or matching run is unavailable, so a missing
    local source cannot prove there was no prompt obligation.
    """

    snapshot = _load_request_snapshot(
        target.sidecar_path,
        owner,
        item.local_hood,
        item=item,
        allow_legacy_root=True,
    )
    if snapshot is None:
        return None
    matching = [
        run
        for run in snapshot.runs
        if run.global_name == item.global_agent or run.local_name == item.local_agent
    ]
    if not matching:
        session_members = [
            run
            for container in snapshot.containers
            if container.kind in SESSION_CONTAINER_KINDS
            and container.global_name == item.global_agent
            for run in snapshot.runs
            if run.source_run_id in container.member_source_run_ids
        ]
        matching = session_members
    if not matching:
        return None
    return any(kind == "prompt" for run in matching for kind, _ref in run.files)


def _read_exact_hood_snapshot(
    repo: Path,
    owner: AgentOwnerIdentity,
    local_hood: str,
) -> tuple[bool, V2HoodSnapshot | None]:
    """Read one exact hood snapshot, distinguishing absence from invalid disk state."""

    try:
        validate_component(local_hood, label="publication hood")
    except PublicationDrainTimedOut:
        raise
    except Exception:
        return True, None
    path = _safe_snapshot_path(repo, owner, local_hood)
    if path is None:
        return True, None
    if not (path.exists() or path.is_symlink()):
        return False, None
    if not path.is_file():
        return True, None
    try:
        snapshot = read_hood_snapshot(path)
    except PublicationDrainTimedOut:
        raise
    except Exception:
        # An invalid existing shard is authoritative evidence of a
        # publication problem; never hide it with the old root.
        return True, None
    if snapshot.owner != owner or snapshot.local_hood != local_hood:
        return True, None
    return True, snapshot


def _load_request_snapshot(
    repo: Path,
    owner: AgentOwnerIdentity,
    local_hood: str,
    *,
    item: AgentPublicationOutboxItem | None = None,
    allow_legacy_root: bool = False,
    legacy_roots: dict[str, V2HoodSnapshot | None] | None = None,
) -> V2HoodSnapshot | None:
    present, snapshot = _read_exact_hood_snapshot(repo, owner, local_hood)
    if present:
        return snapshot
    if not allow_legacy_root or item is None:
        return None
    if sharded_hood_root(local_hood) != "research" or local_hood == "research":
        return None
    root = "research"
    legacy_snapshot: V2HoodSnapshot | None
    if legacy_roots is not None and root in legacy_roots:
        legacy_snapshot = legacy_roots[root]
    else:
        _, legacy_snapshot = _read_exact_hood_snapshot(repo, owner, root)
        if legacy_roots is not None:
            legacy_roots[root] = legacy_snapshot
    if legacy_snapshot is None or not _snapshot_contains_request(legacy_snapshot, item):
        return None
    return legacy_snapshot


def _snapshot_contains_request(
    snapshot: V2HoodSnapshot,
    item: AgentPublicationOutboxItem,
) -> bool:
    if any(
        run.global_name == item.global_agent or run.local_name == item.local_agent
        for run in snapshot.runs
    ):
        return True
    return any(
        container.kind in SESSION_CONTAINER_KINDS
        and container.global_name == item.global_agent
        for container in snapshot.containers
    )


def _safe_snapshot_path(
    repo: Path,
    owner: AgentOwnerIdentity,
    hood: str,
) -> Path | None:
    """Return a canonical owner snapshot path without symlink components."""

    candidate = repo
    for part in snapshot_path(owner, hood).split("/"):
        candidate = candidate / part
        if candidate.is_symlink():
            return None
    if not candidate.resolve(strict=False).is_relative_to(repo.resolve(strict=False)):
        return None
    return candidate


def _safe_sidecar_file(repo: Path, relative: str) -> Path:
    root = repo.resolve(strict=False)
    candidate = (root / relative).resolve(strict=False)
    if not candidate.is_relative_to(root):
        return root / "__unsafe__"
    return candidate


__all__ = [
    "publication_refusal_message",
    "publication_request_completion",
    "snapshot_prompt_file_present",
    "stale_requested_revision_rows",
]
