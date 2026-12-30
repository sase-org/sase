"""Read and serialize approval evidence shared by the CLI and detached recovery."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from sase.agent.staged_handoff import StagedHandoffError


class PlanDecided(StagedHandoffError):
    """The archived proposal has already been acted on."""


def present(path: Path) -> bool:
    """Only ENOENT is absence. Broken links and permission failures are unsafe."""
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


@contextmanager
def approval_lock(plan: Path) -> Iterator[None]:
    from sase.notification_gates.durability import file_lock
    from sase.plan_approval_receipts import receipt_path_for

    with file_lock(Path(str(receipt_path_for(plan)) + ".lock"), timeout=30.0):
        yield


def open_plan_gate(plan: Path, *, except_id: str | None = None) -> str | None:
    from sase.main.plan_pending_diagnosis import gate_history_for_plan

    for entry in gate_history_for_plan(plan, strict=True):
        data = entry.get("action_data")
        if not isinstance(data, dict):
            continue
        gate_id = data.get("session_id")
        if except_id and gate_id == except_id:
            continue
        if entry.get("state") not in ("already_handled", "stale"):
            return str(gate_id or entry.get("notification_id") or plan.name)
    return None


def undecided_plan(plan: Path, project: str, staged_id: str) -> str:
    """Prove that neither the direct route nor a gate has decided this plan."""
    from sase.bead.store_locator import canonical_plans_dir_for_project
    from sase.main.plan_pending_diagnosis import classify_plan_gate_history
    from sase.plan_approval_receipts import receipt_path_for
    from sase.sdd.frontmatter import parse_frontmatter

    if not plan.is_absolute() or plan.is_symlink():
        raise StagedHandoffError("invalid plan archive path")
    header, _, had_header = parse_frontmatter(plan.read_text(encoding="utf-8"))
    tier = header.get("tier")
    if not had_header or tier not in ("tale", "epic", "legend"):
        raise StagedHandoffError("missing or invalid archived plan tier")
    if "decided_by" in header:
        raise PlanDecided(
            f"The archived plan records a decision by {header['decided_by']}."
        )
    history = classify_plan_gate_history(plan, strict=True)
    if history.kind in ("direct", "handled"):
        raise PlanDecided(
            f"The plan was already handled ({history.action or history.kind})."
        )
    if present(receipt_path_for(plan)):
        raise StagedHandoffError("unreadable direct approval receipt")
    other = open_plan_gate(plan, except_id=staged_id)
    if other:
        raise PlanDecided(f"Review the existing plan gate {other}.")
    store = canonical_plans_dir_for_project(project)
    if store is None or not store.is_dir():
        raise StagedHandoffError("the project's plan store is unavailable")
    if present(store / plan.parent.name / plan.name):
        raise PlanDecided(f"The plan is already in {project}'s plan store.")
    return str(tier)
