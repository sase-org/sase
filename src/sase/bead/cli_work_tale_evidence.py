"""Find out whether a tale was approved, and which records are really about it.

An approval leaves up to three things: a copy in the project's plan archive, a
receipt or a handled gate for the proposal, and a link on the task. The proposal
and the archived copy may be in different months, and two plans may share a name.
So a record counts only when its project, task and archive reference all match.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import re
import shlex
from typing import TYPE_CHECKING, Any

from sase.bead.cli_work_tale_lookup import TaleWorkError
from sase.main.plan_direct_approval_recovery import (
    CODER_OWING_ACTIONS,
    CoderRecovery,
)

if TYPE_CHECKING:
    from sase.bead.model import Issue
    from sase.main.plan_pending_diagnosis import PlanGateHistory
    from sase.plan_approval_receipts import DirectApprovalReceipt

_SHARD = re.compile(r"[0-9]{6}")


@dataclass(frozen=True)
class TaleEvidence:
    """What is known about the approval of one tale."""

    source: Path
    """The plan that the approval records belong to: the proposal, if it is known."""
    approved: bool = False
    archived: Path | None = None
    """The approved copy in the project's plan archive."""
    ref: str | None = None
    recovery: CoderRecovery | None = None
    """The approval itself, when this machine has no record of it."""
    receipt_is_foreign: bool = False


def tale_evidence(plan: Path, *, project: str, issue: Issue) -> TaleEvidence:
    """Return what is known about the approval of *plan* for the task *issue*.

    Raises :class:`TaleWorkError` for an archived copy that nobody approved, and
    for records that contradict each other.
    """
    archive = _archive_of(plan, project)
    if archive is not None:
        return _archived_evidence(archive, project=project, issue=issue)
    return _proposal_evidence(plan, project=project, issue=issue)


@dataclass(frozen=True)
class _ArchivedPlan:
    root: Path
    sharded: str

    @property
    def path(self) -> Path:
        return self.root / self.sharded

    @property
    def ref(self) -> str:
        return f"plan:{self.sharded}"


def _archive_of(plan: Path, project: str) -> _ArchivedPlan | None:
    """Return the archive entry that *plan* is, in the project's own archive.

    Every checkout has a clone of the archive. The project's own one is current.
    """
    from sase.bead.cli_detail_context import plan_reference_roots
    from sase.core.paths import sase_subdir

    if not _SHARD.fullmatch(plan.parent.name):
        return None
    root = plan.parent.parent.resolve(strict=False)
    if root == sase_subdir("plans").resolve(strict=False):
        return None
    own = _project_archive(project)
    if root != own and root not in plan_reference_roots()[:1]:
        if not (root / ".git").exists():
            return None
    sharded = f"{plan.parent.name}/{plan.name}"
    if own is not None and (own / sharded).is_file():
        root = own
    return _ArchivedPlan(root, sharded)


def _project_archive(project: str) -> Path | None:
    from sase.bead.store_locator import canonical_plans_dir_for_project

    root = canonical_plans_dir_for_project(project)
    return None if root is None else root.resolve(strict=False)


# --- An archived copy ------------------------------------------------------------


def _archived_evidence(
    archive: _ArchivedPlan, *, project: str, issue: Issue
) -> TaleEvidence:
    """Match the archived copy to its proposal, or prove its approval without one."""
    proposal = _approved_proposal(archive.ref, project=project, issue=issue)
    source = (proposal or archive.path).expanduser().resolve(strict=False)
    foreign = _foreign_receipt(source, project=project, ref=archive.ref) is not None
    recovery = None
    if proposal is None:
        recovery = _approval_in_archive(archive, issue)
        if recovery is None:
            raise TaleWorkError(
                f"{archive.ref} is in the plan archive, but nothing shows that it was "
                f"approved for {issue.id} as it is now: this machine has no record of its "
                "approval, and neither a link on the task nor an approval commit "
                "vouches for the file.\n"
                "To approve it, pass its proposal to sase plan approve."
            )
    return TaleEvidence(
        source=source,
        approved=True,
        archived=archive.path,
        ref=archive.ref,
        recovery=recovery,
        receipt_is_foreign=foreign,
    )


def _approved_proposal(ref: str, *, project: str, issue: Issue) -> Path | None:
    """Return the proposal whose recorded approval put *ref* into the archive."""
    from sase.plan_approval_receipts import iter_direct_approval_receipts

    for receipt in iter_direct_approval_receipts():
        if (
            receipt.plan_archive_ref == ref
            and receipt.action in CODER_OWING_ACTIONS
            and _same_project(receipt.project, project)
            and _is_for_task(Path(receipt.plan_path), issue.id)
        ):
            return Path(receipt.plan_path)
    for proposal, history in _handled_gates():
        from sase._plan_approval_artifacts import resolve_plan_action_project_name
        from sase.main.plan_pending_diagnosis import gate_history_committed_ref

        if (
            gate_history_committed_ref(history) == ref
            and _owes_a_coder(history)
            and _same_project(
                resolve_plan_action_project_name(history.action_data or {}), project
            )
            and _is_for_task(proposal, issue.id)
        ):
            return proposal
    return None


def _handled_gates() -> list[tuple[Path, PlanGateHistory]]:
    from sase.main.plan_pending_diagnosis import classify_plan_gate_history
    from sase.notifications.pending_actions import read_pending_action_store

    actions = read_pending_action_store(include_legacy=True).get("actions")
    proposals: dict[Path, None] = {}
    for entry in actions.values() if isinstance(actions, dict) else ():
        data = entry.get("action_data") if isinstance(entry, dict) else None
        original = data.get("original_plan_file") if isinstance(data, dict) else None
        if isinstance(original, str) and original:
            proposals[Path(original).expanduser()] = None
    histories = (
        (proposal, classify_plan_gate_history(proposal, use_receipt=False))
        for proposal in proposals
    )
    return [item for item in histories if item[1].kind == "handled"]


def _approval_in_archive(archive: _ArchivedPlan, issue: Issue) -> CoderRecovery | None:
    """Return the approval that the archive itself proves, or ``None``.

    The task's own link names every plan that was approved for it, but it can lag
    behind. The archive's history then tells an approval from a repair.
    """
    from sase.bead.cli_detail_approved_plans import approved_plans_for_detail
    from sase.bead.cli_detail_resolution import IssueDetailIndex
    from sase.sdd.approved_plan_archive import approved_plans

    detail = IssueDetailIndex.from_issues([issue]).resolve(issue)
    linked = [
        plan
        for plan in approved_plans_for_detail(detail, (archive.root,))
        if plan.ref == archive.ref and plan.tier == "tale"
    ]
    if not linked:
        try:
            proven = approved_plans(archive.root, {archive.ref}).get(archive.ref)
        except Exception:  # noqa: BLE001 - what cannot be read proves nothing.
            return None
        if proven is None or proven.sponsor != issue.id:
            return None
    if not _is_committed(archive):
        return None
    return CoderRecovery(
        verdict="recover",
        approved_age=_age(linked[0].approved_at) if linked else "",
        plan_argument=archive.ref,
    )


def _is_committed(archive: _ArchivedPlan) -> bool:
    """Whether the file is what the archive has committed, and not edited since."""
    from sase.workspace_provider._snapshot_git import run_git_bytes

    blob = run_git_bytes(
        archive.root, "--git-dir=.git", "cat-file", "blob", f"HEAD:{archive.sharded}"
    )
    return blob.returncode == 0 and blob.stdout == archive.path.read_bytes()


def _age(moment: datetime | None) -> str:
    if moment is None:
        return ""
    now = datetime.now(moment.tzinfo)
    minutes = int((now - moment).total_seconds()) // 60
    if minutes < 0:
        return ""
    if minutes < 60:
        return f"{minutes}m ago"
    hours = minutes // 60
    return f"{hours}h ago" if hours < 48 else f"{hours // 24}d ago"


# --- A proposal ------------------------------------------------------------------


def _proposal_evidence(plan: Path, *, project: str, issue: Issue) -> TaleEvidence:
    from sase.main.plan_pending_diagnosis import (
        classify_plan_gate_history,
        gate_history_committed_ref,
    )

    source, receipt = _own_receipt(plan, project)
    foreign = _foreign_receipt(source, project=project) is not None
    history = classify_plan_gate_history(source, use_receipt=not foreign)
    if history.kind in ("direct", "handled"):
        if not _owes_a_coder(history):
            # The approval itself refuses this one, and says what was decided.
            return TaleEvidence(source, receipt_is_foreign=foreign)
        ref = (
            receipt.plan_archive_ref
            if receipt is not None
            else gate_history_committed_ref(history)
        )
        return TaleEvidence(
            source,
            approved=True,
            archived=_committed_copy(ref, source, project=project, issue=issue),
            ref=ref,
            receipt_is_foreign=foreign,
        )
    twin = _archived_twin(source, project)
    if twin is not None:
        if _same_plan(source, twin.path):
            return _archived_evidence(twin, project=project, issue=issue)
        raise TaleWorkError(
            f"{source} has no recorded approval, and another plan is archived as "
            f"{twin.ref}. To launch that one: sase bead work {twin.ref}"
        )
    if foreign:
        raise TaleWorkError(
            f"{source} was not approved, and its approval could not be recorded: the "
            f"receipt in its place belongs to another plan. Rename the plan file."
        )
    if (decided_by := _frontmatter(source).get("decided_by")) is not None:
        raise TaleWorkError(
            f"{source} says that {decided_by} decided it, but this machine has no "
            "record of its approval.\nReview it and approve it again: "
            f"sase plan approve {shlex.quote(str(source))}"
        )
    return TaleEvidence(source)


def _own_receipt(plan: Path, project: str) -> tuple[Path, DirectApprovalReceipt | None]:
    """Return the proposal that *plan* became, and its receipt if it has one.

    Approving a plan from another directory copies it to the proposals first.
    """
    from sase.plan_approval_receipts import iter_direct_approval_receipts

    for receipt in iter_direct_approval_receipts():
        if not _same_project(receipt.project, project):
            continue
        adopted = Path(receipt.plan_path)
        if _same_file(receipt.plan_path, plan):
            return adopted, receipt
        if _same_file(receipt.original_path, plan) and _same_plan(adopted, plan):
            return adopted, receipt
    return plan, None


def _foreign_receipt(
    source: Path, *, project: str, ref: str | None = None
) -> DirectApprovalReceipt | None:
    """Return the receipt at *source*'s place if it is about another plan."""
    from sase.plan_approval_receipts import read_direct_approval_receipt

    receipt = read_direct_approval_receipt(source)
    if receipt is None:
        return None
    if _same_project(receipt.project, project) and (
        (ref is not None and receipt.plan_archive_ref == ref)
        or _same_file(receipt.plan_path, source)
    ):
        return None
    return receipt


def _committed_copy(
    ref: str | None, source: Path, *, project: str, issue: Issue
) -> Path | None:
    """Return the archived copy of an approved proposal.

    ``None`` when the approval launched its coder without committing the plan, or
    when the archive of this machine does not have the copy yet.
    """
    if ref is None or not ref.startswith("plan:"):
        return None
    from sase.bead.cli_detail_context import plan_reference_roots

    roots = (_project_archive(project), *plan_reference_roots()[:1])
    for root in dict.fromkeys(root for root in roots if root is not None):
        path = root / ref.removeprefix("plan:")
        if not path.is_file():
            continue
        if _same_plan(source, path) and _is_for_task(path, issue.id):
            return path
        raise TaleWorkError(
            f"the approval of {source} names {ref}, but the archive has another plan "
            "there, so it is not clear which one was approved"
        )
    return None


def _archived_twin(source: Path, project: str) -> _ArchivedPlan | None:
    """Return the archive entry with the month and name of the proposal *source*."""
    root = _project_archive(project)
    if root is None or not _SHARD.fullmatch(source.parent.name):
        return None
    twin = _ArchivedPlan(root, f"{source.parent.name}/{source.name}")
    return twin if twin.path.is_file() else None


# --- Comparing records -----------------------------------------------------------


def _owes_a_coder(history: PlanGateHistory) -> bool:
    from sase.main.plan_pending_diagnosis import refined_gate_history_action

    action = refined_gate_history_action(history) or history.action or ""
    return action.strip().lower() in CODER_OWING_ACTIONS


def _same_project(recorded: str | None, project: str) -> bool:
    from sase.plan_target import canonical_project

    return bool(recorded) and canonical_project(str(recorded)) == project


def _same_file(recorded: str | None, plan: Path) -> bool:
    return bool(recorded) and Path(str(recorded)).expanduser().resolve(
        strict=False
    ) == plan.expanduser().resolve(strict=False)


def _is_for_task(plan: Path, task_id: str) -> bool:
    """Whether *plan* names the task. A proposal that is gone cannot contradict it."""
    return not plan.expanduser().is_file() or _frontmatter(plan).get("bead") == task_id


def _same_plan(left: Path, right: Path) -> bool:
    """Whether two files are copies of one plan.

    Archiving adds fields and formats the text, so only what the author wrote about
    the plan as a whole can be compared. A copy that is gone contradicts nothing.
    """
    if not left.is_file() or not right.is_file():
        return True
    one, other = _frontmatter(left), _frontmatter(right)
    return all(
        _words(one.get(key)) == _words(other.get(key))
        for key in ("title", "goal", "bead", "proposed_by")
    )


def _words(value: object) -> list[str]:
    return str(value or "").split()


def _frontmatter(plan: Path) -> dict[str, Any]:
    from sase.sdd.frontmatter import parse_frontmatter

    try:
        fields, _body, _had = parse_frontmatter(
            plan.expanduser().read_text(encoding="utf-8")
        )
    except Exception:  # noqa: BLE001 - a broken plan says nothing about itself.
        return {}
    return dict(fields)


__all__ = ["TaleEvidence", "tale_evidence"]
