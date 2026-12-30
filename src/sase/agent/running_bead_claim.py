"""Claim a bead for an agent that is already running."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from sase.agent.bead_takeover import BeadTakeoverPermission
from sase.bead.model import Issue


# symvision: https://github.com/bobs-org/sase-bob.git
@dataclass(frozen=True, slots=True)
class RunningBeadClaim:
    """A claimed bead, and what its new agent should know about the earlier one."""

    issue: Issue
    taken_over_from: str | None = None
    notice: str | None = None


# symvision: https://github.com/bobs-org/sase-bob.git
def claim_bead_for_running_agent(
    project: str,
    bead_id: str,
    *,
    agent_name: str,
    artifacts_dir: Path | str,
    session: str | None = None,
    run_id: str | None = None,
) -> RunningBeadClaim:
    """Claim *bead_id* for *agent_name*, taking it over if the rule allows it.

    It follows the same rule as a launch: a free bead is claimed, and another
    agent's bead only once that agent has provably ended. The claim is committed
    and published when this returns. Raises
    :class:`~sase.agent.bead_takeover.BeadTakeoverRefusedError`, whose text names
    the next command, when the bead stays with the agent that has it, and
    ``RuntimeError`` when the claim cannot be written.
    """
    from sase.axe.run_agent_runner_bead import claim_bead_for_agent_launch
    from sase.bead.background_store import writable_bead_store_for_machine
    from sase.bead.takeover import BeadTakeoverCheck
    from sase.bead.takeover_messages import takeover_notice
    from sase.sdd.store import resolve_sdd_store

    taken_over: list[BeadTakeoverCheck] = []
    with writable_bead_store_for_machine(
        project,
        workflow="bead-claim",
        holder=agent_name,
        prefer_existing_claim=True,
    ) as writable:
        workspace_dir = writable.context.checkout_dir
        workspace_num = writable.context.workspace_num
        if resolve_sdd_store(workspace_dir, workspace_num).is_in_tree:
            # The leased checkout is thrown away, and the claim would go with it.
            raise RuntimeError(
                f"{project} keeps its beads in its code repository, "
                f"so claim {bead_id} there with `sase bead update`"
            )
        issue = claim_bead_for_agent_launch(
            agent_name=agent_name,
            bead_id=bead_id,
            workspace_dir=str(workspace_dir),
            workspace_num=workspace_num,
            artifacts_dir=str(artifacts_dir),
            project_name=project,
            session_owner=session,
            takeover=BeadTakeoverPermission(bead_id, None),
            on_takeover=taken_over.append,
            run_id=run_id,
        )
    if not taken_over:
        return RunningBeadClaim(issue)
    [check] = taken_over
    return RunningBeadClaim(issue, check.decision.earlier_owner, takeover_notice(check))


__all__ = ["RunningBeadClaim", "claim_bead_for_running_agent"]
