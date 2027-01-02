"""The 13 runs that had finished when the log of standing tasks was planned.

They are the real runs of three tasks, with made-up names. Their agents ended
before SASE saved endings, and all but two had been dismissed. What is left of
each agent is what was left of the real one.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from sase.ace.dismissed_agents import dismissed_bundles_dir
from sase.agent._user_kill_intent import write_user_kill_intent
from sase.axe.standing_open_run import OpenRun
from sase.axe.standing_reviewed import save_verdict
from sase.bead.changes.origin import bead_event_origin
from sase.bead.model import BeadWorksOn, Issue, IssueType, Resolution
from sase.core import bead_mutation_facade as store
from sase.core.time import get_timezone
from tests._bead_cancel_helpers import PROJECT
from tests._bead_stop_helpers import age, write_marker
from tests._standing_launch_helpers import ROUTINE, StandingWorld

IMPORT_ERROR = (
    "ImportError: cannot import name 'resolve' from 'sase.beads' "
    "(/home/somebody/projects/sase/src/sase/beads.py)"
)
CLEAN_IMPORT_ERROR = (
    "ImportError: cannot import name 'resolve' from 'sase.beads' (beads.py)"
)


@dataclass(frozen=True)
class AgentCase:
    """What is left of one agent, and what its bead has to say about it."""

    left: Literal["done", "archived", "crashed", "queued"]
    outcome: str = "done"
    kind: str | None = None
    text: str | None = None
    turns: int = 1


@dataclass(frozen=True)
class RunCase:
    """One finished run."""

    name: str
    task: Literal["files", "docs", "release"]
    verdict: str
    item: str
    agents: tuple[AgentCase, ...] = ()
    summary: str = "no longer found"
    story: Literal["fixed", "no agent", "fell short", "crashed"] = "fixed"
    """What the log has to make of it."""


_DONE = AgentCase("done")
_ARCHIVED = AgentCase("archived")
_CRASHED = AgentCase(
    "crashed", "failed", "crashed_before_reply", text=CLEAN_IMPORT_ERROR
)
_QUEUED = AgentCase("queued", "stopped", "never_started")
_STILL_FAILS = "the check still fails"

#: Oldest first within each task.
RUN_CASES = (
    RunCase(
        "29r",
        "files",
        "interrupted",
        "src/plan_host.py",
        summary="No agent started: the launch gave no agent",
        story="no agent",
    ),
    RunCase("29s", "files", "fixed", "src/scaled.py", (_ARCHIVED,)),
    RunCase(
        "29u",
        "files",
        "interrupted",
        "src/work_task.py",
        (_QUEUED,),
        "still 888 lines",
        "no agent",
    ),
    RunCase(
        "29x",
        "files",
        "missed",
        "src/work_task.py",
        (_CRASHED,),
        "888 → 892 lines",
        "crashed",
    ),
    RunCase("2a9", "files", "fixed", "src/work_task.py", (_ARCHIVED,)),
    # Its fix landed, but it was dismissed before the check. The verdict stays.
    RunCase("2al", "files", "interrupted", "tests/test_queue.py", (_ARCHIVED,)),
    RunCase("2ar", "files", "fixed", "tests/test_modal.py", (_DONE,)),
    RunCase("2au", "files", "fixed", "tests/test_chain.py", (_DONE,)),
    RunCase("2aw", "files", "fixed", "tests/test_loading.py", (_DONE,)),
    RunCase(
        "1bb", "docs", "missed", PROJECT, (_CRASHED, _QUEUED), _STILL_FAILS, "crashed"
    ),
    RunCase(
        "1bk", "docs", "missed", PROJECT, (_CRASHED, _QUEUED), _STILL_FAILS, "crashed"
    ),
    RunCase(
        "1bj",
        "release",
        "missed",
        "release v1",
        (replace(_DONE, turns=2),),
        story="fell short",
    ),
    RunCase("1bs", "release", "fixed", "release v1", (replace(_DONE, turns=3),)),
)


@dataclass
class RunHistory:
    """Records the cases of one task in a store, and what their agents left."""

    standing: StandingWorld
    task: Issue

    def add(self, case: RunCase) -> Issue:
        """Record *case* as an older SASE did, and return its closed bead."""
        bead = self._reviewed(case) if case.task == "release" else self._run(case)
        for number, agent in enumerate(case.agents):
            self._leave(bead.id, f"{case.name}.{number}", agent)
        return bead

    def _run(self, case: RunCase) -> Issue:
        beads_dir = self.standing.beads_dir
        with bead_event_origin("host"):
            run, _ = store.start_standing_run(
                beads_dir,
                {
                    "standing_id": self.task.id,
                    "external_ref": f"job-run:{ROUTINE}/files/{case.name}",
                    "title": case.item,
                    "size": "small",
                    "item": case.item,
                    "evidence": "888 lines",
                },
            )
            missed = [case.item] if case.verdict == "missed" else []
            settled, _ = store.settle_standing_run(
                beads_dir,
                run.id,
                {
                    "verdict": case.verdict,
                    "summary": case.summary,
                    "verify": "Check again",
                    "no_evidence": "A test",
                    "missed_items": missed,
                },
            )
        return settled

    def _reviewed(self, case: RunCase) -> Issue:
        """Record a run that a person reviewed. Only a local file has its verdict."""
        beads = self.standing.cancel.store
        with bead_event_origin("bridge"):
            bead = beads.create(
                case.item,
                IssueType.TASK,
                size="small",
                task_type="bug",
                works_on=BeadWorksOn(bead_id=self.task.id, close="never"),
                creation_reason="A reviewed run",
            )
            store.record_return(
                self.standing.beads_dir,
                bead.id,
                outcome="done",
                summary="Repaired it",
                verify="Look at it",
                no_evidence="A test",
            )
            beads.close([bead.id], resolution=Resolution.DONE, reason="Reviewed")
        bead = self.standing.bead(bead.id)
        missed = [case.item] if case.verdict == "missed" else []
        asked = OpenRun(
            routine=ROUTINE,
            job="files",
            run_id=case.name,
            started_at=bead.created_at,
            project=PROJECT,
            key=self.task.external_ref.removeprefix("standing:"),
            findings=[{"item": case.item, "evidence": "late"}],
            review=True,
        )
        save_verdict(asked, bead, {"verdict": case.verdict, "missed_items": missed})
        return bead

    def _leave(self, bead_id: str, name: str, agent: AgentCase) -> None:
        for number in range(agent.turns):
            last = number == agent.turns - 1
            turn = name if agent.turns == 1 else f"{name}--{number}"
            self._leave_turn(bead_id, name, turn, agent, last=last)

    def _leave_turn(
        self, bead_id: str, session: str, name: str, agent: AgentCase, *, last: bool
    ) -> None:
        runs = Path(os.environ["SASE_HOME"], "projects", PROJECT, "artifacts/ace-run")
        moment = datetime.now(get_timezone())
        # A directory is named by the second in which its turn started.
        while (directory := runs / moment.strftime("%Y%m/%d/%Y%m%d%H%M%S")).exists():
            moment += timedelta(seconds=1)
        turn, stamp = str(directory), directory.name
        meta: dict[str, Any] = {
            "name": name,
            "agent_session": session,
            "launch_bead_id": bead_id,
            "model": "opus",
            # No process can have this number.
            "pid": 2**22 + 1,
            "process_identity": f"boot:{stamp}",
        }
        if agent.left != "queued":
            meta["run_started_at"] = datetime.now(UTC).isoformat()
            meta["stopped_at"] = moment.astimezone(UTC).isoformat()
        write_marker(turn, "agent_meta.json", meta)
        if agent.left in ("done", "archived"):
            Path(turn, "live_reply.md").write_text("I split it.")
        if agent.left == "done":
            outcome = "completed" if last else "monitored"
            write_marker(turn, "done.json", {"outcome": outcome})
        elif agent.left == "queued":
            write_user_kill_intent(turn, pid=meta["pid"], source="test")
        bundle = {"process_identity": meta["process_identity"], "raw_suffix": stamp}
        status = {"archived": "DONE", "crashed": "FAILED", "queued": "QUEUED"}
        if agent.left in status:
            if agent.left == "crashed":
                bundle["error_message"] = IMPORT_ERROR
            shard = dismissed_bundles_dir() / stamp[:6]
            shard.mkdir(parents=True, exist_ok=True)
            bundle["status"] = status[agent.left]
            (shard / f"{stamp}.json").write_text(json.dumps(bundle))
        age(turn, 1)


__all__ = [
    "CLEAN_IMPORT_ERROR",
    "IMPORT_ERROR",
    "RUN_CASES",
    "AgentCase",
    "RunCase",
    "RunHistory",
]
