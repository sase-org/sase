"""Capture and resolve canonical references for Artifacts copy targets."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sase.artifact_cli.references import artifact_file_json_dict, resolve_cli_reference
from sase.core.artifact_file_types import ArtifactFile
from sase.artifact_refs import (
    artifact_ref_context,
    reference_for_agent_name,
    reference_for_entry_target,
)

from ...widgets.artifacts.agents_list import agent_row_target
from ...widgets.artifacts.beads_list import bead_row_target
from ...widgets.artifacts.commits_timeline import commit_row_target
from ...widgets.artifacts.entry_navigation import ArtifactEntryTarget
from ...widgets.artifacts.plans_list import plan_row_target
from ._representations import (
    ArtifactReferenceItem,
    ArtifactReferenceSelection,
    ResolvedArtifactItem,
    ResolvedArtifactSelection,
)

#: Inverse of :data:`ArtifactEntryTarget`'s legacy-kind mapping, used only to
#: bridge into :func:`reference_for_entry_target`'s pre-typed tuple contract.
_PANE_ID_TO_LEGACY_KIND: dict[str, str] = {
    "stitches": "commit",
    "beads": "bead",
    "files": "file",
    "patches": "patch",
}


def _legacy_target_tuple(
    target: ArtifactEntryTarget,
    snapshot: Any | None = None,
) -> tuple[str, ...]:
    kind = _PANE_ID_TO_LEGACY_KIND.get(target.pane_id)
    if kind is None:
        from ...artifact_tabs import artifacts_pane_contract

        contract = (
            artifacts_pane_contract(target.pane_id, snapshot=snapshot)
            if snapshot is not None
            else None
        )
        if contract is not None:
            kind = contract.target_prefix
        else:
            # Pane-id encoding for document providers is ``ref:<kind>``.
            # This is identity parsing for the artifact-ref renderer, not
            # behavioral pane dispatch.
            kind = (
                target.pane_id[4:]
                if target.pane_id.startswith("ref:")
                else target.pane_id
            )
    return (kind, *target.parts)


def reference_items_for_targets(
    subtab: str,
    pane: Any,
    targets: tuple[ArtifactEntryTarget, ...],
    snapshot: Any | None = None,
) -> tuple[ArtifactReferenceItem, ...]:
    """Capture stable reference inputs and human labels for visible rows."""

    cwd = str(Path.cwd())
    items: list[ArtifactReferenceItem] = []
    if subtab == "stitches":
        result = getattr(pane, "result", None)
        entries = () if result is None else result.commits
        commits_by_target: dict[ArtifactEntryTarget, Any] = {
            commit_row_target(entry): entry for entry in entries
        }
        project = getattr(pane, "project_scope", None)
        for target in targets:
            entry = commits_by_target.get(target)
            label = (
                f"{target.parts[0]}@{target.parts[1][:7]}"
                if entry is None
                else f"{entry.repo}@{entry.commit.short_id}"
            )
            subject = (
                label
                if entry is None
                else str(getattr(entry.commit, "subject", "") or label)
            )
            items.append(
                ArtifactReferenceItem(
                    label,
                    target,
                    None,
                    project,
                    cwd,
                    markdown_label=subject,
                    kind_label="commit",
                )
            )
    elif subtab == "beads":
        beads_by_target: dict[ArtifactEntryTarget, Any] = {
            bead_row_target(row): row for row in getattr(pane, "_rows", {}).values()
        }
        snapshot = getattr(pane, "_snapshot", None)
        workspace_dirs = getattr(snapshot, "workspace_dirs", {})
        for target in targets:
            row = beads_by_target.get(target)
            if row is None:
                continue
            project = row.project
            if row.agent is not None:
                name = row.agent.name
                items.append(
                    ArtifactReferenceItem(
                        name,
                        ArtifactEntryTarget("agents", (name,)),
                        row,
                        project,
                        cwd,
                        markdown_label=name,
                        kind_label="agent",
                    )
                )
                continue
            items.append(
                ArtifactReferenceItem(
                    row.row_id,
                    target,
                    row,
                    project,
                    workspace_dirs.get(project) or cwd,
                    markdown_label=str(row.issue.title or row.row_id),
                    kind_label="bead",
                )
            )
    elif _is_document_pane_key(subtab, snapshot=snapshot) or subtab == "plans":
        plans_by_target: dict[ArtifactEntryTarget, Any] = {
            plan_row_target(row): row for row in getattr(pane, "_rows", {}).values()
        }
        pane_snapshot = getattr(pane, "_snapshot", None)
        workspace_dirs = getattr(pane_snapshot, "workspace_dirs", {})
        kind_label = _document_kind_label(subtab, snapshot=snapshot)
        for target in targets:
            row = plans_by_target.get(target)
            if row is None:
                continue
            project = row.project
            workspace_dir = workspace_dirs.get(project) or cwd
            items.append(
                ArtifactReferenceItem(
                    row.row_id,
                    target,
                    row,
                    project,
                    workspace_dir,
                    markdown_label=_plan_markdown_label(row),
                    kind_label=kind_label,
                )
            )
    elif subtab == "agents":
        agents_by_target: dict[ArtifactEntryTarget, Any] = {
            agent_row_target(row): row for row in getattr(pane, "_rows", {}).values()
        }
        project = getattr(pane, "project_scope", None)
        for target in targets:
            row = agents_by_target.get(target)
            if row is None:
                continue
            items.append(
                ArtifactReferenceItem(
                    row.entry.name,
                    target,
                    row,
                    project or row.entry.project,
                    cwd,
                    markdown_label=row.entry.name,
                    kind_label="agent",
                )
            )
    elif subtab in {"other", "files"}:
        entries = pane.entries_for_targets(targets)
        entries_by_target: dict[ArtifactEntryTarget, Any] = {
            ArtifactEntryTarget(pane_id="files", parts=(entry.id,)): entry
            for entry in entries
        }
        for target in targets:
            entry = entries_by_target.get(target)
            if entry is None:
                continue
            items.append(
                ArtifactReferenceItem(
                    entry.label,
                    target,
                    entry,
                    entry.project,
                    entry.workspace_dir or cwd,
                    markdown_label=entry.label,
                    kind_label="artifact file",
                )
            )
    else:
        issues = getattr(pane, "issues", ())
        issues_by_target: dict[ArtifactEntryTarget, Any] = {
            pane._issue_target(issue): issue for issue in issues
        }
        selected = getattr(pane, "selected_issue", None)
        if selected is not None:
            issues_by_target.setdefault(pane._issue_target(selected), selected)
        for target in targets:
            issue = issues_by_target.get(target)
            if issue is None:
                continue
            items.append(
                ArtifactReferenceItem(
                    f"#{issue.number}",
                    target,
                    None,
                    target.parts[0] if target.parts else None,
                    cwd,
                    markdown_label=str(issue.title),
                    kind_label="bug",
                )
            )
    return tuple(items)


def reference_for_agent_row(agent: Any) -> str | None:
    """Return a durable reference for one concrete Agents-tab row."""

    name = getattr(agent, "agent_name", None)
    if not isinstance(name, str) or not name:
        return None
    return reference_for_agent_name(name)


def resolve_artifact_selection(
    selection: ArtifactReferenceSelection,
    *,
    include_metadata: bool,
) -> ResolvedArtifactSelection:
    """Resolve representable entries while retaining per-item failures."""

    contexts: dict[tuple[str, str | None], Any] = {}
    resolved_items: list[ResolvedArtifactItem] = []
    failures: list[str] = []
    for item in selection.items:
        if selection.subtab in {"other", "files"}:
            reference = reference_for_entry_target(
                "files",
                _legacy_target_tuple(item.target),
                context=None,
                row=item.row,
            )
            if reference is None:
                failures.append(
                    _missing_reference_message(selection.subtab, item.label)
                )
                continue
            metadata = (
                artifact_file_json_dict(item.row)
                if include_metadata and isinstance(item.row, ArtifactFile)
                else None
            )
            resolved_items.append(ResolvedArtifactItem(item, reference, metadata))
            continue
        context_key = (item.workspace_dir, item.project)
        context = contexts.get(context_key)
        if context is None:
            context = artifact_ref_context(
                item.workspace_dir,
                _workspace_num(item.workspace_dir),
                item.project,
            )
            contexts[context_key] = context
        reference = reference_for_entry_target(
            # An agent in the Beads pane is no bead.
            "agents" if item.target.pane_id == "agents" else selection.subtab,
            _legacy_target_tuple(item.target),
            context=context,
            row=item.row,
        )
        if reference is None:
            failures.append(_missing_reference_message(selection.subtab, item.label))
            continue
        try:
            metadata = (
                resolve_cli_reference(reference, context=context).to_json_dict()
                if include_metadata
                else None
            )
        except Exception:
            failures.append(_missing_reference_message(selection.subtab, item.label))
            continue
        resolved_items.append(ResolvedArtifactItem(item, reference, metadata))
    return ResolvedArtifactSelection(tuple(resolved_items), tuple(failures))


def _workspace_num(workspace_dir: str) -> int:
    try:
        from sase.workspace_provider import find_marker_from_cwd

        found = find_marker_from_cwd(workspace_dir)
    except Exception:
        return 1
    if found is None:
        return 1
    workspace_num = found[1].workspace_num
    return workspace_num if isinstance(workspace_num, int) and workspace_num > 0 else 1


def _is_document_pane_key(subtab: str, snapshot: Any | None = None) -> bool:
    from ...artifact_tabs import is_document_artifacts_pane

    return subtab == "plans" or is_document_artifacts_pane(subtab, snapshot=snapshot)


def _document_kind_label(subtab: str, snapshot: Any | None = None) -> str:
    from ...artifact_tabs import artifacts_pane_contract

    contract = artifacts_pane_contract(subtab, snapshot=snapshot)
    if contract is not None and contract.ref_kind:
        return contract.ref_kind
    return "plan"


def _missing_reference_message(subtab: str, label: str) -> str:
    if subtab == "plans" or subtab.startswith("ref:"):
        reason = "it has no canonical document reference"
    elif subtab in {"other", "files"}:
        reason = "it has no durable file id"
    else:
        reason = "its artifact identity is incomplete"
    return f"{label} cannot be referenced because {reason}"


def _plan_markdown_label(row: Any) -> str:
    if row.proposal is not None:
        return str(row.proposal.title or row.row_id)
    if row.active is not None:
        return str(row.active.document.frontmatter.get("title") or row.row_id)
    if row.archive is not None:
        plan = row.archive.plan
        return str(plan.title or plan.name or row.row_id)
    return str(row.row_id)


__all__ = ["reference_items_for_targets", "resolve_artifact_selection"]
