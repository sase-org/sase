"""A bead that one agent holds, and other agents that want it."""

from __future__ import annotations

import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from sase.agent.bead_takeover import (
    BeadTakeoverPermission,
    BeadTakeoverRefusedError,
    consume_bead_takeover_permission,
    refuse_or_stamp_takeover,
)
from sase.axe.run_agent_runner_bead import claim_bead_for_agent_launch
from sase.bead.model import Issue, Status
from sase.bead.project import BeadProject
from sase.core.bead_mutation_facade import recover_failed_closes
from sase.sdd.store import SddStore, write_sdd_store_record
from tests._bead_cancel_helpers import PROJECT, CancelWorld, cancel_store
from tests._bead_stop_helpers import finish, index_turns
from tests.sdd_store._helpers import clone, commit_all, git, init_bare_repo

LONG_AGO = 3600.0


def ended_turn(
    world: CancelWorld,
    name: str,
    *,
    ago: float = LONG_AGO,
    outcome: str = "failed",
    **meta: Any,
) -> str:
    """Record an agent that ended *ago* seconds before now."""
    turn = world.turn(name=name, run_started_at="2026-12-23T12:00:00Z", **meta)
    finish(turn, outcome, name=name, finished_at=time.time() - ago)
    index_turns()
    return turn


def failed_close(world: CancelWorld, holder: str) -> str:
    """Close a bead of *holder*, and then fail to commit the work that closed it."""
    turn = ended_turn(world, holder)
    bead_id = world.task()
    world.store.update(bead_id, status="in_progress", assignee=holder)
    with world.monkeypatch.context() as patch:
        patch.setenv("SASE_AGENT", "1")
        patch.setenv("SASE_AGENT_NAME", holder)
        patch.setenv("SASE_ARTIFACTS_DIR", turn)
        patch.setenv("SASE_AGENT_TIMESTAMP", "run-1")
        world.store.close([bead_id])
    report = recover_failed_closes(
        world.store.beads_dir,
        {
            "run_id": "run-1",
            "failed_at": "2026-12-23T12:30:00Z",
            "failure_code": "stitch_failed",
            "evidence_locations": ["/evidence/work.patch"],
            "note": "STITCH FAILED: hook failed",
            "actor": holder,
        },
    )
    assert report["changed"], report
    return bead_id


@dataclass
class TakeoverWorld(CancelWorld):
    """One published bead store, with a clone of it in every workspace."""

    root: Path = Path()

    def publish(self) -> None:
        """Send what the project's own checkout holds to everybody."""
        commit_all(self.root / "canonical", "Update beads")
        git(["push", "origin", "main"], self.root / "canonical")

    def held_bead(self, holder: str, status: Status = Status.IN_PROGRESS) -> str:
        bead_id = self.task()
        self.store.update(bead_id, status=status.value, assignee=holder)
        self.publish()
        return bead_id

    def ended_turn(self, name: str, **options: Any) -> str:
        return ended_turn(self, name, **options)

    def failed_close(self, holder: str) -> str:
        bead_id = failed_close(self, holder)
        self.publish()
        return bead_id

    def launch(
        self, bead_id: str, name: str = "newcomer", **env: str
    ) -> BeadTakeoverPermission | None:
        """Ask for a launch; return the permission it hands to its runner."""
        launched = refuse_or_stamp_takeover(
            PROJECT, f"%id({name}, bead={bead_id}) Do the work", env
        )
        return consume_bead_takeover_permission(launched, bead_id)

    def refused(self, bead_id: str, name: str = "newcomer", **env: str) -> str:
        with pytest.raises(BeadTakeoverRefusedError) as refused:
            self.launch(bead_id, name, **env)
        return str(refused.value)

    def claim(
        self,
        bead_id: str,
        name: str = "newcomer",
        *,
        workspace: int = 2,
        permission: BeadTakeoverPermission | None = None,
        **kwargs: Any,
    ) -> Issue:
        """Claim the bead the way a runner in *workspace* does."""
        checkout = self.root / f"repo_{workspace}"
        checkout.mkdir(exist_ok=True)
        return claim_bead_for_agent_launch(
            agent_name=name,
            bead_id=bead_id,
            workspace_dir=str(checkout),
            workspace_num=workspace,
            artifacts_dir=str(self.root / "artifacts"),
            project_name=PROJECT,
            takeover=permission,
            **kwargs,
        )

    def published(self, bead_id: str) -> Issue:
        """Return the bead as a fresh clone of the remote shows it."""
        target = self.root / f"look-{time.monotonic_ns()}"
        clone(self.root / "beads.git", target)
        with BeadProject(target, beads_dirname=".") as project:
            return project.show(bead_id)


@pytest.fixture(name="world")
def takeover_world(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TakeoverWorld]:
    remote = tmp_path / "beads.git"
    canonical = tmp_path / "canonical"
    init_bare_repo(remote)
    clone(remote, canonical)
    primary = tmp_path / "repo"
    primary.mkdir()
    write_sdd_store_record(
        primary,
        {
            "schema_version": 3,
            "storage": "sidecar_repos",
            "provider": "github",
            "sidecars": {
                kind: {
                    "repo": f"owner/repo--{kind}",
                    "remote_url": str(tmp_path / f"{kind}.git"),
                }
                for kind in ("plans", "research", "beads")
            },
        },
    )

    def store_of(workspace_dir: str | Path, _num: int = 0) -> SddStore:
        repos = Path(workspace_dir) / "sase" / "repos"
        return SddStore(
            storage="sidecar_repos",
            sdd_dir=repos / "plans",
            repo_root=repos / "plans",
            beads_dir=repos / "beads",
        )

    monkeypatch.setattr("sase.sdd.store.resolve_sdd_store", store_of)
    with BeadProject.init(canonical, beads_dirname=".") as store:
        cancel_store(store, tmp_path, monkeypatch)
        world = TakeoverWorld(store, monkeypatch, root=tmp_path)
        commit_all(canonical, "Initialize beads store")
        git(["push", "-u", "origin", "main"], canonical)
        yield world


def note_texts(issue: Issue) -> list[str]:
    return [note.text for note in issue.notes]
