"""Swarms with real work, and bead stores in two clones, for the stop tests."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from sase.agent.bead_stop.saved_work import read_saved_work
from sase.agent.process_tree import process_is_running
from sase.bead.background_store import WritableBeadStore
from sase.bead.project import BEADS_DIRNAME_ROOT, BeadProject
from sase.running_field import WorkspaceClaim
from sase.workspace_provider.snapshot import restore_git_snapshot
from tests._bead_cancel_helpers import CancelWorld, cancel_store
from tests._bead_stop_helpers import RUNNING, LiveProcess, claim, write_marker
from tests._bead_stop_save_helpers import claims, git, make_repo, write_baseline
from tests.test_bead.claims_test_helpers import writable_store_for_beads
from tests.test_bead.sync_test_helpers import configure_git_identity


@dataclass
class Member:
    """One agent at work in a checkout of its own."""

    turn: str
    pid: int
    workspace: int
    checkout: Path

    @property
    def alive(self) -> bool:
        return process_is_running(self.pid)

    @property
    def claim(self) -> WorkspaceClaim | None:
        return next((c for c in claims() if c.workspace_num == self.workspace), None)

    def restored(self, into: Path) -> str:
        """Restore the saved checkout and return its changed file."""
        work = read_saved_work(self.turn)
        assert work is not None
        [saved] = work.repos
        restore_git_snapshot(saved.ref, into)
        return (into / "tracked.txt").read_text(encoding="utf-8")


MakeMember = Callable[..., Member]


@pytest.fixture(name="make_member")
def member_factory(
    world: CancelWorld, process: LiveProcess, tmp_path: Path
) -> MakeMember:
    """Return a factory for agents that have unfinished work."""
    made = 0

    def make(bead_id: str, **meta: Any) -> Member:
        nonlocal made
        made += 1
        number = 20 + made
        checkout = make_repo(tmp_path / "workspaces" / f"proj_{number}")
        running = process()
        turn = world.turn(
            bead_id,
            **running,
            **{**RUNNING, **meta},
            workspace_dir=f"{checkout}/",
            workspace_num=number,
        )
        write_baseline(turn, checkout)
        claim(turn, number, running["pid"])
        (checkout / "tracked.txt").write_text(f"work {number}\n", encoding="utf-8")
        return Member(turn, running["pid"], number, checkout)

    return make


def land_commit(turn: str, sha: str) -> None:
    """Record that the host committed the work of *turn*."""
    write_marker(
        turn, "commit_results.json", [{"method": "create_commit", "commit_sha": sha}]
    )


@dataclass
class SyncedStore:
    """The store that everybody reads, the leased one, and their remote."""

    readable: Path
    leased: Path
    remote: Path
    leases: list[str] = field(default_factory=list)

    def sync(self) -> None:
        """Bring the readable store up to date, as the sync job does."""
        git(self.readable, "pull", "-q", "--rebase")

    def publish(self) -> None:
        """Commit and push what a person changed in the readable store."""
        git(self.readable, "add", "-A")
        git(self.readable, "commit", "-q", "-m", "person")
        git(self.readable, "pull", "-q", "--rebase")
        git(self.readable, "push", "-q")

    def closes(self, bead_id: str) -> list[dict[str, Any]]:
        """Return every close event of *bead_id* that reached the remote."""
        paths = git(self.remote, "ls-tree", "-r", "--name-only", "main").splitlines()
        streams = [path for path in paths if path.endswith(".jsonl")]
        events = [
            json.loads(line)
            for path in streams
            if path.startswith("events/")
            for line in git(self.remote, "show", f"main:{path}").splitlines()
        ]
        return [
            event
            for event in events
            if event.get("issue_id") == bead_id
            and event.get("payload", {}).get("operation", event.get("operation"))
            in {"issue_closed", "closed"}
        ]


def clone_store(remote: Path, into: Path) -> Path:
    subprocess.run(
        ["git", "clone", "-q", str(remote), str(into)], check=True, capture_output=True
    )
    configure_git_identity(into)
    return into


@pytest.fixture(name="synced")
def synced_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SyncedStore:
    """Build a remote bead store with a readable and a leased clone."""
    remote = tmp_path / "beads.git"
    subprocess.run(
        ["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True
    )
    seed = clone_store(remote, tmp_path / "seed")
    (seed / ".gitignore").write_text("beads.db*\nissues.jsonl\n", encoding="utf-8")
    with BeadProject.init(seed, beads_dirname=BEADS_DIRNAME_ROOT):
        pass
    git(seed, "add", "-A")
    git(seed, "commit", "-q", "-m", "seed")
    git(seed, "push", "-q", "-u", "origin", "HEAD:main")
    store = SyncedStore(
        readable=clone_store(remote, tmp_path / "readable"),
        leased=clone_store(remote, tmp_path / "leased"),
        remote=remote,
    )
    lease_store(monkeypatch, store.leased, store.leases)
    return store


@pytest.fixture(name="synced_world")
def synced_cancel_world(
    synced: SyncedStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[CancelWorld]:
    """Return a world whose person works in the readable clone."""
    with BeadProject(synced.readable, beads_dirname=BEADS_DIRNAME_ROOT) as store:
        yield cancel_store(store, tmp_path, monkeypatch)


def lease_store(
    monkeypatch: pytest.MonkeyPatch, beads_dir: Path, leases: list[str] | None = None
) -> None:
    """Hand *beads_dir* to machine writers instead of a leased checkout."""

    @contextmanager
    def lease(project: str, **options: Any) -> Iterator[WritableBeadStore]:
        if leases is not None:
            leases.append(options["holder"])
        yield writable_store_for_beads(beads_dir, project=project)

    monkeypatch.setattr(
        "sase.bead.background_store.writable_bead_store_for_machine", lease
    )
