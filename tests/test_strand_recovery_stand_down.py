"""An automatic strand recovery that nobody needs any more ends without starting."""

from __future__ import annotations

import json
import os
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from sase.agent.escalation_ledger import episode_key_for, fail_incident
from sase.agent.launch_bead import launch_bead_env
from sase.axe.run_agent_runner_strand import stand_down
from sase.bead.model import BeadTier, IssueType, Status
from sase.sdd.store import SddStore
from tests._axe_run_agent_runner_retry_helpers import (
    ADMISSION,
    AGENT_INFO,
    BOOTSTRAP,
    LAUNCH,
    base_patches,
    exec_result,
    run_main,
)
from tests._bead_cancel_helpers import (
    PROJECT,
    CancelWorld,
    cancel_world,  # noqa: F401 (registers the world fixture)
    read_json,
)
from tests._escalation_helpers import lineage_meta, rebuild_index, reserve_incident

SESSION = "sess"
INCIDENT = "inc-stand-down"
ATTACHED = f"{SESSION}--esc_1"
STANDALONE = f"escalation-{INCIDENT}"
SUBMITTED = "2999-01-01T00:00:00Z"


@dataclass
class Outcome:
    """What one runner did."""

    artifacts: str
    loop: MagicMock
    queue: MagicMock
    notify: MagicMock

    @property
    def started(self) -> bool:
        return bool(self.loop.called)

    @property
    def done(self) -> dict[str, Any]:
        return read_json(self.artifacts, "done.json")

    def assert_stood_down(self, *reason: str) -> None:
        assert not self.started
        done = self.done
        assert done["outcome"] == "completed"
        assert done["strand_stood_down"] is True
        assert done["response_path"] is None
        for part in reason:
            assert part in done["stop_reason"]
        assert "error" not in done and "traceback" not in done
        self.notify.assert_not_called()


@dataclass
class Recovery:
    """One stranded bead, its incident, and the recovery launched for it."""

    world: CancelWorld
    tmp_path: Path
    monkeypatch: pytest.MonkeyPatch
    bead: str
    name: str = ATTACHED
    known_close: str | None = None
    submitted_at: str = SUBMITTED

    def close(self, resolution: str = "done") -> None:
        self.world.store.close([self.bead], reason=resolution)

    def member(self, name: str, **meta: Any) -> str:
        """Write and index another member of the bead's session."""
        artifacts = self.world.turn(name=name, agent_session=SESSION, **meta)
        rebuild_index()
        return artifacts

    def queued_member(self, name: str) -> None:
        artifacts = self.member(name, agent_session_role="root", pid=os.getpid())
        waiting = {"slot_requested_at": "2026-12-29T13:35:10-05:00"}
        (Path(artifacts) / "waiting.json").write_text(json.dumps(waiting), "utf-8")
        rebuild_index()

    def run(
        self,
        *,
        during_wait: Callable[[], object] = lambda: None,
        in_queue: Callable[[], object] = lambda: None,
        lineage: bool = True,
        claims: bool = False,
    ) -> Outcome:
        """Run the recovery; *claims* lets it reach the real bead claim."""
        home = self.tmp_path / PROJECT
        home.mkdir(exist_ok=True)
        artifacts = self.world.turn()

        def extract(*_args: Any, **_kwargs: Any) -> Any:
            meta = {
                **read_json(artifacts, "agent_meta.json"),
                "name": self.name,
                "pid": os.getpid(),
                "launch_submitted_at": self.submitted_at,
            }
            if self.name.startswith(f"{SESSION}--"):
                meta["agent_session"] = SESSION
            if lineage:
                meta["escalation_lineage"] = {
                    **lineage_meta(INCIDENT),
                    "trigger": "strand",
                }
            Path(artifacts, "agent_meta.json").write_text(json.dumps(meta), "utf-8")
            # The run is indexed as live before it checks, as in production.
            rebuild_index()
            return AGENT_INFO._replace(
                name=self.name, bead_id=self.bead, meta=meta, wait_beads=["proj-other"]
            )

        def queue_for_slot(*_args: Any, claim: Any, **_kwargs: Any) -> str:
            in_queue()
            return str(claim())

        def wait(*_args: Any, **_kwargs: Any) -> bool:
            during_wait()
            return False

        loop = MagicMock(return_value=exec_result(artifacts))
        queue = MagicMock(side_effect=queue_for_slot)
        notify = MagicMock()
        patches = base_patches(artifacts)
        patches[f"{BOOTSTRAP}.extract_directives_and_write_meta"] = extract
        patches[f"{ADMISSION}.wait_for_dependencies"] = MagicMock(side_effect=wait)
        patches[f"{ADMISSION}.wait_for_runner_slot"] = queue
        patches[f"{LAUNCH}.run_execution_loop"] = loop
        patches["sase.axe.run_agent_runner.send_completion_notification"] = notify
        if claims:
            beads_dir = Path(self.world.store.beads_dir)
            store = SddStore("in_tree", beads_dir.parent, beads_dir.parent)
            patches["sase.axe.run_agent_runner_bead._ready_launch_beads_store"] = (
                lambda *_args, **_kwargs: (store, beads_dir)
            )
        else:
            patches[f"{LAUNCH}._promote_bead_claim"] = MagicMock()
        run_main(patches, home, env=launch_bead_env(self.bead, self.known_close))
        return Outcome(artifacts, loop, queue, notify)

    def freeze_admission_store(self) -> None:
        """Let everything but the claim read a store that lags from now on."""
        stale = self.tmp_path / "stale"
        shutil.copytree(self.world.store.beads_dir, stale)
        self.world._route(stale)


@pytest.fixture(autouse=True)
def _collector_reads_the_worlds_store(monkeypatch: pytest.MonkeyPatch) -> None:
    # The collector holds its own reference to the locator that the world routes.
    from sase.bead import _stranded_facts_collect, store_locator

    monkeypatch.setattr(
        _stranded_facts_collect,
        "canonical_beads_dir_for_project",
        lambda name: store_locator.canonical_beads_dir_for_project(name),
    )


def _reserve(payload: dict[str, Any]) -> None:
    key = episode_key_for(
        trigger="strand",
        project=PROJECT,
        bead_id=payload["bead_id"],
        stranded_since=1.0,
    )
    reserve_incident(
        INCIDENT, payload, at=1_765_500_000.0, trigger="strand", episode_key=key
    )


@pytest.fixture(params=[ATTACHED, STANDALONE], ids=["attached", "standalone"])
def recovery(
    request: pytest.FixtureRequest,
    world: CancelWorld,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Recovery:
    bead = world.task()
    world.store.update(bead, status=Status.IN_PROGRESS.value, assignee=SESSION)
    payload: dict[str, Any] = {
        "project": PROJECT,
        "bead_id": bead,
        "stranded_assignee": SESSION,
    }
    if request.param == ATTACHED:
        payload |= {"attach_session": SESSION, "attach_suffix": "esc_1"}
    _reserve(payload)
    found = Recovery(world, tmp_path, monkeypatch, bead, request.param)
    done = {"outcome": "completed", "finished_at": 1.0}
    plan = found.member(f"{SESSION}--plan", agent_session_role="root")
    (Path(plan) / "done.json").write_text(json.dumps(done), "utf-8")
    rebuild_index()
    return found


# --- The two admission checks ----------------------------------------------------------


@pytest.mark.parametrize("moment", ["during_wait", "in_queue"])
def test_a_closed_bead_ends_its_recovery(recovery: Recovery, moment: str) -> None:
    outcome = recovery.run(**{moment: recovery.close})  # type: ignore[arg-type]
    outcome.assert_stood_down(f"{recovery.bead} was closed (done) while")
    assert outcome.queue.called is (moment == "in_queue")


@pytest.mark.parametrize("moment", ["during_wait", "in_queue"])
def test_another_queued_member_keeps_the_bead(recovery: Recovery, moment: str) -> None:
    def queue_one() -> None:
        recovery.queued_member(f"{SESSION}--1")

    outcome = recovery.run(**{moment: queue_one})  # type: ignore[arg-type]
    outcome.assert_stood_down(f"{SESSION}--1 (queued)", recovery.bead)
    assert recovery.world.store.show(recovery.bead).status is Status.IN_PROGRESS


@pytest.mark.parametrize("moment", ["during_wait", "in_queue"])
def test_a_launched_child_epic_ends_the_recovery(
    world: CancelWorld,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    moment: str,
) -> None:
    _epic, phase, _other = world.epic()
    world.store.update(phase, status=Status.IN_PROGRESS.value, assignee=SESSION)
    payload = {"project": PROJECT, "bead_id": phase}
    _reserve(payload)
    rebuild_index()
    children: list[str] = []

    def hand_on() -> None:
        child = world.store.create(
            title="Child",
            issue_type=IssueType.PLAN,
            tier=BeadTier.EPIC,
            parent_id=phase,
            creation_reason="Stand-down test",
        ).id
        world.store.update(child, status=Status.IN_PROGRESS.value)
        children.append(child)

    recovery = Recovery(world, tmp_path, monkeypatch, phase, STANDALONE)
    outcome = recovery.run(**{moment: hand_on})  # type: ignore[arg-type]
    outcome.assert_stood_down(phase, children[0])


def test_a_failed_incident_still_matches(recovery: Recovery) -> None:
    fail_incident(INCIDENT, "successor disappeared")
    recovery.run(in_queue=recovery.close).assert_stood_down(recovery.bead)


def test_a_real_strand_starts(recovery: Recovery) -> None:
    # Its own live run is no other owner.
    assert recovery.run().started


def test_an_unreadable_store_starts_the_recovery(recovery: Recovery) -> None:
    lose = lambda: recovery.world.lose_store(recovery.tmp_path)  # noqa: E731
    assert recovery.run(in_queue=lose).started


def test_a_persons_cancel_wins(recovery: Recovery) -> None:
    outcome = recovery.run(in_queue=lambda: recovery.world.cancel(recovery.bead))
    assert not outcome.started
    assert outcome.done["outcome"] == "stopped"
    assert "strand_stood_down" not in outcome.done


def test_a_followup_with_the_same_lineage_starts(recovery: Recovery) -> None:
    recovery.name = f"{SESSION}--2"
    assert recovery.run(in_queue=recovery.close).started


def test_an_agent_without_lineage_starts(recovery: Recovery) -> None:
    assert recovery.run(in_queue=recovery.close, lineage=False).started


def test_a_launch_that_knows_the_close_starts(recovery: Recovery) -> None:
    recovery.close()
    recovery.known_close = recovery.world.store.show(recovery.bead).close_event_id
    assert recovery.known_close
    assert recovery.run().started


# --- The claim -------------------------------------------------------------------------


@pytest.mark.parametrize("submitted", ["2000-01-01T00:00:00Z", SUBMITTED])
def test_only_the_claim_sees_the_close(recovery: Recovery, submitted: str) -> None:
    """A close is found on both sides of the submission time."""
    recovery.submitted_at = submitted
    recovery.freeze_admission_store()
    recovery.close()
    before = recovery.world.store.show(recovery.bead)

    outcome = recovery.run(claims=True)

    outcome.assert_stood_down(f"{recovery.bead} was closed (done)")
    after = recovery.world.store.show(recovery.bead)
    # No claim and no closed-bead launch note.
    assert (after.assignee, after.notes) == (before.assignee, before.notes)


def test_a_cancel_that_only_the_claim_sees_stops_the_run(recovery: Recovery) -> None:
    recovery.freeze_admission_store()
    recovery.world.cancel(recovery.bead)
    outcome = recovery.run(claims=True)
    assert not outcome.started
    assert outcome.done["outcome"] == "stopped"


def test_an_ordinary_queued_close_still_fails(recovery: Recovery) -> None:
    recovery.submitted_at = "2000-01-01T00:00:00Z"
    recovery.close()
    outcome = recovery.run(claims=True, lineage=False)
    assert not outcome.started
    assert outcome.done["outcome"] == "failed"
    assert "closed_while_queued" in outcome.done["error"]


def test_a_deliberate_closed_launch_still_attaches(recovery: Recovery) -> None:
    recovery.close()
    recovery.known_close = recovery.world.store.show(recovery.bead).close_event_id
    assert recovery.run(claims=True).started
    notes = recovery.world.store.show(recovery.bead).notes
    assert notes[-1].text.startswith("CLOSED-BEAD LAUNCH:")


# --- What it leaves behind ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("inherited", "home_mode", "kept"),
    [(True, False, True), (False, False, False), (True, True, False)],
)
def test_inherited_unsaved_work_is_kept(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    inherited: bool,
    home_mode: bool,
    kept: bool,
) -> None:
    written: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "sase.axe.run_agent_runner_not_started.write_done_marker_and_update_index",
        lambda _dir, marker: written.append(marker),
    )
    fields = (
        "cl_name project_file timestamp artifacts_timestamp workspace_dir output_path "
        "agent_name agent_model agent_llm_provider agent_vcs_provider"
    )
    state = SimpleNamespace(
        **dict.fromkeys(fields.split(), "x"),
        artifacts_dir=str(tmp_path),
        workspace_num=1,
        agent_hidden=False,
        is_home_mode=home_mode,
    )
    bootstrap = SimpleNamespace(inherited_commit_finalizer_baseline=inherited)

    stand_down(state, bootstrap, "not needed")  # type: ignore[arg-type]

    assert state.keep_unsaved_work is kept
    assert (state.success, state.exec_outcome) == (True, "completed")
    assert state.suppress_completion_notification is True
    assert written[0]["strand_stood_down"] is True
