"""Match ``sase repo`` references to configured repository records."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from sase._git_worktree import worktree_origin
from sase.core.repository_resolution_facade import resolve_repository_reference
from sase.repo_inventory import RepoInventory, RepoRecord

from ._repo_handler_collisions import (
    external_collision_error,
    external_collision_paths,
)
from ._repo_handler_support import (
    RepoOpenResolutionError,
    record_belongs_to_host_project,
)
from .workspace_handler_context import ProjectContext


_CONFIGURED_REPO_KINDS = {"primary", "sidecar", "linked"}


@dataclass(frozen=True)
class RepoMatchResolution:
    """Configured repository match plus open-time presentation facts."""

    record: RepoRecord | None
    requested: str
    match_reason: str | None = None
    requested_identity: dict[str, object] | None = None
    external_collision_paths: tuple[str, ...] = ()


def match_repo_record(
    name: str,
    *,
    host_ctx: ProjectContext,
    inventory: RepoInventory,
    workspace_num: int = 0,
) -> RepoRecord | None:
    """Return a configured inventory match without guessing."""

    return resolve_repo_record(
        name,
        host_ctx=host_ctx,
        inventory=inventory,
        workspace_num=workspace_num,
    ).record


def resolve_repo_record(
    name: str,
    *,
    host_ctx: ProjectContext,
    inventory: RepoInventory,
    workspace_num: int = 0,
    external_project: Mapping[str, object] | None = None,
) -> RepoMatchResolution:
    """Return a configured inventory match without guessing.

    Materialized external rows are intentionally excluded: they re-enter the
    external resolver so reopen semantics never run the linked-repo cleaner.
    """

    requested = name.strip()
    configured = [
        record
        for record in inventory.records
        if record_belongs_to_host_project(record, host_ctx)
        and record.kind in _CONFIGURED_REPO_KINDS
    ]

    records_by_id = {str(index): record for index, record in enumerate(configured)}
    exact_decision = resolve_repository_reference(
        {
            "requested": requested,
            "candidates": [
                _repo_resolution_candidate(
                    record,
                    record_id=str(index),
                    host_ctx=host_ctx,
                    workspace_num=workspace_num,
                    include_remotes=False,
                )
                for index, record in enumerate(configured)
            ],
        }
    )
    exact_match = _record_from_resolution(
        requested,
        exact_decision,
        records_by_id=records_by_id,
    )
    if exact_match is not None:
        return RepoMatchResolution(
            record=exact_match,
            requested=requested,
            match_reason=_match_reason(exact_decision),
            requested_identity=_requested_identity(exact_decision),
        )
    if exact_decision.get("requested_identity") is None and external_project is None:
        return RepoMatchResolution(record=None, requested=requested)

    remote_request: dict[str, object] = {
        "requested": requested,
        "candidates": [
            _repo_resolution_candidate(
                record,
                record_id=str(index),
                host_ctx=host_ctx,
                workspace_num=workspace_num,
                include_remotes=True,
            )
            for index, record in enumerate(configured)
        ],
    }
    if external_project is not None:
        remote_request["external_project"] = _external_project_wire(external_project)

    remote_decision = resolve_repository_reference(remote_request)
    remote_match = _record_from_resolution(
        requested,
        remote_decision,
        records_by_id=records_by_id,
    )
    if remote_match is not None:
        collision_paths = external_collision_paths(
            requested,
            remote_decision,
            configured_repo=remote_match,
            inventory=inventory,
            host_ctx=host_ctx,
            workspace_num=workspace_num,
            external_project=external_project,
        )
        if collision_paths and remote_match.kind != "linked":
            raise external_collision_error(
                requested,
                configured_repo=remote_match,
                workspace_num=workspace_num,
                collision_paths=collision_paths,
            )
        return RepoMatchResolution(
            record=remote_match,
            requested=requested,
            match_reason=_match_reason(remote_decision),
            requested_identity=_requested_identity(remote_decision),
            external_collision_paths=collision_paths,
        )

    return RepoMatchResolution(record=None, requested=requested)


def _record_from_resolution(
    requested: str,
    decision: dict[str, object],
    *,
    records_by_id: dict[str, RepoRecord],
) -> RepoRecord | None:
    status = decision.get("status")
    if status == "matched":
        matched_id = decision.get("matched_id")
        if isinstance(matched_id, str) and matched_id in records_by_id:
            return records_by_id[matched_id]
        raise RepoOpenResolutionError(
            f"Repo resolver returned unknown candidate id for '{requested}'"
        )
    if status == "ambiguous":
        candidate_ids = decision.get("candidate_ids")
        if not isinstance(candidate_ids, Sequence) or isinstance(
            candidate_ids, str | bytes | bytearray
        ):
            candidate_ids = []
        matches = [
            records_by_id[candidate_id]
            for candidate_id in candidate_ids
            if isinstance(candidate_id, str) and candidate_id in records_by_id
        ]
        raise ambiguous_repo_error(requested, matches)
    return None


def _match_reason(decision: Mapping[str, object]) -> str | None:
    reason = decision.get("match_reason")
    return reason if isinstance(reason, str) and reason else None


def _requested_identity(
    decision: Mapping[str, object],
) -> dict[str, object] | None:
    identity = decision.get("requested_identity")
    return identity if isinstance(identity, dict) else None


def _external_project_wire(
    external_project: Mapping[str, object],
) -> dict[str, object]:
    remote_urls = external_project.get("remote_urls", ())
    if isinstance(remote_urls, str | bytes | bytearray):
        remote_values: Sequence[object] = ()
    elif isinstance(remote_urls, Sequence):
        remote_values = remote_urls
    else:
        remote_values = ()
    primary_path = external_project.get("primary_path")
    return {
        "primary_path": str(primary_path) if primary_path is not None else None,
        "remote_urls": [str(remote_url) for remote_url in remote_values],
    }


def _repo_resolution_candidate(
    record: RepoRecord,
    *,
    record_id: str,
    host_ctx: ProjectContext,
    workspace_num: int,
    include_remotes: bool,
) -> dict[str, object]:
    aliases = []
    if record.slug:
        aliases.append(record.slug)
    if record.kind == "primary":
        aliases.append(host_ctx.project_name)

    return {
        "id": record_id,
        "name": record.name,
        "kind": record.kind,
        "path": record.path,
        "aliases": aliases,
        "remote_urls": (
            _record_remote_urls(record, workspace_num=workspace_num)
            if include_remotes
            else []
        ),
    }


def _record_remote_urls(
    record: RepoRecord,
    *,
    workspace_num: int,
) -> list[str]:
    urls: list[str] = []
    if record.remote_url:
        urls.append(record.remote_url)
        if record.kind == "sidecar":
            return _dedupe(urls)

    probe_path = _remote_probe_path(record, workspace_num)
    if probe_path is None:
        return _dedupe(urls)
    origin = worktree_origin(probe_path)
    if origin:
        urls.append(origin)
    return _dedupe(urls)


def _remote_probe_path(record: RepoRecord, workspace_num: int) -> str | None:
    selected = record.clone_for_workspace(workspace_num)
    if selected is not None and selected.exists:
        return selected.path
    primary = record.clone_for_workspace(0)
    if primary is not None and primary.exists:
        return primary.path
    if Path(record.path).is_dir():
        return record.path
    return None


def _dedupe(values: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    deduped: list[str] = []
    for value in values:
        normalized = value.strip()
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        deduped.append(normalized)
    return deduped


def ambiguous_repo_error(
    requested: str,
    matches: list[RepoRecord],
) -> RepoOpenResolutionError:
    candidates = ", ".join(
        f"{record.kind} '{record.name}' ({record.path})" for record in matches
    )
    return RepoOpenResolutionError(
        f"Repo name '{requested}' is ambiguous: {candidates}. "
        "Pass one of the listed paths as the repo argument to select it."
    )
