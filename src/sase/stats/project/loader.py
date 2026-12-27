"""The single project statistics load path used by CLI and TUI workers."""

from collections.abc import Collection
from contextlib import nullcontext
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from sase.config import get_local_machine_name
from sase.core.agent_artifact_index_lock import agent_artifact_index_operation_lock
from sase.core.project_stats_facade import query_project_stats
from sase.vcs_log.fetch_cache import recorded_fetch_times

from .models import ProjectStatsRepoCheck
from .query import (
    ALL_FACETS,
    ProjectStatsFacet,
    ProjectStatsQuery,
    ProjectStatsUnavailableError,
)
from .request import ProjectStatsRequest, build_project_stats_request
from .view import ProjectStatsView, build_project_stats_view

_ORIGIN_REF_PREFIX = "refs/remotes/"
_ORIGIN_HEAD = "origin/HEAD"


def prepare_project_stats(
    query: ProjectStatsQuery,
    *,
    facets: Collection[ProjectStatsFacet] = ALL_FACETS,
    now: datetime | None = None,
) -> ProjectStatsRequest:
    """Resolve projects and repos once, so a caller can refresh them first."""
    current = now or datetime.now(UTC)
    try:
        return build_project_stats_request(
            query, facets=facets, now_ts=int(current.timestamp())
        )
    except (ImportError, AttributeError, OSError, RuntimeError) as exc:
        raise ProjectStatsUnavailableError(str(exc)) from exc


def load_project_stats(
    query: ProjectStatsQuery,
    *,
    facets: Collection[ProjectStatsFacet] = ALL_FACETS,
    now: datetime | None = None,
    machine: str | None = None,
    request: ProjectStatsRequest | None = None,
) -> ProjectStatsView:
    """Read local sources off-thread and preserve partial measurements.

    ``request`` is an already prepared setup pass for the same query and facets.
    """
    current = now or datetime.now(UTC)
    if request is None:
        request = prepare_project_stats(query, facets=facets, now=current)
    try:
        # Core also reads runs to select disabled and unregistered projects.
        needs_runs = (
            "runs" in facets
            or request.data["include_run_only_projects"]
            or any(
                project["selection"] == "if_runs"
                for project in request.data["projects"]
            )
        )
        with agent_artifact_index_operation_lock() if needs_runs else nullcontext():
            data = query_project_stats(request.data)
    except (ImportError, AttributeError, OSError, RuntimeError) as exc:
        raise ProjectStatsUnavailableError(str(exc)) from exc
    if _all_sources_failed(data, facets):
        raise ProjectStatsUnavailableError(
            "No project statistics source could be measured: "
            + "; ".join(issue["message"] for issue in data["issues"])
        )
    view = build_project_stats_view(
        data,
        query,
        machine=machine
        if machine is not None
        else (get_local_machine_name() or "unknown"),
        generated_at=current.astimezone(UTC).isoformat(),
        timezone=request.data["timezone"],
        facets=facets,
        display_snapshot=request.refs.display_snapshot,
        issues=request.issues,
    )
    return replace(view, repo_checks=_repo_checks(view, request))


def _repo_checks(
    view: ProjectStatsView, request: ProjectStatsRequest
) -> tuple[ProjectStatsRepoCheck, ...]:
    """Date each shown code repo by its newest recorded check or plain fetch."""
    paths = {
        (project["key"], repo["id"]): repo["path"]
        for project in request.data["projects"]
        for repo in project.get("code_repos") or ()
    }
    # A targeted fetch never touches FETCH_HEAD, so the cache carries its time.
    pairs: dict[tuple[str, str], list[tuple[str, str]]] = {}
    fetch_heads: dict[tuple[str, str], int] = {}
    for project in view.projects:
        for repo in project.repos:
            member = (project.key, repo.id)
            path = paths.get(member)
            if path is None:
                continue
            refs = [_ORIGIN_HEAD]
            if repo.ref is not None:
                if repo.ref.name.startswith(f"{_ORIGIN_REF_PREFIX}origin/"):
                    refs.append(repo.ref.name.removeprefix(_ORIGIN_REF_PREFIX))
                if repo.ref.fetched_at is not None:
                    fetch_heads[member] = repo.ref.fetched_at
            pairs[member] = [(path, ref) for ref in refs]
    recorded = recorded_fetch_times(
        {pair for member in pairs.values() for pair in member}
    )
    checks = []
    for member, wanted in pairs.items():
        stamps = [recorded[pair] for pair in wanted if pair in recorded]
        if member in fetch_heads:
            stamps.append(fetch_heads[member])
        if stamps:
            checks.append(ProjectStatsRepoCheck(*member, checked_at=int(max(stamps))))
    return tuple(checks)


def _all_sources_failed(
    data: dict[str, Any], facets: Collection[ProjectStatsFacet]
) -> bool:
    if not data["issues"]:
        return False
    portfolio = data["portfolio"]
    output = portfolio.get("output")
    if "output" in facets and output is not None:
        if (
            output.get("commits") is not None
            or output.get("plans_committed") is not None
        ):
            return False
    code = portfolio.get("code")
    if "code" in facets and code is not None and code.get("repos_measured", 0) > 0:
        return False
    if "runs" in facets and portfolio.get("runs") is not None:
        return False
    # Metadata-only record snapshots are measurements too.
    return not any(
        repo.get("snapshot") is not None
        for project in data["projects"]
        for repo in project["repos"]
    )
