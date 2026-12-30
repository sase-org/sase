"""Best-effort, lease-independent publication of a single approved plan link."""

from __future__ import annotations

from dataclasses import replace
import logging
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sase.sdd.store import SddStore

_LOG = logging.getLogger(__name__)


def start_approved_plan_link(
    store: SddStore,
    path: Path,
    *,
    project: str | None,
    workspace: Path,
    plan_ref: str | None = None,
) -> None:
    """Inspect only the archive just written. Never open a bead store on dispatch."""
    try:
        if os.environ.get("SASE_DISABLE_APPROVED_PLAN_WORKER") or store.is_in_tree:
            return
        from sase.artifact_links.derive._plan_implements import plan_sponsor
        from sase.sdd.plan_refs import canonicalize_plan_reference_from_roots
        from sase.sdd.plan_tiers import parse_plan_frontmatter

        fields, error = parse_plan_frontmatter(path.read_text(encoding="utf-8"))
        if error or not plan_sponsor(fields):
            return
        if not plan_ref:
            plan_ref = canonicalize_plan_reference_from_roots(
                path, roots=(store.kind_root("plans"),)
            )
        if not project:
            from sase.sdd.artifact_link_store import resolve_artifact_link_project_key

            project = resolve_artifact_link_project_key(workspace)
        if project and plan_ref:
            from sase.project_aliases import resolve_project_alias_ref

            _launch(resolve_project_alias_ref(project), plan_ref)
    except Exception:
        # An error may include the private filename. Keep it out of diagnostics.
        _LOG.warning("Could not start plan link worker. The hourly sweep will retry.")


def _launch(project_key: str, plan_ref: str) -> None:
    from sase.bead._sync_logs import new_sync_log_path
    from sase.detach_scope import detach_scope

    launch = detach_scope(
        [sys.executable, "-m", "sase.sdd.approved_plan_links", project_key, plan_ref],
        description="SASE approved plan link",
        unit_prefix="sase-plan-link",
    )
    log_path = new_sync_log_path()
    with log_path.open("a", encoding="utf-8") as log:
        subprocess.Popen(
            launch.argv,
            cwd=log_path.parent,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=launch.start_new_session,
        )


def _attempt(project_key: str, plan_ref: str, deadline: float) -> bool:
    from sase.artifact_links.derive import DerivableDocument
    from sase.bead.workspace import resolve_primary_workspace_for_project
    from sase.sdd.approved_plan_archive import approved_plans
    from sase.sdd.approved_plan_tasks import PlanLinkPass, read_link_beads
    from sase.sdd.artifact_link_derivation import (
        artifact_link_derivation_inputs,
        derive_and_persist_artifact_links,
    )
    from sase.sdd.artifact_link_store import resolve_machine_artifact_link_store

    primary = resolve_primary_workspace_for_project(project_key)
    if primary is None:
        return False
    store = resolve_machine_artifact_link_store(
        project_key, primary, deadline=deadline, require_refresh=True
    )
    root = store.sidecar_roots["plan"]
    plans = approved_plans(root, (plan_ref,), deadline=deadline)
    if not plans:
        return False  # Asynchronous archive publication may not have arrived.
    plan = plans[plan_ref]
    evidence = PlanLinkPass(store)
    missing = evidence.missing(plans)
    beads = evidence.beads
    if beads is None or plan.sponsor not in beads.known:
        return False
    if not missing:
        return True
    inputs = artifact_link_derivation_inputs(store, known_bead_ids=beads.known)
    document = DerivableDocument(plan_ref, root / plan_ref[5:], plan.content)
    outcome = derive_and_persist_artifact_links(
        store,
        [document],
        created_by="sase",
        derivation_inputs=replace(inputs, task_bead_ids=(plan.sponsor,)),
        mutation_origin="machine",
        deadline=deadline,
    )
    if outcome.deferred or outcome.errors or outcome.persisted < outcome.candidates:
        return False
    projected = read_link_beads(store)
    return projected is not None and (plan_ref, plan.sponsor) in projected.approved


def main(argv: list[str] | None = None) -> int:
    """Retry lag, contention and partial publication under one five-minute budget."""
    from sase.sdd._artifact_link_snapshot_memo import artifact_link_snapshot_memo

    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2:
        return 2
    project_key, plan_ref = args
    deadline = time.monotonic() + 300.0
    delay = 2.0
    while time.monotonic() < deadline:
        try:
            with artifact_link_snapshot_memo():
                if _attempt(project_key, plan_ref, deadline):
                    return 0
        except Exception:
            pass
        time.sleep(max(0.0, min(delay, deadline - time.monotonic())))
        delay = min(30.0, delay * 2)
    _LOG.warning("Plan link publication deferred to the hourly sweep.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
