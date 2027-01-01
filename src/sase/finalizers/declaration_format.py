"""Human-readable rendering for finalizer declaration artifacts."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def format_context_pretty(payload: Mapping[str, Any]) -> str:
    """Render a compact human-readable finalizer context."""

    context = payload.get("context")
    if not isinstance(context, Mapping):
        return "No finalizer context available."
    lines = [
        f"Finalizer context: {context.get('context_digest', '<unknown>')}",
        f"Run: {context.get('run_id', '<unknown>')}",
        f"Agent: {context.get('agent_id', '<unknown>')}",
        "",
        "Selected instances:",
    ]
    handoff = context.get("handoff")
    if isinstance(handoff, Mapping):
        lines.extend(["", "Staged handoff:"])
        lines.append(
            "  "
            f"{handoff.get('kind', '<unknown>')} "
            f"(staged ref: {handoff.get('staged_ref', '<unknown>')}; "
            "successor workspace: "
            f"{handoff.get('successor_workspace', '<unknown>')})"
        )
        prepared_ref = handoff.get("prepared_intent_ref")
        if isinstance(prepared_ref, str) and prepared_ref:
            lines.append(f"  Prepared intent: {prepared_ref}")
    selected = payload.get("selected_instances")
    if isinstance(selected, list) and selected:
        for item in selected:
            if not isinstance(item, Mapping):
                continue
            required = "required" if item.get("submission_required") else "none"
            lines.append(
                "  - "
                f"{item.get('instance_id', '<unknown>')} "
                f"({item.get('provider_ref', '<unknown>')}; submission: {required}; "
                f"trigger: {item.get('trigger', '<unknown>')})"
            )
    else:
        lines.append("  - none")

    obligations = context.get("obligations")
    lines.extend(["", "Repository obligations:"])
    repo_obligations = (
        [
            item
            for item in obligations
            if isinstance(item, Mapping) and item.get("kind") == "repository"
        ]
        if isinstance(obligations, list)
        else []
    )
    if not repo_obligations:
        lines.append("  - none")
    for item in repo_obligations:
        lines.append(
            f"  - {item.get('obligation_id', '<unknown>')} "
            f"{item.get('display_name', '')}".rstrip()
        )
        paths = item.get("paths")
        if isinstance(paths, list):
            for path in paths:
                lines.append(f"      {path}")

    commit_declaration = payload.get("commit_declaration")
    if isinstance(commit_declaration, Mapping):
        rule = commit_declaration.get("rule")
        lines.extend(["", "Commit declaration:"])
        if isinstance(rule, str) and rule:
            lines.append(f"  {rule}")
        allowed_actions = commit_declaration.get("allowed_repository_actions")
        if isinstance(allowed_actions, list) and allowed_actions:
            lines.append(
                "  Allowed repository actions: "
                + ", ".join(str(action) for action in allowed_actions)
            )
        omitted_default = commit_declaration.get("omitted_submission_default")
        if isinstance(omitted_default, str) and omitted_default:
            lines.append(f"  Omitted submission default: {omitted_default}")
            carried_repo_ids = commit_declaration.get("carried_repo_ids")
            if isinstance(carried_repo_ids, list) and carried_repo_ids:
                lines.append(
                    "  Carried repository obligations: "
                    + ", ".join(str(repo_id) for repo_id in carried_repo_ids)
                )
            covered_repo_ids = commit_declaration.get("covered_repo_ids")
            if isinstance(covered_repo_ids, list) and covered_repo_ids:
                lines.append(
                    "  Covered repository obligations: "
                    + ", ".join(str(repo_id) for repo_id in covered_repo_ids)
                )
            omitted_rule = commit_declaration.get("omitted_submission_rule")
            if isinstance(omitted_rule, str) and omitted_rule:
                if omitted_default == "carry":
                    lines.append(f"  Carry rule: {omitted_rule}")
                else:
                    lines.append(f"  Omitted rule: {omitted_rule}")
        prepared_coverage = commit_declaration.get("prepared_coverage")
        if isinstance(prepared_coverage, Mapping) and prepared_coverage.get("eligible"):
            lines.append(
                "  Prepared coverage: starter leaves sealed work for host completion"
            )
        assigned = commit_declaration.get("assigned_bead")
        if isinstance(assigned, Mapping):
            bead_id = assigned.get("bead_id")
            primary = assigned.get("primary_repo_id")
            if isinstance(bead_id, str) and bead_id:
                suffix = f"; primary repo: {primary}" if primary else ""
                lines.append(f"  Assigned bead: {bead_id}{suffix}")
        deferral = commit_declaration.get("deferral")
        if isinstance(deferral, Mapping):
            reasons = deferral.get("reasons")
            if isinstance(reasons, list) and reasons:
                lines.append(
                    "  Deferral reasons: "
                    + ", ".join(str(reason) for reason in reasons)
                )
        evidence = commit_declaration.get("repository_evidence")
        if isinstance(evidence, list) and evidence:
            lines.append("  Evidence:")
            for item in evidence:
                if not isinstance(item, Mapping):
                    continue
                display = item.get("display_name") or item.get("repo_id")
                lines.append(f"    - {display}")
                for label, key in (
                    ("run wrote", "run_written_paths"),
                    ("already dirty", "already_dirty_at_run_start_paths"),
                    ("protected", "protected_paths"),
                ):
                    values = item.get(key)
                    if isinstance(values, list) and values:
                        lines.append(
                            f"        {label}: "
                            + ", ".join(str(path) for path in values)
                        )
        absorbed = commit_declaration.get("absorbed_raw_commits")
        if isinstance(absorbed, list) and absorbed:
            lines.append("  Absorbed raw commits:")
            for item in absorbed:
                if not isinstance(item, Mapping):
                    continue
                commits = item.get("commits")
                summaries = (
                    ", ".join(
                        f"{str(entry.get('sha', ''))[:12]} "
                        f"{str(entry.get('subject', '')).strip()}".rstrip()
                        for entry in commits
                        if isinstance(entry, Mapping)
                    )
                    if isinstance(commits, list)
                    else ""
                )
                lines.append(f"    - {item.get('repo', '<unknown>')}: {summaries}")
    lines.extend(_commit_expectation_lines(payload.get("commit_expectation")))
    lines.extend(_bead_change_lines(payload.get("bead_changes")))
    return "\n".join(lines)


def _bead_change_lines(section: object) -> list[str]:
    """Render what is unread on the tracked bead and what this turn has read."""

    if not isinstance(section, Mapping):
        return []
    from sase.bead.changes.render import render_change_lines, render_change_notice
    from sase.core.bead_changes_facade import BeadChange

    bead_id = str(section.get("bead_id"))
    role = section.get("role", "owner")
    unread = [BeadChange.from_wire(item) for item in section.get("unread") or ()]
    read = [BeadChange.from_wire(item) for item in section.get("read_this_turn") or ()]
    lines: list[str] = []
    if read:
        lines.extend(["", f"Changes read this turn on {bead_id}:"])
        lines.extend(render_change_lines(read))
    if unread:
        lines.extend(["", *render_change_notice(bead_id, unread, role=role)])
    if command := section.get("contribute_command"):
        lines.extend(
            [
                "",
                f"You follow {bead_id}. To say in one sentence what you did (optional):",
                f"  {command}",
            ]
        )
    return lines


def _commit_expectation_lines(advisory: object) -> list[str]:
    """Render the live commit-expectation advisory, when present."""

    if not isinstance(advisory, Mapping):
        return []
    satisfied = "satisfied" if advisory.get("satisfied") else "unsatisfied"
    lines = [
        "",
        f"Commit expectation: {advisory.get('status', '<unknown>')} ({satisfied})",
        f"  Why: {advisory.get('why', '<unknown>')}",
        f"  Action: {advisory.get('action', '<unknown>')}",
    ]
    warnings = advisory.get("warnings")
    if isinstance(warnings, list):
        lines.extend(f"  Warning: {warning}" for warning in warnings)
    ladder = advisory.get("ladder")
    if isinstance(ladder, list) and ladder:
        lines.append("  Ladder:")
        lines.extend(f"    {index}. {step}" for index, step in enumerate(ladder, 1))
    return lines


__all__ = ["format_context_pretty"]
