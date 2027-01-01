"""Tales with task beads and approvals, for tests of ``sase bead work <tale>``."""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
import re
from typing import Any
from unittest.mock import patch

import pytest

from sase.core.paths import sase_subdir
from sase.plan_approval_receipts import (
    DirectApprovalReceipt,
    write_direct_approval_receipt,
)
from tests._bead_cancel_helpers import PROJECT
from tests._plan_coder_helpers import CoderWorld
from tests.sdd_store._helpers import clone, commit_all, git, init_bare_repo

MONTH = "202612"


@dataclass
class Ran:
    """What one command did."""

    code: int
    out: str
    err: str
    prompts: list[str]
    envs: list[dict[str, str]]

    @property
    def text(self) -> str:
        return self.out + self.err

    @property
    def json(self) -> dict[str, Any]:
        loaded = json.loads(self.out)
        assert isinstance(loaded, dict)
        return loaded


@dataclass
class TaleWorld:
    """One project with beads, agents, proposals and a plan archive."""

    coders: CoderWorld
    capsys: pytest.CaptureFixture[str]
    envs: list[dict[str, str]] = field(default_factory=list)

    @property
    def root(self) -> Path:
        return self.coders.beads.root

    @property
    def archive(self) -> Path:
        return self.root / "archive"

    def task(self, holder: str | None = None) -> str:
        """Create an open task, or one in progress that *holder* was given."""
        beads = self.coders.beads
        if holder is not None:
            return beads.held_bead(holder)
        bead = beads.task()
        beads.publish()
        return bead

    def proposal(
        self,
        bead: str | None,
        name: str = "work",
        *,
        month: str = MONTH,
        title: str = "Work",
        planner: str | None = None,
        project: str | None = PROJECT,
        extra: str = "",
    ) -> Path:
        """Write a tale the way an agent proposes it."""
        path = sase_subdir("plans") / month / f"{name}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        fields = {
            "tier": "tale",
            "title": title,
            "goal": "Do the work",
            "size": "small",
            "project": project,
            "bead": bead,
            "proposed_by": planner,
        }
        lines = [f"{key}: {value}" for key, value in fields.items() if value]
        path.write_text(
            "\n".join(["---", *lines, *extra.splitlines(), "---", "# Plan", "", "Do."])
            + "\n",
            encoding="utf-8",
        )
        return path

    def archived(
        self, proposal: Path, *, approved: bool = True, month: str = MONTH
    ) -> str:
        """Commit a copy of *proposal* to the plan archive and return its reference."""
        sharded = f"{month}/{proposal.name}"
        copy = self.archive / sharded
        copy.parent.mkdir(exist_ok=True)
        copy.write_text(
            re.sub(r"(?m)^project: .*\n", "", proposal.read_text(encoding="utf-8")),
            encoding="utf-8",
        )
        verb = "Archive approved plan" if approved else "Repair plan"
        commit_all(self.archive, f"{verb} {sharded}")
        git(["push", "origin", "main"], self.archive)
        return f"plan:{sharded}"

    def approve(self, proposal: Path, *, month: str = MONTH, **receipt: Any) -> str:
        """Record that a person approved *proposal*, and return its reference."""
        ref = self.archived(proposal, month=month)
        fields: dict[str, Any] = {
            "plan_path": str(proposal),
            "action": "tale",
            "approved_at": "2026-12-23T12:00:00Z",
            "project": PROJECT,
            "plan_archive_ref": ref,
            "saved_plan_path": str(self.archive / ref.removeprefix("plan:")),
            **receipt,
        }
        write_direct_approval_receipt(DirectApprovalReceipt(**fields))
        return ref

    def approved_tale(
        self, holder: str | None = None, **proposal: Any
    ) -> tuple[str, str]:
        """Return a task and the reference of its approved tale."""
        bead = self.task(holder)
        return bead, self.approve(self.proposal(bead, **proposal))

    def link(self, bead: str, ref: str) -> None:
        """Link *ref* to the task the way an approval does."""
        from sase.sdd.artifact_link_beads import add_bead_endpoint_link

        add_bead_endpoint_link(
            self.coders.beads.store.beads_dir,
            issue_id=bead,
            target_ref=ref,
            relation="implements",
            description="approved plan for this task",
            origin="derived",
            direction="in",
        )

    def run(self, *argv: str) -> Ran:
        """Run ``sase bead work`` with *argv*."""
        from sase.bead.cli_work_handler_entry import handle_bead_work
        from sase.main.parser import create_parser

        args = create_parser().parse_args(["bead", "work", *argv])
        self.coders.launched.clear()
        self.envs.clear()
        self.capsys.readouterr()
        code = 0
        try:
            handle_bead_work(args)
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 1
        out, err = self.capsys.readouterr()
        return Ran(code, out, err, list(self.coders.launched), list(self.envs))

    def refused(self, *argv: str, code: int = 1) -> str:
        """Run a launch that must fail before it starts or writes anything.

        With only a target, its preview must fail with the same words.
        """
        before = self.state()
        ran = self.run(*argv, *(("-y",) if len(argv) == 1 else ()))
        assert (ran.code, ran.prompts) == (code, []), ran.text
        if len(argv) == 1:
            preview = self.run(*argv, "-n")
            assert (preview.code, preview.text) == (code, ran.text)
        assert self.state() == before
        return ran.text

    def state(self) -> dict[str, str]:
        """Return everything a launch could write: plans, receipts, and beads."""
        files = [
            path
            for folder in (sase_subdir("plans"), self.archive / MONTH)
            for path in sorted(folder.rglob("*"))
            if path.is_file() and path.suffix != ".lock"
        ]
        files += sorted(sase_subdir("plan_approvals").rglob("*.json"))
        state = {str(path): path.read_text(encoding="utf-8") for path in files}
        for issue in self.coders.beads.store.list_issues():
            state[issue.id] = repr(issue)
        return state

    def receipt(self, proposal: Path) -> DirectApprovalReceipt:
        from sase.plan_approval_receipts import read_direct_approval_receipt

        found = read_direct_approval_receipt(proposal)
        assert found is not None
        return found


@pytest.fixture(name="tales")
def tale_world(
    coders: CoderWorld,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> Iterator[TaleWorld]:
    monkeypatch.setenv("NO_COLOR", "1")
    for name in ("FORCE_COLOR", "CLICOLOR_FORCE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(
        "sase.config._owner.require_agent_owner_identity", lambda: object()
    )
    world = TaleWorld(coders, capsys)
    remote = world.root / "plans.git"
    init_bare_repo(remote)
    clone(remote, world.archive)
    (world.archive / "README.md").write_text("Plans\n", encoding="utf-8")
    commit_all(world.archive, "Initialize plans")
    git(["push", "-u", "origin", "main"], world.archive)
    monkeypatch.setattr(
        "sase.bead.store_locator.canonical_plans_dir_for_project",
        lambda name: world.archive if name == PROJECT else None,
    )
    monkeypatch.setattr(
        "sase._plan_approval_side_effects.preflight_plan_archive_credential",
        lambda _choices: None,
    )

    def archive_plan(_data: object, plan: Path, **_options: object) -> Any:
        from sase._plan_archive_approval import _ApprovedPlanArchive

        ref = world.archived(plan)
        return _ApprovedPlanArchive(world.archive / ref.removeprefix("plan:"), ref)

    monkeypatch.setattr(
        "sase._plan_archive_approval.archive_approved_plan", archive_plan
    )
    from sase.agent import launch_cwd

    real = launch_cwd.launch_agents_from_cwd

    def launch(prompt: str, **options: Any) -> Any:
        world.envs.append(dict(options.get("extra_env") or {}))
        return real(prompt, **options)

    with patch("sase.agent.launch_cwd.launch_agents_from_cwd", launch):
        yield world
