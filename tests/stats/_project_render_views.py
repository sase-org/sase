"""Portfolio and view builders for project render fixtures."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta

from sase.project_display_names import ProjectDisplaySnapshot
from sase.stats.project.models import (
    ProjectStatsFreshness,
    ProjectStatsRepoCheck,
    ProjectStatsRepoFreshness,
)
from sase.stats.project.query import ProjectStatsQuery
from sase.stats.project.view import ProjectStatsView, build_project_stats_view
from sase.stats.ranges import StatsRange
from tests.stats._project_render_base import (
    MACHINE,
    NOW_TS,
    RANGE,
    TZ,
    code,
    coverage,
    models,
    output,
    pace_block,
    repo,
    runs,
)
from tests.stats._project_render_projects import bob_project, sase_project


def portfolio(projects: list[dict]) -> dict:
    commits = sum(
        (project.get("output") or {}).get("commits") or 0 for project in projects
    )
    plans = 0
    for project in projects:
        value = (project.get("output") or {}).get("plans_committed")
        if value:
            plans += value
    project_models = []
    for project in projects:
        project_models.extend(project.get("models") or [])
    collapsed: dict[tuple, dict] = {}
    for row in project_models:
        key = (row["kind"], row.get("provider"), row.get("model"))
        current = collapsed.setdefault(
            key,
            {
                **row,
                "commits": 0,
                "plans": 0,
                "plans_epic": 0,
                "plans_tale": 0,
            },
        )
        current["commits"] += row.get("commits") or 0
        current["plans"] += row.get("plans") or 0
        current["plans_epic"] += row.get("plans_epic") or 0
        current["plans_tale"] += row.get("plans_tale") or 0
    code_lines = sum(
        (project.get("code") or {}).get("code_lines") or 0 for project in projects
    )
    test_lines = sum(
        (project.get("code") or {}).get("test_lines") or 0 for project in projects
    )
    code_files = sum(
        (project.get("code") or {}).get("code_files") or 0 for project in projects
    )
    merged_languages: dict[str, dict] = {}
    for project in projects:
        for row in (project.get("code") or {}).get("languages") or []:
            current = merged_languages.setdefault(
                row["name"], {"name": row["name"], "files": 0, "lines": 0}
            )
            current["lines"] += row["lines"]
            current["files"] += row["files"]
    # Deduplicate repos shared by several projects: totals count each once.
    seen: dict[str, int] = {}
    for project in projects:
        for repo_row in project.get("repos") or []:
            if repo_row.get("tier") != "code":
                continue
            snapshot = repo_row.get("snapshot")
            if snapshot is None:
                continue
            repo_id = repo_row.get("id")
            seen[repo_id] = seen.get(repo_id, 0) + 1
    shared_ids = {repo_id for repo_id, count in seen.items() if count > 1}
    shared_lines = 0
    shared_files = 0
    shared_languages: dict[str, dict] = {}
    if len(projects) > 1 and shared_ids:
        for project in projects:
            for repo_row in project.get("repos") or []:
                if repo_row.get("id") not in shared_ids:
                    continue
                snapshot = repo_row.get("snapshot")
                if snapshot is None:
                    continue
                # Count each shared repo once: subtract every duplicate occurrence
                # after the first.
                key = repo_row.get("id")
                # Track occurrences across projects; first occurrence stays.
                shared_ids_seen = shared_languages.setdefault(
                    "_seen",
                    {},  # type: ignore[dict-item]
                )
                if key in shared_ids_seen:
                    for lang in snapshot.get("languages") or []:
                        if lang["name"] in merged_languages:
                            merged_languages[lang["name"]]["lines"] -= lang["lines"]
                            merged_languages[lang["name"]]["files"] -= lang["files"]
                    role_counts = snapshot.get("role_counts") or []
                    repo_total = sum(
                        row["lines"]
                        for row in role_counts
                        if row["role"] in ("source", "tests")
                    )
                    repo_files = sum(
                        row["files"]
                        for row in role_counts
                        if row["role"] in ("source", "tests")
                    )
                    code_lines -= repo_total
                    code_files -= repo_files
                    shared_lines += repo_total
                    shared_files += repo_files
                shared_ids_seen[key] = True
        # Drop the bookkeeping entry.
        shared_languages.pop("_seen", None)
        merged_languages = {
            name: row
            for name, row in merged_languages.items()
            if not name.startswith("_")
        }
    run_count = sum(
        (project.get("runs") or {}).get("runs") or 0 for project in projects
    )
    completed = sum(
        (project.get("runs") or {}).get("completed") or 0 for project in projects
    )
    seconds = sum(
        (project.get("runs") or {}).get("total_runtime_seconds") or 0
        for project in projects
    )
    portfolio_languages = sorted(
        merged_languages.values(),
        key=lambda row: (-row["lines"], -row["files"], row["name"]),
    )
    if len(projects) > 1:
        configured = 10
        measured = 9
    else:
        configured = (projects[0].get("code") or {}).get("repos_configured", 0)
        measured = (projects[0].get("code") or {}).get("repos_measured", 0)
    portfolio_output = output(commits, plans, list(collapsed.values()))
    project_paces = [
        (project.get("output") or {}).get("pace")
        for project in projects
        if (project.get("output") or {}).get("pace") is not None
    ]
    if project_paces:
        first_days = [date.fromisoformat(pace["first_day"]) for pace in project_paces]
        first_day = min(first_days)
        last_day = max(
            day + timedelta(days=len(pace["daily"]) - 1)
            for day, pace in zip(first_days, project_paces, strict=True)
            if pace["daily"]
        )
        daily_totals = {
            first_day + timedelta(days=index): 0
            for index in range((last_day - first_day).days + 1)
        }
        for pace in project_paces:
            day = date.fromisoformat(pace["first_day"])
            for index, count in enumerate(pace["daily"]):
                daily_totals[day + timedelta(days=index)] += count
        window_start = min(pace["window_start_ts"] for pace in project_paces)
        window_end = max(pace["window_end_ts"] for pace in project_paces)
        window_days = (window_end - window_start) / 86_400
        portfolio_output["pace"] = pace_block(
            commits,
            [daily_totals[day] for day in sorted(daily_totals)],
            first_day=first_day.isoformat(),
            window_start_ts=window_start,
            window_end_ts=window_end,
            window_days=window_days,
        )
    return {
        "output": portfolio_output,
        "lifetime": {"commits": 18655, "age_days": 245, "last_commit_ts": NOW_TS - 240},
        "code": code(
            lines=code_lines,
            tests=test_lines,
            docs=90_000,
            configured=configured,
            measured=measured,
            languages=portfolio_languages,
            files=code_files,
        ),
        "runs": runs(
            runs=run_count,
            completed=completed,
            failed=run_count - completed,
            seconds=seconds,
            patches=27,
        ),
        "models": list(collapsed.values()),
        "coverage": (
            projects[0].get("coverage") or coverage()
            if len(projects) == 1
            else coverage()
        ),
    }


def build_view(
    *,
    projects: list[dict] | None = None,
    facets: set[str] | None = None,
    group_by: str | None = None,
    project_refs: tuple[str, ...] = (),
    selected_range: StatsRange = RANGE,
    pace_enabled: bool = True,
) -> ProjectStatsView:
    rows = projects if projects is not None else [sase_project(), bob_project()]
    wire = {
        "schema_version": 1,
        "metric_policy_version": 1,
        "classifier_version": 1,
        "engine_version": 1,
        "range": {
            "start_ts": selected_range.start_ts,
            "end_ts": selected_range.end_ts,
        },
        "fingerprint": "golden",
        "projects": rows,
        "portfolio": portfolio(rows),
        "issues": [
            {
                "project": "gh_sase-org__sase",
                "repo": "missing",
                "code": "not_cloned",
                "message": "not cloned",
            }
        ],
    }
    if not pace_enabled:
        for row in rows:
            row_output = row.get("output")
            if row_output is not None:
                row_output.pop("pace", None)
        wire["portfolio"]["output"].pop("pace", None)
    query = ProjectStatsQuery(
        range=selected_range,
        project_refs=project_refs,
        preset="7d" if selected_range == RANGE else None,
        group_by=group_by,  # type: ignore[arg-type]
    )
    labels = {row["key"]: row["label"] for row in rows}
    view = build_project_stats_view(
        wire,
        query,
        machine=MACHINE,
        generated_at="2026-10-16T18:00:00-04:00",
        timezone="America/New_York",
        facets=facets or {"output", "code", "runs"},
        display_snapshot=ProjectDisplaySnapshot(labels),
    )
    # The loader dates every code repo from its clone; here, from the wire.
    checks = tuple(
        ProjectStatsRepoCheck(project.key, row.id, row.ref.fetched_at)
        for project in view.projects
        for row in project.repos
        if row.tier == "code" and row.ref is not None and row.ref.fetched_at
    )
    return replace(view, repo_checks=checks)


def with_freshness(
    view: ProjectStatsView,
    status: str,
    *,
    mode: str = "check",
    updated: tuple[str, ...] = (),
    failed: dict[str, str] | None = None,
) -> ProjectStatsView:
    """Attach a refresh result; ``failed`` maps repo names to reasons.

    ``offline`` and ``skipped`` apply to every measured code repo.
    """
    reasons = failed or {}
    rows = []
    for check in view.repo_checks:
        name = check.repo_id.partition(":")[2]
        reason = "unreachable" if status == "offline" else reasons.get(name)
        repo_status = (
            "skipped"
            if status == "skipped"
            else "unconfirmed"
            if reason
            else "updated"
            if name in updated
            else "current"
        )
        rows.append(
            ProjectStatsRepoFreshness(
                repo=name,
                status=repo_status,  # type: ignore[arg-type]
                members=((check.project, check.repo_id),),
                branch=None if reason or status == "skipped" else "main",
                remote_commit=None if reason or status == "skipped" else "a" * 40,
                counted_commit="a" * 40,
                last_checked_at=check.checked_at,
                reason=reason,
            )
        )
    return replace(
        view,
        freshness=ProjectStatsFreshness(
            status=status,  # type: ignore[arg-type]
            mode=mode,  # type: ignore[arg-type]
            repos=tuple(rows),
        ),
    )


def one_project_view(**kwargs: object) -> ProjectStatsView:
    return build_view(projects=[sase_project()], project_refs=("sase",), **kwargs)


def repo_edge_view() -> ProjectStatsView:
    """Cover partial, shared, overflow, quiet, and unknown-status repo rows."""
    project = sase_project()
    project["label"] = "widgets"
    project["repos"] = [
        repo(name="widgets", kind="primary", tier="code", commits=380),
        repo(
            name="widgets-core",
            kind="linked",
            tier="code",
            status="partial",
            commits=32,
        ),
        repo(name="widgets-cli", kind="linked", tier="code", commits=20),
        repo(name="widgets-ui", kind="linked", tier="code", commits=15),
        repo(name="widgets-docs", kind="linked", tier="code", commits=10),
        repo(name="widgets-tools", kind="linked", tier="code", commits=8),
        repo(name="widgets-infra", kind="linked", tier="code", commits=7),
        repo(name="widgets-extra", kind="linked", tier="code", commits=5),
        repo(name="widgets-tiny", kind="linked", tier="code", commits=1),
        repo(name="widgets-nvim", kind="linked", tier="code", commits=0),
        repo(
            name="widgets-future",
            kind="linked",
            tier="code",
            status="future_status",
            commits=4,
        ),
        repo(
            name="widgets-missing",
            kind="linked",
            tier="code",
            status="unavailable",
            issue={"code": "not_cloned", "message": "not cloned"},
        ),
    ]
    project["code"] = code(
        lines=100_000, tests=35_000, docs=5_000, configured=12, measured=11
    )
    return build_view(projects=[project], project_refs=("widgets",))


def all_projects_view(**kwargs: object) -> ProjectStatsView:
    return build_view(**kwargs)


def unclassified_view(**kwargs: object) -> ProjectStatsView:
    """One project with a 40k-line unrecognized repo for the guard."""
    project = sase_project()
    project["key"] = "unclassified"
    project["label"] = "unclassified"
    project["code"] = code(
        lines=1_000,
        tests=400,
        docs=50,
        configured=1,
        measured=1,
        languages=[{"name": "python", "files": 10, "lines": 1_000}],
        files=10,
    )
    project["repos"] = [
        repo(
            name="mystery",
            kind="primary",
            tier="code",
            commits=10,
            files=10,
            lines=1_000,
            languages=[{"name": "python", "files": 10, "lines": 1_000}],
            other_lines=40_000,
            other_files=356,
        ),
    ]
    project["models"] = project.get("models", [])
    return build_view(projects=[project], project_refs=("unclassified",), **kwargs)


def empty_range_view() -> ProjectStatsView:
    empty_output = output(0, 0, [])
    empty_output["plans_committed"] = 0
    project = sase_project(
        output=empty_output,
        models=[],
        runs=runs(runs=0, completed=0, failed=0, seconds=0, patches=0),
        patches=[],
        coverage={
            "configured_repos": 7,
            "measured_repos": 6,
            "unavailable_repos": 1,
            "agent_tagged_commits": 0,
            "resolved_agent_commits": 0,
            "unknown_agent_commits": 0,
            "unknown_reasons": [],
        },
    )
    for repo_row in project["repos"]:
        repo_output = repo_row.get("output")
        if repo_output is not None:
            repo_output.update({"commits": 0, "agent_commits": 0, "agent_share": 0.0})
    return build_view(projects=[project], project_refs=("sase",))


def clamped_young_view() -> ProjectStatsView:
    """A young project whose first commit starts the measured pace window."""
    start = int(datetime(2026, 10, 12, tzinfo=TZ).timestamp())
    project_output = output(18, 3, [])
    project_output["pace"] = pace_block(
        18,
        [2, 4, 0, 7, 5],
        first_day="2026-10-12",
        window_start_ts=start,
        window_end_ts=NOW_TS,
        window_days=(NOW_TS - start) / 86_400,
    )
    return build_view(
        projects=[sase_project(output=project_output)], project_refs=("sase",)
    )


def long_range_view() -> ProjectStatsView:
    """A 400-day history that exercises calendar binning in the renderer."""
    start_ts = NOW_TS - 400 * 86_400
    start_day = datetime.fromtimestamp(start_ts, TZ).date()
    end_day = datetime.fromtimestamp(NOW_TS - 1, TZ).date()
    daily = [index % 17 for index in range((end_day - start_day).days + 1)]
    commits = sum(daily)
    project_output = output(commits, 0, [])
    project_output["pace"] = pace_block(
        commits,
        daily,
        first_day=start_day.isoformat(),
        window_start_ts=start_ts,
        window_end_ts=NOW_TS,
        window_days=(NOW_TS - start_ts) / 86_400,
    )
    selected = StatsRange(start_ts, NOW_TS, "400 days", "Last 400 days")
    return build_view(
        projects=[sase_project(output=project_output)],
        project_refs=("sase",),
        selected_range=selected,
    )


def zero_commit_view() -> ProjectStatsView:
    return empty_range_view()


def subday_view() -> ProjectStatsView:
    start_ts = NOW_TS - 86_400
    selected = StatsRange(start_ts, NOW_TS, "Last 24 hours", "Last 24 hours")
    return build_view(selected_range=selected)


def pace_less_view() -> ProjectStatsView:
    return build_view(pace_enabled=False)


def local_plans_view() -> ProjectStatsView:
    project_output = output(412, 0, models())
    project_output["plans_committed"] = None
    project_output["plans_epic"] = None
    project_output["plans_tale"] = None
    return build_view(
        projects=[sase_project(output=project_output)], project_refs=("sase",)
    )


def code_pending_view() -> ProjectStatsView:
    project = sase_project(code=None)
    return build_view(
        projects=[project],
        project_refs=("sase",),
        facets={"output", "runs"},
    )
