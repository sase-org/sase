"""CLI handler for adopting a renamed project's former key."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from sase.sdd._artifact_link_adopt_apply import (
    ArtifactLinkAdoptReport,
    apply_artifact_link_adoption,
)
from sase.sdd._artifact_link_adopt_plan import (
    ArtifactLinkAdoptError,
    ArtifactLinkAdoptPlan,
    configured_adopt_sidecars,
    plan_artifact_link_adoption,
)
from sase.sdd._artifact_link_project_identity import adopt_project_command
from sase.sdd.artifact_link_store import (
    resolve_artifact_link_project_key,
    resolve_machine_artifact_link_store,
)


def handle_link_adopt_project(args: argparse.Namespace) -> int:
    """Preview or apply the adoption of one former project key."""

    json_output = bool(getattr(args, "json", False))
    former_key = str(args.former_key)
    token = getattr(args, "apply", None)
    workspace = Path.cwd()
    try:
        project_key = resolve_artifact_link_project_key(workspace)
        if not project_key:
            raise ArtifactLinkAdoptError("could not resolve the current project")
        if token is None:
            plan = plan_artifact_link_adoption(
                project_key,
                former_key,
                configured_adopt_sidecars(project_key, workspace),
            )
            _emit(plan.to_json_dict() | {"applied": False}, plan, None, json_output)
            return 0
        report = apply_artifact_link_adoption(
            resolve_machine_artifact_link_store(project_key, workspace),
            former_key,
            str(token),
        )
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    _emit(report.to_json_dict(), report.plan, report, json_output)
    return 0


def _emit(
    payload: dict[str, object],
    plan: ArtifactLinkAdoptPlan,
    report: ArtifactLinkAdoptReport | None,
    json_output: bool,
) -> None:
    if json_output:
        json.dump(payload, sys.stdout, indent=2)
        sys.stdout.write("\n")
        return
    print(
        f"artifact-link project adoption {'preview' if report is None else 'applied'}"
    )
    print(f"project: {plan.project_name} (key {plan.project_key})")
    print(f"former project: {plan.former_name} (key {plan.former_key})")
    print("sidecars:")
    for role in plan.roles:
        counts = ", ".join(f"{key}: {n}" for key, n in role.event_counts.items())
        print(f"  {role.sidecar.role}: head {role.head}")
        print(f"    event tree: {role.events_tree or 'none'}")
        print(f"    events by key: {counts or 'none'}")
        print(f"    record: {'to be written' if role.record_changed else 'in place'}")
    local = plan.former_local
    print(
        f"former state on this machine: {local.local_events} local, "
        f"{local.queued_events} queued, {local.parked_events} parked"
    )
    if plan.quarantine_findings:
        print(f"quarantined events: {len(plan.quarantine_findings)}")
    if report is not None:
        for item in report.published:
            by = " (published by another machine)" if item.by_peer else ""
            print(f"published {item.role}: {item.commit}{by}")
        print(f"commits pushed: {sum(not item.by_peer for item in report.published)}")
        print("this machine: confirmed")
    elif plan.complete:
        print("state: already adopted here; nothing to apply")
    else:
        print(
            "state: preview only; rerun with "
            f"`{adopt_project_command(plan.former_key)} --apply {plan.token}`"
        )


__all__ = ["handle_link_adopt_project"]
