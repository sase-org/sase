"""Bead store checks for ``sase doctor``."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sase.agent.names import is_process_alive
from sase.bead.project import BEADS_DIRNAME, BEADS_DIRNAME_NON_VC
from sase.bead.model import Issue, Status
from sase.bead.stranded import StrandedReport, load_stranded_report
from sase.bead.stranded_presentation import (
    STRANDED_GLYPH,
    STRANDED_WORD,
    stranded_age_label,
    stranded_cause_sentence,
)
from sase.bead.sync import bead_state_is_clean
from sase.bead_status_presentation import bead_status_display_order
from sase.core import bead_read_facade as rust_beads
from sase.core.agent_scan_facade import scan_agent_artifacts
from sase.core.agent_scan_wire import (
    AgentArtifactScanOptionsWire,
    AgentArtifactScanWire,
    AgentMetaWire,
)
from sase.diagnostics import CheckSpec, CheckStatus, DiagnosticCheck
from sase.doctor.checks_project import resolve_current_project_record

if TYPE_CHECKING:
    from sase.doctor.runner import DoctorContext

_MAX_DETAIL_ROWS = 10
_CLAIM_OWNER_SCAN_OPTIONS = AgentArtifactScanOptionsWire(
    only_workflow_dirs=("ace-run",),
    include_prompt_step_markers=False,
    include_raw_prompt_snippets=False,
    include_done_markers=False,
    include_workflow_state=False,
    include_waiting=False,
)


@dataclass(frozen=True)
class _AgentOwner:
    """The newest artifact record for one agent name, as advisories see it."""

    bead_id: str | None
    promoted: bool
    alive: bool


def bead_check_specs(context: DoctorContext) -> tuple[CheckSpec, ...]:
    """Return default bead check specs."""
    return (
        CheckSpec(
            id="project.beads",
            group="project",
            title="Project beads",
            runner=lambda: _check_project_beads(context),
        ),
        CheckSpec(
            id="project.bead_pages",
            group="project",
            title="Published bead pages",
            runner=lambda: _check_bead_page_commit_links(context),
        ),
        CheckSpec(
            id="beads.task_types",
            group="beads",
            title="Task-type catalog",
            runner=_check_task_types,
        ),
        CheckSpec(
            id="beads.touch_index",
            group="beads",
            title="Agent/bead touch index",
            runner=lambda: _check_touch_index(context),
        ),
    )


def _check_bead_page_commit_links(context: DoctorContext) -> DiagnosticCheck:
    """Report published commit links that name the wrong repository.

    A bare short SHA on a published page claims the primary repository, so a
    bare label pointing at a sidecar or linked remote means the projection that
    wrote the page walked the wrong repository. The symptom is cheap to detect
    from the published bytes and silently degraded 21 lineages before anything
    surfaced it.
    """
    from sase.bead_pages.audit import audit_commit_link_attribution

    pages_root, remote_url = _bead_pages_audit_inputs(context)
    if pages_root is None or not pages_root.is_dir() or not remote_url:
        return DiagnosticCheck(
            id="project.bead_pages",
            group="project",
            status="SKIP",
            title="Published bead pages",
            summary="no published bead pages with a resolvable primary remote",
            data={
                "pages_root": str(pages_root) if pages_root is not None else None,
                "primary_remote_url": remote_url,
            },
        )

    findings = audit_commit_link_attribution(
        pages_root,
        primary_remote_url=remote_url,
    )
    details = tuple(
        f"{finding.page}: `{finding.label}` links to {finding.url}"
        for finding in findings[:_MAX_DETAIL_ROWS]
    )
    return DiagnosticCheck(
        id="project.bead_pages",
        group="project",
        status="ERROR" if findings else "OK",
        title="Published bead pages",
        summary=(
            f"{len(findings)} published commit link(s) misattributed to the "
            "primary repository"
            if findings
            else "published commit links name their own repository"
        ),
        details=details,
        next_steps=(("Run `sase bead pages refresh --write`.",) if findings else ()),
        data={
            "pages_root": str(pages_root),
            "primary_remote_url": remote_url,
            "misattributed": [
                {
                    "page": str(finding.page),
                    "label": finding.label,
                    "url": finding.url,
                }
                for finding in findings
            ],
        },
    )


def _bead_pages_audit_inputs(
    context: DoctorContext,
) -> tuple[Path | None, str | None]:
    """Resolve the published pages root and the primary repository remote."""
    try:
        from sase.bead_pages.paths import BEAD_PAGES_DIRNAME
        from sase.sdd.checkout_anchor import resolve_checkout_anchor
        from sase.sdd.hosted_links import resolve_origin_remote_url
        from sase.sdd.plan_refs import workspace_context_for_plan_resolution
        from sase.sdd.store import resolve_sdd_store

        anchor = resolve_checkout_anchor(context.cwd)
        primary_root, workspace_num = workspace_context_for_plan_resolution(
            anchor.primary_root
        )
        store = resolve_sdd_store(primary_root, workspace_num)
        if not store.is_sidecar_storage or store.beads_dir is None:
            return None, None
        pages_root = store.repo_root_for_kind("beads") / BEAD_PAGES_DIRNAME
        return pages_root, resolve_origin_remote_url(primary_root)
    except Exception:  # noqa: BLE001 - a doctor check never breaks the report.
        return None, None


def _check_touch_index(context: DoctorContext) -> DiagnosticCheck:
    """Report agent/bead touch-index staleness and schema mismatch.

    The index is a derived cache: a missing file is a cold cache that the
    next bead mutation, sync, or housekeeping tick rebuilds, while a stale
    or wrong-schema file means the metadata panel is reading old answers.
    The status probe is stat-only, so this check never pays for a reduction.
    """
    from sase.core.bead_touch_index_facade import (
        BeadTouchIndexStatus,
        resolve_touch_index_project,
        touch_index_path,
        touch_index_status,
    )

    beads_dir = _find_existing_beads_dir(context)
    if beads_dir is None:
        return DiagnosticCheck(
            id="beads.touch_index",
            group="beads",
            status="SKIP",
            title="Agent/bead touch index",
            summary="no bead store found for this checkout or project",
            data={"project": context.project},
        )
    project = resolve_touch_index_project(project=context.project, cwd=context.cwd)
    if not project:
        return DiagnosticCheck(
            id="beads.touch_index",
            group="beads",
            status="SKIP",
            title="Agent/bead touch index",
            summary="no SASE project found for this checkout",
            data={"beads_dir": str(beads_dir)},
        )
    index_path = touch_index_path(project)
    try:
        status: BeadTouchIndexStatus = touch_index_status(beads_dir, index_path)
    except Exception as exc:  # noqa: BLE001 - a doctor check never breaks the report.
        return DiagnosticCheck(
            id="beads.touch_index",
            group="beads",
            status="ERROR",
            title="Agent/bead touch index",
            summary=f"touch-index status probe failed: {exc}",
            data={"beads_dir": str(beads_dir), "index": str(index_path)},
        )
    data = {
        "beads_dir": str(beads_dir),
        "index": str(index_path),
        "state": status.state,
        "generation": status.generation,
        "indexed_streams": status.indexed_streams,
        "current_streams": status.current_streams,
        "changed_streams": list(status.changed_streams[:_MAX_DETAIL_ROWS]),
        "vanished_streams": list(status.vanished_streams[:_MAX_DETAIL_ROWS]),
    }
    if status.state == "fresh":
        return DiagnosticCheck(
            id="beads.touch_index",
            group="beads",
            status="OK",
            title="Agent/bead touch index",
            summary=(f"touch index fresh: {status.indexed_streams} stream(s) indexed"),
            data=data,
        )
    if status.state == "missing":
        return DiagnosticCheck(
            id="beads.touch_index",
            group="beads",
            status="OK",
            title="Agent/bead touch index",
            summary=(
                "touch index not built yet; the next bead mutation, sync, "
                "or housekeeping tick builds it"
            ),
            data=data,
        )
    if status.state == "stale":
        changed = len(status.changed_streams)
        vanished = len(status.vanished_streams)
        return DiagnosticCheck(
            id="beads.touch_index",
            group="beads",
            status="WARN",
            title="Agent/bead touch index",
            summary=(
                f"touch index stale: {changed} changed, {vanished} vanished "
                f"stream(s) since {status.generation or 'the last refresh'}"
            ),
            details=tuple(f"changed: {name}" for name in status.changed_streams[:5])
            + tuple(f"vanished: {name}" for name in status.vanished_streams[:5]),
            next_steps=(
                "Run any `sase bead` mutation or wait for the next "
                "housekeeping tick to refresh the index.",
            ),
            data=data,
        )
    return DiagnosticCheck(
        id="beads.touch_index",
        group="beads",
        status="WARN",
        title="Agent/bead touch index",
        summary=(
            f"touch index {status.state}; the next refresh rebuilds it "
            "from the event streams"
        ),
        next_steps=(
            "Run any `sase bead` mutation or wait for the next "
            "housekeeping tick to rebuild the index.",
        ),
        data=data,
    )


def _check_task_types() -> DiagnosticCheck:
    """Surface task-type catalog assembly diagnostics."""
    from sase.task_types import get_task_type_registry

    registry = get_task_type_registry()
    errors = [d for d in registry.diagnostics if d.severity == "error"]
    warnings = [d for d in registry.diagnostics if d.severity == "warning"]
    status: CheckStatus = "ERROR" if errors else ("WARN" if warnings else "OK")
    details = tuple(
        f"[{d.severity}] {d.code}: {d.message}"
        for d in (*errors, *warnings)[:_MAX_DETAIL_ROWS]
    )
    return DiagnosticCheck(
        id="beads.task_types",
        group="beads",
        status=status,
        title="Task-type catalog",
        summary=(
            f"{len(registry.records)} task type(s), {len(errors)} error(s), "
            f"{len(warnings)} warning(s)"
        ),
        details=details,
        next_steps=(
            ("Run `sase bead task-type list -a` to inspect the assembled catalog.",)
            if errors or warnings
            else ()
        ),
        data={
            "task_types": sorted(registry.by_slug),
            "error_count": len(errors),
            "warning_count": len(warnings),
        },
    )


def _check_project_beads(context: DoctorContext) -> DiagnosticCheck:
    """Adapt the read-only bead doctor output into one diagnostic check."""
    beads_dir = _find_existing_beads_dir(context)
    if beads_dir is None:
        return DiagnosticCheck(
            id="project.beads",
            group="project",
            status="SKIP",
            title="Project beads",
            summary="no bead store found for this checkout or project",
            data={
                "project": context.project,
                "candidate_paths": [
                    str(path) for path in _candidate_beads_dirs(context)
                ],
            },
        )

    messages = rust_beads.doctor(beads_dir)
    advisories = _store_advisories(
        beads_dir, context.sase_home / "projects", context.project
    )
    if advisories:
        if len(messages) == 1 and messages[0].strip().upper().startswith("OK:"):
            messages = []
        messages.extend(advisories)
    sync_clean = _bead_sync_clean(beads_dir)
    if sync_clean is False:
        ok_message = "OK: no issues found"
        if messages == [ok_message]:
            messages = []
        messages.append("WARNING: bead state has uncommitted changes")

    stats = rust_beads.stats(beads_dir)
    status = _messages_status(messages)
    problem_messages = tuple(
        message for message in messages if not message.strip().upper().startswith("OK:")
    )
    summary = _messages_summary(status, messages, stats)

    return DiagnosticCheck(
        id="project.beads",
        group="project",
        status=status,
        title="Project beads",
        summary=summary,
        details=problem_messages[:_MAX_DETAIL_ROWS],
        next_steps=("Run `sase bead doctor`.",) if problem_messages else (),
        data={
            "beads_dir": str(beads_dir),
            "messages": messages,
            "stats": stats,
            "sync_clean": sync_clean,
        },
    )


def _store_advisories(
    beads_dir: Path, projects_root: Path, project: str | None
) -> list[str]:
    """Return read-only advisories about state no other layer reconciles.

    Nothing here ever mutates. Claim promotion is documented as permanent, and
    a dependency edge whose target was removed can only be repaired by hand.
    Stranded beads (``in_progress`` work and open recovery candidates)
    are classified through the shared stranded-work report rather than
    the claim-owner scan.
    """
    messages: list[str] = []
    try:
        issues = rust_beads.list_issues(beads_dir)
    except Exception:  # noqa: BLE001 - advisory failure must not break doctor.
        issues = []
    if issues:
        messages.extend(_claim_advisories(issues, projects_root))
        messages.extend(_dangling_dependency_advisories(issues))
        messages.extend(_missing_named_bead_advisories(issues))
    messages.extend(_stranded_advisories(project))
    return messages


def _stranded_advisories(project: str | None) -> list[str]:
    """Return one WARNING listing stranded beads, or nothing."""
    if not project:
        return []
    try:
        loaded: StrandedReport = load_stranded_report(project)
    except Exception:  # noqa: BLE001 - doctor stays up if the collector fails.
        return []
    stranded_ids = loaded.report.stranded_ids
    if not stranded_ids:
        return []
    by_id = {verdict.bead_id: verdict for verdict in loaded.report.verdicts}
    shown = stranded_ids[:_MAX_DETAIL_ROWS]
    extra = len(stranded_ids) - len(shown)
    parts: list[str] = []
    for bead_id in shown:
        verdict = by_id.get(bead_id)
        last_turn = verdict.last_turn if verdict is not None else None
        cause = (
            stranded_cause_sentence(verdict)
            if verdict is not None
            else "nothing resumes it"
        )
        age = (
            stranded_age_label(verdict.since, loaded.generated_at)
            if verdict is not None
            else ""
        )
        detail = last_turn or "no last turn"
        age_bit = f", {age}" if age else ""
        parts.append(f"{bead_id} ({detail}: {cause}{age_bit})")
    listing = "; ".join(parts)
    if extra:
        listing += f" (+{extra} more)"
    first = by_id.get(shown[0])
    fork_turn = (first.last_turn if first is not None else None) or "<turn>"
    fork_id = shown[0]
    return [
        "WARNING: "
        f"{STRANDED_GLYPH} {STRANDED_WORD} beads: {listing}; "
        f"fork the last turn with `%id(bead={fork_id}) #fork:{fork_turn}` "
        f'or run `sase bead close {fork_id} --note "…"`'
    ]


def _claim_advisories(issues: list[Issue], projects_root: Path) -> list[str]:
    """Return read-only advisories about claims that disagree with agents.

    Three disagreements are reported: a claimed bead whose owner has no
    artifact anywhere, a claimed bead whose owning agent is dead, and a live
    pre-launch agent whose bead is still ``open`` even though the
    ``bead_claim_checks`` job should have claimed it for that agent.
    """
    claimed = [issue for issue in issues if issue.status == Status.CLAIMED]
    open_ids = {issue.id for issue in issues if issue.status == Status.OPEN}
    if not claimed and not open_ids:
        return []

    try:
        snapshot = scan_agent_artifacts(projects_root, _CLAIM_OWNER_SCAN_OPTIONS)
    except Exception:  # noqa: BLE001 - failed resolution proves nothing.
        return []
    owners = _owners_by_agent_name(snapshot)

    messages: list[str] = []
    orphaned = [issue for issue in claimed if issue.assignee not in owners]
    if orphaned:
        bead_ids = ", ".join(issue.id for issue in orphaned)
        messages.append(
            "WARNING: claimed beads have no resolvable agent artifact: "
            f"{bead_ids}; run `sase bead open <id>` to reopen them"
        )
    stale_claims = _issues_with_dead_owner(claimed, owners)
    if stale_claims:
        messages.append(
            "WARNING: claimed beads whose owning agent is gone: "
            f"{_render_owned(stale_claims)}; run `sase bead open <id>` to "
            "release them"
        )
    unclaimed = _live_agents_without_claims(open_ids, owners)
    if unclaimed:
        rendered = ", ".join(f"{bead_id} ({agent})" for bead_id, agent in unclaimed)
        messages.append(
            "WARNING: live pre-launch agents own beads that are still open: "
            f"{rendered}; check that the `bead_claim_checks` job is running"
        )
    return messages


def _dangling_dependency_advisories(issues: list[Issue]) -> list[str]:
    """Return an advisory for dependency edges whose target no longer exists.

    ``sase bead rm`` leaves these behind: the read side treats a missing
    blocker as satisfied, so only doctor can surface the broken edge.
    """
    known = {issue.id for issue in issues}
    dangling = sorted(
        {
            (issue.id, dependency.depends_on_id)
            for issue in issues
            for dependency in issue.dependencies
            if dependency.depends_on_id not in known
        }
    )
    if not dangling:
        return []
    rendered = ", ".join(f"{issue_id} -> {missing}" for issue_id, missing in dangling)
    return [
        "WARNING: dependency edges point at beads that no longer exist: "
        f"{rendered}; recreate the missing bead or recreate the dependent "
        "without the edge"
    ]


def _missing_named_bead_advisories(issues: list[Issue]) -> list[str]:
    """Return an advisory for runs whose named bead no longer exists.

    Such a run still closes, but it has nothing left to deliver.
    """
    known = {issue.id for issue in issues}
    missing = sorted(
        (issue.id, issue.works_on.bead_id)
        for issue in issues
        if issue.works_on is not None and issue.works_on.bead_id not in known
    )
    if not missing:
        return []
    rendered = ", ".join(f"{run_id} -> {bead_id}" for run_id, bead_id in missing)
    return [
        "WARNING: runs work on beads that no longer exist: "
        f"{rendered}; closing such a run delivers nothing"
    ]


def _owners_by_agent_name(snapshot: AgentArtifactScanWire) -> dict[str, _AgentOwner]:
    """Index the newest artifact record per agent name."""
    owners: dict[str, _AgentOwner] = {}
    timestamps: dict[str, str] = {}
    for record in snapshot.records:
        meta = record.agent_meta
        if meta is None or not meta.name:
            continue
        previous = timestamps.get(meta.name)
        if previous is not None and record.timestamp <= previous:
            continue
        artifact_dir = Path(record.artifact_dir)
        raw_meta = _read_json_dict(artifact_dir / "agent_meta.json")
        timestamps[meta.name] = record.timestamp
        owners[meta.name] = _AgentOwner(
            bead_id=str(meta.bead_id) if meta.bead_id else None,
            # An unreadable marker cannot prove the claim was never promoted.
            promoted=raw_meta is None or raw_meta.get("bead_claim_promoted") is True,
            alive=_agent_process_is_alive(meta, artifact_dir),
        )
    return owners


def _issues_with_dead_owner(
    issues: list[Issue],
    owners: dict[str, _AgentOwner],
) -> list[tuple[str, str]]:
    """Return ``(bead_id, agent_name)`` pairs owned by a dead agent."""
    stale: list[tuple[str, str]] = []
    for issue in issues:
        owner = owners.get(issue.assignee)
        if owner is None or owner.alive:
            continue
        stale.append((issue.id, issue.assignee))
    return sorted(stale)


def _render_owned(owned: list[tuple[str, str]]) -> str:
    return ", ".join(f"{bead_id} ({agent})" for bead_id, agent in owned)


def _live_agents_without_claims(
    open_ids: set[str],
    owners: dict[str, _AgentOwner],
) -> list[tuple[str, str]]:
    """Return ``(bead_id, agent_name)`` pairs the reconciler should have claimed.

    Only an ``open`` bead qualifies: a bead that reached ``in_progress`` or
    ``closed`` was legitimately promoted past the claim, and the promotion
    flag in ``agent_meta.json`` can lag that transition by a moment.
    """
    if not open_ids:
        return []
    unclaimed: dict[str, str] = {}
    for name, owner in owners.items():
        if owner.bead_id not in open_ids or owner.promoted or not owner.alive:
            continue
        unclaimed[owner.bead_id] = name
    return sorted(unclaimed.items())


def _agent_process_is_alive(meta: AgentMetaWire, artifact_dir: Path) -> bool:
    liveness: dict[str, object] = {}
    if meta.pid is not None:
        liveness["pid"] = meta.pid
    if meta.stopped_at is not None:
        liveness["stopped_at"] = meta.stopped_at
    process_identity = getattr(meta, "process_identity", None)
    if process_identity is not None:
        liveness["process_identity"] = process_identity
    return is_process_alive(liveness, artifact_dir)


def _read_json_dict(path: Path) -> dict[str, Any] | None:
    try:
        with path.open(encoding="utf-8") as stream:
            payload = json.load(stream)
    except (json.JSONDecodeError, OSError):
        return None
    return payload if isinstance(payload, dict) else None


def _bead_sync_clean(beads_dir: Path) -> bool | None:
    """Return bead sync cleanliness, or ``None`` when git is unusable.

    ``bead_state_is_clean`` shells out to git; a missing or non-executable
    git must degrade this check, not crash the whole doctor report.
    """
    try:
        return bead_state_is_clean(beads_dir)
    except OSError:
        return None


def _find_existing_beads_dir(context: DoctorContext) -> Path | None:
    for path in _candidate_beads_dirs(context):
        if path.is_dir():
            return path
    return None


def _candidate_beads_dirs(context: DoctorContext) -> tuple[Path, ...]:
    candidates: list[Path] = []
    cwd = context.cwd.expanduser().resolve(strict=False)
    _append_resolved_beads_candidate(candidates, cwd)
    for parent in (cwd, *cwd.parents):
        candidates.append(parent / BEADS_DIRNAME)
        candidates.append(parent / ".sase" / "sdd" / BEADS_DIRNAME_NON_VC)
        candidates.append(parent / "sase" / "repos" / "beads")

    try:
        resolution = resolve_current_project_record(context)
    except Exception:
        resolution = None
    record = getattr(resolution, "record", None)
    workspace_dir = getattr(record, "workspace_dir", None)
    if isinstance(workspace_dir, str) and workspace_dir:
        primary = Path(workspace_dir).expanduser()
        _append_resolved_beads_candidate(candidates, primary)
        candidates.append(primary / BEADS_DIRNAME)
        candidates.append(primary / ".sase" / "sdd" / BEADS_DIRNAME_NON_VC)
        candidates.append(primary / "sase" / "repos" / "beads")

    return _dedupe_paths(candidates)


def _append_resolved_beads_candidate(candidates: list[Path], workspace: Path) -> None:
    try:
        from sase.sdd.store import resolve_sdd_kind_dir

        candidates.append(resolve_sdd_kind_dir(workspace, 1, "beads"))
    except Exception:  # noqa: BLE001 - doctor candidate resolution is best-effort.
        return


def _dedupe_paths(paths: list[Path]) -> tuple[Path, ...]:
    seen: set[str] = set()
    result: list[Path] = []
    for path in paths:
        key = str(path)
        if key in seen:
            continue
        seen.add(key)
        result.append(path)
    return tuple(result)


def _messages_status(messages: list[str]) -> CheckStatus:
    normalized = [message.strip().upper() for message in messages]
    if any(message.startswith("ERROR:") for message in normalized):
        return "ERROR"
    if any(
        message.startswith("WARNING:") or message.startswith("WARN:")
        for message in normalized
    ):
        return "WARN"
    return "OK"


def _messages_summary(
    status: CheckStatus,
    messages: list[str],
    stats: dict[str, int],
) -> str:
    issue_count = sum(int(stats.get(key, 0)) for key in bead_status_display_order())
    if status == "OK":
        return f"bead store healthy; {issue_count} issue(s)"
    problems = [
        message for message in messages if not message.strip().upper().startswith("OK:")
    ]
    label = "error" if status == "ERROR" else "warning"
    return f"bead doctor reported {len(problems)} {label}(s)"


__all__ = [
    "bead_check_specs",
]
