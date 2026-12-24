from __future__ import annotations

import json
from pathlib import Path
import subprocess

import pytest

from sase.agents_sync import inventory, inventory_models
from sase.agents_sync.models import CommitRecord
from sase.agents_sync.publication import reconcile_agent_hoods
from sase.agents_sync.v2_io import read_hood_snapshot
from sase.core.agent_identity_facade import AgentIdentitySnapshot, AgentOwnerIdentity
from tests.agents_sync.inventory_fixtures import (
    git_log,
    make_record,
    make_target,
    write_artifact,
)


@pytest.mark.parametrize("page_dir", ("families", "sessions"))
def test_inventory_diagnoses_unrepresentable_session_history_without_phantom_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    page_dir: str,
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(inventory, "_indexed_records", lambda _target: ((), []))
    monkeypatch.setattr(inventory, "_dismissed_records", lambda _target: ())
    sha = "c" * 40
    log = (
        f"{sha}\x001\x00session lane\x00session lane\n\n"
        "SASE_AGENT=[alice.athena.crew][2]\n\n"
        "[2]: https://github.com/acme/project--agents/blob/main/"
        f"{page_dir}/alice.athena.crew.md\x00"
    )

    def runner(
        _cwd: Path,
        args: list[str],
        *,
        network: bool = False,
        op: str = "",
    ) -> subprocess.CompletedProcess[str]:
        del network, op
        if args[0] == "log":
            return subprocess.CompletedProcess(args, 0, log, "")
        return subprocess.CompletedProcess(args, 1, "", "unused")

    owner = AgentOwnerIdentity("alice", "athena")
    identity = AgentIdentitySnapshot(owner)
    target = make_target(tmp_path)
    result = inventory.build_project_hood_inventory(
        target,
        identity,
        git_runner=runner,
    )

    assert result.runs == ()
    assert result.eligible_hoods() == ()
    assert result.lane_commits == (
        inventory_models.InventoryLaneCommitHistory(
            "crew",
            True,
            (CommitRecord(sha, "session lane", 1),),
        ),
    )
    assert result.diagnostics == (
        "primary commit history for agent session lane alice.athena.crew: "
        "retained 1 commit(s), but no session member run remains and v2 session "
        "containers require at least one member",
    )


def test_inventory_preserves_legacy_member_attribution_beside_session_lane_history(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("SASE_HOME", str(home))
    artifacts = home / "projects" / "proj" / "artifacts" / "ace-run"
    artifact = write_artifact(artifacts, "20260723120000", "crew--code")
    monkeypatch.setattr(
        inventory,
        "_indexed_records",
        lambda _target: ((make_record(artifact, "20260723120000"),), []),
    )
    monkeypatch.setattr(inventory, "_dismissed_records", lambda _target: ())
    legacy_sha = "d" * 40
    lane_sha = "e" * 40
    log = "".join(
        (
            f"{legacy_sha}\x001\x00legacy member\x00legacy member\n\n"
            "SASE_AGENT=alice.athena.crew--code\x00",
            f"{lane_sha}\x002\x00session lane\x00session lane\n\n"
            "SASE_AGENT=[alice.athena.crew][2]\n\n"
            "[2]: https://github.com/acme/project--agents/blob/main/"
            "families/alice.athena.crew.md\x00",
        )
    )

    def runner(
        _cwd: Path,
        args: list[str],
        *,
        network: bool = False,
        op: str = "",
    ) -> subprocess.CompletedProcess[str]:
        del network, op
        if args[0] == "log":
            return subprocess.CompletedProcess(args, 0, log, "")
        return subprocess.CompletedProcess(args, 1, "", "unused")

    owner = AgentOwnerIdentity("alice", "athena")
    identity = AgentIdentitySnapshot(owner)
    target = make_target(tmp_path)
    result = inventory.build_project_hood_inventory(
        target,
        identity,
        git_runner=runner,
    )

    assert [run.local_name for run in result.runs] == ["crew--code"]
    assert result.runs[0].commits == (CommitRecord(legacy_sha, "legacy member", 1),)

    repo = target.sidecar_path
    repo.mkdir()
    reconcile_agent_hoods(target, repo, identity=identity, inventory=result)
    snapshot = read_hood_snapshot(
        repo
        / "users"
        / "alice"
        / "machines"
        / "athena"
        / "hoods"
        / "crew"
        / "snapshot.json"
    )

    assert snapshot.runs[0].commits == (CommitRecord(legacy_sha, "legacy member", 1),)
    assert snapshot.containers[0].commits == (
        CommitRecord(lane_sha, "session lane", 2),
    )
    assert {run.local_name for run in snapshot.runs} == {"crew--code"}


def test_inventory_diagnoses_and_drops_stale_solo_legacy_session_metadata(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("SASE_HOME", str(home))
    artifacts = home / "projects" / "proj" / "artifacts" / "ace-run"
    artifact = write_artifact(artifacts, "20260723120000", "research.g.image")
    (artifact / "agent_meta.json").write_text(
        json.dumps(
            {
                "name": "research.g.image",
                "artifact_agent_id": "20260723120000",
                "agent_family": "research.g.final",
                "model": "gpt",
            }
        )
    )
    monkeypatch.setattr(
        inventory,
        "_indexed_records",
        lambda _target: ((make_record(artifact, "20260723120000"),), []),
    )
    monkeypatch.setattr(inventory, "_dismissed_records", lambda _target: ())

    def runner(
        _cwd: Path,
        args: list[str],
        *,
        network: bool = False,
        op: str = "",
    ) -> subprocess.CompletedProcess[str]:
        del network, op
        if args[0] == "log":
            return subprocess.CompletedProcess(
                args,
                0,
                git_log(("research.g.image",)),
                "",
            )
        return subprocess.CompletedProcess(args, 1, "", "unused")

    owner = AgentOwnerIdentity("alice", "athena")
    identity = AgentIdentitySnapshot(owner)
    target = make_target(tmp_path)
    result = inventory.build_project_hood_inventory(
        target,
        identity,
        git_runner=runner,
    )

    run = result.runs[0]
    assert run.agent_session_name is None
    assert "agent_family" not in dict(run.metadata)
    assert any(
        "historical agent session 'research.g.final' disagrees with canonical name "
        "'research.g.image'" in diagnostic
        for diagnostic in result.diagnostics
    )

    repo = target.sidecar_path
    repo.mkdir()
    counts = reconcile_agent_hoods(target, repo, identity=identity, inventory=result)

    assert counts.hoods_published == 1
    snapshot = read_hood_snapshot(
        repo
        / "users"
        / "alice"
        / "machines"
        / "athena"
        / "hoods"
        / "research.g"
        / "snapshot.json"
    )
    assert snapshot.containers == ()
    assert not (
        repo
        / "users"
        / "alice"
        / "machines"
        / "athena"
        / "hoods"
        / "research"
        / "snapshot.json"
    ).exists()
