"""Real clones and records for the recovery-rekey tests.

Not a conftest so files opt in by importing the helpers directly. Names are
public so the ``test_*recovery*`` modules can share them without importing
``_``-prefixed names across files.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from sase.bead.recovery_rekey import (
    RecoveryRekeyPreview,
    _RecoveryRekeyPublication,
    _publish_recovery_rekey_in_store,
)
from sase.bead.sync import commit_recovery_records
from sase.core.recovery_facade import (
    RecoveryClaim,
    arm_recovery_activation,
    create_recovery_claim,
    inspect_recovery_store,
    recovery_claim_key,
)

OLD = "gh_o__old"
NEW = "gh_o__new"
CUTOFF = "2026-11-28T11:12:24+00:00"
OWNER = "athena"
BOOT = "boot-1"
CLOSED_EPIC, CLOSE_TOKEN = "demo-1", "demo-1.1:evt-1"
REARMED_EPIC, REARM_TOKEN = "demo-2", f"rearm:{BOOT}"


def git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    )
    return result.stdout.strip()


def clone(remote: Path, target: Path) -> Path:
    git(remote.parent, "clone", "-q", str(remote), str(target))
    git(target, "config", "user.email", "test@test.com")
    git(target, "config", "user.name", "Test")
    git(target, "config", "commit.gpgsign", "false")
    return target


@dataclass(frozen=True)
class RenamedStore:
    """A published beads repository whose records still name ``OLD``."""

    remote: Path
    primary: Path
    lease: Path

    @property
    def tip(self) -> str:
        return git(self.remote, "rev-parse", "main")

    def published_paths(self) -> list[str]:
        listing = git(self.remote, "ls-tree", "-r", "--name-only", "main", "recovery/")
        return listing.splitlines()


def add_claim(
    beads_dir: Path, project: str, epic_id: str, close_token: str, kind: str
) -> None:
    key = recovery_claim_key(project, epic_id, close_token)
    created = create_recovery_claim(
        str(beads_dir),
        {
            "project_id": project,
            "epic_id": epic_id,
            "close_token": close_token,
            "owner_machine": OWNER,
            "proc_id": f"{kind}-{key}",
            "request_fingerprint": f"{kind}:{key}",
            "created_at": "2026-12-02T05:32:46Z",
        },
    )
    assert created.state == "created", created.diagnostic


def renamed_store(tmp_path: Path) -> RenamedStore:
    remote = tmp_path / "remote.git"
    remote.mkdir()
    git(remote, "init", "-q", "--bare", "-b", "main")
    seed = clone(remote, tmp_path / "seed")
    git(seed, "checkout", "-q", "-B", "main")
    (seed / ".gitignore").write_text(
        "beads.db*\n.bead-mutation-lock.holder\nissues.jsonl\n", encoding="utf-8"
    )
    (seed / "config.json").write_text('{"issue_prefix": "demo"}\n', encoding="utf-8")
    armed = arm_recovery_activation(
        str(seed), {"project_id": OLD, "armed_at": CUTOFF, "generation": 3}
    )
    assert armed.created
    add_claim(seed, OLD, CLOSED_EPIC, CLOSE_TOKEN, "epic-recovery")
    add_claim(seed, OLD, REARMED_EPIC, REARM_TOKEN, "epic-rearm")
    commit_all(seed, "seed")
    git(seed, "push", "-q", "-u", "origin", "main")
    return RenamedStore(
        remote=remote,
        primary=clone(remote, tmp_path / "primary"),
        lease=clone(remote, tmp_path / "lease"),
    )


def commit_all(repo: Path, message: str) -> None:
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)


def commit_records(beads_dir: Path, message: str) -> bool:
    """The real commit helper, without a workspace lease to authorize."""
    return commit_recovery_records(
        beads_dir, message=message, already_locked=True, mutation_origin="user"
    )


def old_claims(beads_dir: Path) -> tuple[RecoveryClaim, ...]:
    inspected = inspect_recovery_store(str(beads_dir), OLD)
    claims = [item.claim for item in inspected.claims if item.claim is not None]
    return tuple(sorted(claims, key=lambda claim: claim.epic_id))


def preview_of(beads_dir: Path) -> RecoveryRekeyPreview:
    activation = inspect_recovery_store(str(beads_dir), OLD).activation.activation
    assert activation is not None
    return RecoveryRekeyPreview(OLD, NEW, activation, old_claims(beads_dir))


def publish(
    store: RenamedStore,
    beads_dir: Path,
    preview: RecoveryRekeyPreview,
    commit: Callable[[Path, str], bool] = commit_records,
) -> _RecoveryRekeyPublication:
    return _publish_recovery_rekey_in_store(
        beads_dir, preview, remote_url=str(store.remote), commit=commit
    )
