"""Versioned JSON envelope shared by every ``sase stats`` view."""

from __future__ import annotations

import importlib.metadata
from collections.abc import Mapping
from typing import Any

import sase
from sase.stats.project.models import ProjectStatsFreshness, ProjectStatsTiming
from sase.stats.project.view import ProjectStatsView

PROJECT_STATS_SCHEMA = "sase.stats.project"
USAGE_STATS_SCHEMA = "sase.stats.usage"
STATS_ENVELOPE_SCHEMA_VERSION = 1


def _build_stats_envelope(
    *,
    schema: str,
    generated_at: str,
    machine: str,
    query: Mapping[str, Any],
    versions: Mapping[str, Any],
    data: Mapping[str, Any],
    extras: Mapping[str, Any] | None = None,
    schema_version: int = STATS_ENVELOPE_SCHEMA_VERSION,
) -> dict[str, Any]:
    """Build one additive-only stats envelope. ``data`` is stored verbatim.

    ``extras`` are host-side facts that sit beside ``data``, never inside it.
    """
    return {
        "schema": schema,
        "schema_version": schema_version,
        "generated_at": generated_at,
        "machine": machine,
        "query": dict(query),
        "versions": dict(versions),
        "data": data,
        **(extras or {}),
    }


def project_stats_envelope(
    view: ProjectStatsView, timing: ProjectStatsTiming | None = None
) -> dict[str, Any]:
    """Wrap a Projects report in the shared stats envelope."""
    query = view.query
    extras: dict[str, Any] = {}
    if view.freshness is not None:
        extras["freshness"] = _freshness_payload(view.freshness)
    if timing is not None:
        extras["timing"] = _timing_payload(timing)
    return _build_stats_envelope(
        schema=PROJECT_STATS_SCHEMA,
        generated_at=view.generated_at,
        machine=view.machine,
        query={
            "projects": [project.key for project in view.projects],
            "range": {
                "preset": query.preset,
                "start_ts": query.range.start_ts,
                "end_ts": query.range.end_ts,
                "label": query.range.display_label,
            },
            "timezone": view.timezone,
            "group_by": view.effective_group_by,
        },
        versions=stats_runtime_versions(view),
        data=view.data,
        extras=extras,
    )


def _freshness_payload(freshness: ProjectStatsFreshness) -> dict[str, Any]:
    return {
        "status": freshness.status,
        "repos": [
            {
                "repo": repo.repo,
                "projects": list(repo.projects),
                "branch": repo.branch,
                "status": repo.status,
                "remote_commit": repo.remote_commit,
                "counted_commit": repo.counted_commit,
                "last_checked_at": repo.last_checked_at,
                "reason": repo.reason,
            }
            for repo in freshness.repos
        ],
    }


def _timing_payload(timing: ProjectStatsTiming) -> dict[str, Any]:
    check = timing.check_tenths
    return {
        "total_seconds": timing.total_tenths / 10,
        "setup_seconds": timing.setup_tenths / 10,
        "check_seconds": None if check is None else check / 10,
        "measure_seconds": timing.measure_tenths / 10,
    }


def usage_stats_envelope(view: object) -> dict[str, Any]:
    """Wrap a Usage report in the shared stats envelope.

    The payload carries no merged multi-window percentage field: per-window
    percentages stay nested under each provider window and missing bucket
    values remain ``null``. ``project_filter_applied`` is always ``False``
    because Usage ignores the project filter by design.
    """
    from sase.stats.usage.models import UsageStatsView

    assert isinstance(view, UsageStatsView)
    query = view.query
    return _build_stats_envelope(
        schema=USAGE_STATS_SCHEMA,
        generated_at=view.generated_at,
        machine=view.machine,
        query={
            "providers": list(query.providers)
            or [
                item.get("provider")
                for item in view.data.get("providers", [])
                if isinstance(item, dict)
            ],
            "windows": list(query.windows),
            "range": {
                "preset": query.preset,
                "start_ts": query.range.start_ts,
                "end_ts": query.range.end_ts,
                "label": query.range.display_label,
            },
            "timezone": view.timezone,
            "group_by": view.group_by,
            "drilldown_provider": view.drilldown_provider,
            "project_filter_applied": False,
        },
        versions=stats_runtime_versions(),
        data=view.data,
    )


def stats_runtime_versions(
    view: ProjectStatsView | None = None,
) -> dict[str, Any]:
    """Host, core, and metric-policy versions stamped on every envelope."""
    metric_policy = 1
    if view is not None:
        try:
            metric_policy = int(view.data.get("metric_policy_version") or 1)
        except Exception:
            metric_policy = 1
    return {
        "sase": str(sase.__version__),
        "sase_core": _sase_core_version(),
        "metric_policy": metric_policy,
    }


def _sase_core_version() -> str:
    try:
        return importlib.metadata.version("sase-core-rs")
    except importlib.metadata.PackageNotFoundError:
        return "unknown"


__all__ = [
    "PROJECT_STATS_SCHEMA",
    "STATS_ENVELOPE_SCHEMA_VERSION",
    "USAGE_STATS_SCHEMA",
    "project_stats_envelope",
    "stats_runtime_versions",
    "usage_stats_envelope",
]
