"""Two clones of one bead store, for tests of what an agent is told changed.

A person writes from one clone and the agent reads from the other, which is how
they meet in practice: every agent workspace has its own bead sidecar.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from sase.bead import cli as bead_cli
from sase.bead.changes.session import agent_turn_session_env, start_change_session
from sase.bead.cli_location import BeadsLocation
from sase.bead.model import BeadTier, IssueType
from sase.bead.project import BEADS_DIRNAME_ROOT, BeadProject
from sase.core.agent_identity_facade import AgentOwnerIdentity
from sase.main.bead_change_reminder import remind_of_bead_changes
from sase.main.parser import create_parser
from sase.sdd.store import SddStore
from tests._conftest_environment import redirect_sase_home
from tests.test_bead.sync_test_helpers import configure_git_identity, init_git_repo

AGENT = "worker"


def _git(cwd: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    assert done.returncode == 0, f"git {' '.join(args)} failed in {cwd}:\n{done.stderr}"
    return done.stdout


@dataclass
class BeadChangesWorld:
    """A bead both sides know, the two clones, and who is acting now."""

    person_store: Path
    agent_store: Path
    bead_id: str
    monkeypatch: pytest.MonkeyPatch
    capsys: pytest.CaptureFixture[str]
    tmp_path: Path
    active_store: Path

    def as_person(self) -> None:
        self.active_store = self.person_store
        # Any of these alone would mark the writer as an agent.
        for name in (
            "SASE_AGENT",
            "SASE_AGENT_NAME",
            "SASE_ARTIFACTS_DIR",
            "SASE_BEAD_ID",
        ):
            self.monkeypatch.delenv(name, raising=False)

    def as_agent(self, name: str = AGENT, *, bead_id: str | None = None) -> None:
        self.active_store = self.agent_store
        self.monkeypatch.setenv("SASE_AGENT_NAME", name)
        self.monkeypatch.setenv("SASE_BEAD_ID", bead_id or self.bead_id)

    def as_follower(self, name: str = "helper", **meta: object) -> Path:
        """Act as a swarm member that follows the bead; return its run directory."""
        self.as_agent(name)
        self.monkeypatch.delenv("SASE_BEAD_ID")
        artifacts = self.tmp_path / f"run-{name}"
        artifacts.mkdir(exist_ok=True)
        path = artifacts / "agent_meta.json"
        if not path.exists():
            launch = {"launch_bead_id": self.bead_id, "follows": [self.bead_id]}
            path.write_text(json.dumps({"name": name, **launch, **meta}), "utf-8")
        self.monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(artifacts))
        return artifacts

    def start_following(self, name: str = "helper") -> Path:
        """Do what the runner does before a follower's prompt."""
        artifacts = self.as_follower(name)
        start_change_session(artifacts_dir=artifacts, workspace_dir=self.agent_store)
        return artifacts

    def start_turn(self, name: str = AGENT) -> None:
        """Do what the runner does before a turn's prompt."""
        self.as_agent(name)
        start_change_session(artifacts_dir=None, workspace_dir=self.agent_store)

    def run(self, *argv: str) -> tuple[str, str]:
        """Run one ``sase bead`` command; return its stdout and stderr."""
        self.capsys.readouterr()
        self.dispatch(*argv)
        captured = self.capsys.readouterr()
        return captured.out, captured.err

    def dispatch(self, *argv: str) -> None:
        args = create_parser().parse_args(["bead", *argv])
        getattr(bead_cli, f"handle_bead_{argv[0].replace('-', '_')}")(args)

    def reminder(self) -> str:
        """Return what the agent's next ``sase`` command ends with."""
        self.as_agent()
        self.capsys.readouterr()
        with agent_turn_session_env():
            remind_of_bead_changes(0)
        captured = self.capsys.readouterr()
        assert captured.out == ""
        return captured.err

    def person_notes(self, text: str) -> None:
        self.as_person()
        self.run("note", self.bead_id, text)

    def read(self, *extra: str) -> tuple[str, str]:
        return self.run(
            "read", self.bead_id, "--no-links", "-p", "never", "-r", "Check", *extra
        )

    def read_json(self) -> tuple[dict[str, Any], str]:
        out, err = self.read("--format", "json")
        return json.loads(out), err

    def ledger_files(self) -> list[Path]:
        root = self.tmp_path / ".sase" / "bead_changes"
        return sorted(root.rglob("*.json"))

    def status(self) -> str:
        """Return the bead's status in the agent's clone."""
        with BeadProject(self.agent_store, beads_dirname=BEADS_DIRNAME_ROOT) as project:
            return project.show(self.bead_id).status.value

    def events(self, store: Path) -> list[dict[str, Any]]:
        """Return every stored event on the bead, oldest first."""
        found = []
        for path in sorted((store / "events" / "streams").glob("*.jsonl")):
            for line in path.read_text(encoding="utf-8").splitlines():
                record = json.loads(line)
                if record.get("issue_id") == self.bead_id:
                    found.append(record)
        return found

    def note_event(self, store: Path, text: str) -> dict[str, Any]:
        """Return the event that added the note *text*.

        Event times are whole seconds and ties sort by a random ID, so the last
        event is not always the newest.
        """
        [event] = [
            event
            for event in self.events(store)
            if event["operation"] == "note_appended"
            and event["payload"]["entry"] == text
        ]
        return event


def make_bead_changes_world(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> BeadChangesWorld:
    redirect_sase_home(monkeypatch, tmp_path / ".sase")
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    monkeypatch.delenv("SASE_PHASE_BEAD_ID", raising=False)
    owner = AgentOwnerIdentity("tester", "box")
    monkeypatch.setattr("sase.config.get_agent_owner_identity", lambda: owner)
    monkeypatch.setattr("sase.config.require_agent_owner_identity", lambda: owner)
    bare = tmp_path / "remote.git"
    _git(tmp_path, "init", "--bare", "-b", "main", str(bare))
    seed = tmp_path / "seed"
    seed.mkdir()
    init_git_repo(seed)
    _git(seed, "branch", "-M", "main")
    (seed / ".gitignore").write_text("beads.db*\nissues.jsonl\n", encoding="utf-8")
    with BeadProject.init(seed, beads_dirname=BEADS_DIRNAME_ROOT) as project:
        bead = project.create("Worked bead", IssueType.PLAN, tier=BeadTier.EPIC)
    _git(seed, "add", ".")
    _git(seed, "commit", "-m", "seed beads")
    _git(seed, "remote", "add", "origin", str(bare))
    _git(seed, "push", "-u", "origin", "main")
    stores = {}
    for name in ("person", "agent"):
        stores[name] = tmp_path / name
        _git(tmp_path, "clone", str(bare), str(stores[name]))
        configure_git_identity(stores[name])

    world = BeadChangesWorld(
        person_store=stores["person"],
        agent_store=stores["agent"],
        bead_id=bead.id,
        monkeypatch=monkeypatch,
        capsys=capsys,
        tmp_path=tmp_path,
        active_store=stores["person"],
    )

    def location(*_args: object, **_kwargs: object) -> BeadsLocation:
        root = world.active_store
        store = SddStore(
            storage="sidecar_repos",
            sdd_dir=root,
            repo_root=root,
            remote_url=str(bare),
            beads_dir=root,
            beads_remote_url=str(bare),
        )
        return BeadsLocation(
            root=root,
            beads_dirname=BEADS_DIRNAME_ROOT,
            storage=store.storage,
            store=store,
        )

    monkeypatch.setattr("sase.bead.cli_common.resolve_beads_location", location)
    # Each commit would start a detached push that races with a test's own pull.
    monkeypatch.setattr(
        "sase.bead.sync.push_bead_work_launch_async", lambda _beads_dir: None
    )
    return world
