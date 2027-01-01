"""Which plan ``sase bead work <tale>`` means, and whether it was approved."""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.plan_approval_receipts import receipt_path_for
from tests._plan_coder_helpers import (
    coder_world,  # noqa: F401 (registers the coders fixture)
    takeover_world,  # noqa: F401 (registers the world fixture)
)
from tests._tale_work_helpers import (
    TaleWorld,
    tale_world,  # noqa: F401 (registers the tales fixture)
)

REF = "plan:202612/work.md"

ACCEPTED = """\
decisions:
  unused:
    ask: What should happen to the old code?
    choices:
      keep: Keep it
      drop: Drop it
    default: keep
    why: somebody may still need it
    answer: drop
decided_by: reviewer
decided_via: tui
"""


def _coder_of(tales: TaleWorld, target: str) -> str:
    ran = tales.run(target, "-y")
    assert ran.code == 0, ran.text
    [prompt] = ran.prompts
    return prompt


# --- Naming a plan ---------------------------------------------------------------


@pytest.mark.parametrize("how", ["proposal", "archived", REF, REF[5:], "work.md"])
def test_every_name_of_an_approved_plan_works(tales: TaleWorld, how: str) -> None:
    bead = tales.task()
    proposal = tales.proposal(bead)
    tales.approve(proposal)
    target = {"proposal": str(proposal), "archived": str(tales.archive / REF[5:])}

    prompt = _coder_of(tales, target.get(how, how))

    assert f"#coder({REF})" in prompt
    assert f"%id(bead={bead})" in prompt


def test_a_reference_works_from_another_directory(
    tales: TaleWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    _bead, ref = tales.approved_tale()
    elsewhere = tales.root / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)

    assert f"#coder({ref})" in _coder_of(tales, ref)


@pytest.mark.parametrize("target", ["nope.md", "plan:202612/nope.md", "./nope.md"])
def test_a_missing_plan_is_named(tales: TaleWorld, target: str) -> None:
    assert f"no plan file matches {target}" in tales.refused(target)


def test_a_name_of_two_proposals_lists_both(tales: TaleWorld) -> None:
    first = tales.proposal(tales.task(), month="202611")
    second = tales.proposal(tales.task(), month="202612")

    refusal = tales.refused("work.md")

    assert "matches more than one plan" in refusal
    assert str(first) in refusal
    assert str(second) in refusal


def test_a_name_without_an_ending_stays_a_bead_id(tales: TaleWorld) -> None:
    tales.approved_tale()

    refusal = tales.refused("work")

    assert "plan" not in refusal.lower()


# --- Proof of the approval -------------------------------------------------------


@pytest.mark.parametrize("proof", ["link", "commit"])
def test_the_archive_alone_can_prove_an_approval(tales: TaleWorld, proof: str) -> None:
    """Another machine approved the plan, so there is no proposal and no receipt."""
    bead = tales.task()
    proposal = tales.proposal(bead)
    ref = tales.archived(proposal, approved=proof == "commit")
    if proof == "link":
        tales.link(bead, ref)
    proposal.unlink()

    prompt = _coder_of(tales, ref)

    assert f"#coder({ref})" in prompt
    assert f"%id(bead={bead})" in prompt


def test_an_archived_plan_that_nothing_vouches_for(tales: TaleWorld) -> None:
    proposal = tales.proposal(tales.task())
    ref = tales.archived(proposal, approved=False)
    proposal.unlink()

    assert "nothing shows that it was approved" in tales.refused(ref)


def test_an_archived_plan_that_was_edited_later(tales: TaleWorld) -> None:
    bead = tales.task()
    proposal = tales.proposal(bead)
    ref = tales.archived(proposal)
    tales.link(bead, ref)
    proposal.unlink()
    copy = tales.archive / REF[5:]
    copy.write_text(copy.read_text(encoding="utf-8") + "More.\n", encoding="utf-8")

    assert "nothing shows that it was approved" in tales.refused(ref)


def test_a_month_later_archived_copy_still_finds_its_proposal(
    tales: TaleWorld,
) -> None:
    proposal = tales.proposal(tales.task(), month="202611")
    ref = tales.approve(proposal, month="202612")

    assert f"#coder({ref})" in _coder_of(tales, ref)
    assert tales.receipt(proposal).coder_pid is not None


def test_a_proposal_does_not_speak_for_another_plan_of_its_name(
    tales: TaleWorld,
) -> None:
    """The archive has an approved plan where a different proposal lies locally."""
    bead = tales.task()
    original = tales.proposal(bead, title="The approved one")
    ref = tales.archived(original)
    tales.link(bead, ref)
    local = tales.proposal(tales.task(), title="Another one")

    assert f"bead={bead})" in _coder_of(tales, ref)
    refusal = tales.refused(str(local))
    assert "another plan is archived as" in refusal
    assert f"sase bead work {ref}" in refusal


def test_the_receipt_of_another_plan_is_neither_used_nor_replaced(
    tales: TaleWorld,
) -> None:
    bead = tales.task()
    proposal = tales.proposal(bead)
    ref = tales.archived(proposal)
    tales.link(bead, ref)
    proposal.unlink()
    from sase.plan_approval_receipts import (
        DirectApprovalReceipt,
        write_direct_approval_receipt,
    )

    source = (tales.archive / REF[5:]).resolve()
    write_direct_approval_receipt(
        DirectApprovalReceipt(
            plan_path=str(source),
            action="reject",
            approved_at="2026-12-23T12:00:00Z",
            project="other",
            plan_archive_ref="plan:202612/other.md",
        )
    )
    receipt = Path(receipt_path_for(source))
    before = receipt.read_bytes()

    ran = tales.run(ref, "-y")

    assert ran.code == 0, ran.text
    assert len(ran.prompts) == 1
    assert "belongs to another plan" in ran.err
    assert receipt.read_bytes() == before


def test_a_plan_decided_elsewhere_is_not_approved_again_by_accident(
    tales: TaleWorld,
) -> None:
    proposal = tales.proposal(tales.task(), extra="decided_by: reviewer")

    refusal = tales.refused(str(proposal))

    assert "no record of its approval" in refusal
    assert f"sase plan approve {proposal}" in refusal


def test_an_accepted_answer_survives(tales: TaleWorld) -> None:
    """The archive has the answer that the person chose, and not the default."""
    bead = tales.task()
    proposal = tales.proposal(bead, extra=ACCEPTED)
    ref = tales.approve(proposal)
    copy = tales.archive / REF[5:]
    before = (copy.read_bytes(), proposal.read_bytes())

    ran = tales.run(ref, "-y")

    assert ran.code == 0, ran.text
    assert "(default)" not in ran.out
    assert (copy.read_bytes(), proposal.read_bytes()) == before


def test_a_plan_of_another_project_is_not_mixed_up(tales: TaleWorld) -> None:
    proposal = tales.proposal(tales.task(), project="other")

    refusal = tales.refused(str(proposal))

    assert "other" in refusal
