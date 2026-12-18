from __future__ import annotations

import json
from pathlib import Path
import subprocess

import pytest

from sase._interruptions import PublicationDrainTimedOut
from sase.agents_sync import inventory, inventory_history, inventory_models
from sase.agents_sync.models import CommitRecord
from sase.agents_sync.publication import reconcile_agent_hoods
from sase.agents_sync.v2_io import read_hood_snapshot
from sase.core.agent_identity_facade import AgentIdentitySnapshot, AgentOwnerIdentity
from tests.agents_sync.inventory_fixtures import (
    git_log,
    make_inventory_run,
    make_record,
    make_target,
    write_artifact,
)


def test_inventory_discovers_real_legacy_names_and_reconciles_unrelated_hood(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("SASE_HOME", str(home))
    artifacts = home / "projects" / "proj" / "artifacts" / "ace-run"
    names = (
        "4x--epic.f-0",
        "fi--code.f0",
        "fi--code.f0--plan",
        "fi--code.f0--code",
        "work.committer",
    )
    artifact_dirs = tuple(
        write_artifact(artifacts, f"20260723120{index:02d}", name)
        for index, name in enumerate(names, start=1)
    )
    monkeypatch.setattr(
        inventory,
        "_indexed_records",
        lambda _target: (
            tuple(
                make_record(artifact, f"20260723120{index:02d}")
                for index, artifact in enumerate(artifact_dirs, start=1)
            ),
            [],
        ),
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
            return subprocess.CompletedProcess(args, 0, git_log(names), "")
        return subprocess.CompletedProcess(args, 1, "", "unused")

    owner = AgentOwnerIdentity("alice", "athena")
    identity = AgentIdentitySnapshot(owner)
    target = make_target(tmp_path)
    result = inventory.build_project_hood_inventory(
        target,
        identity,
        git_runner=runner,
    )

    assert {run.local_name for run in result.runs} == set(names)
    assert result.eligible_hoods() == ("4x", "fi", "work")
    assert result.diagnostics == ()

    repo = target.sidecar_path
    repo.mkdir()
    counts = reconcile_agent_hoods(target, repo, identity=identity, inventory=result)

    assert counts.hoods_published == 3
    assert counts.diagnostics == ()
    machine = repo / "users" / "alice" / "machines" / "athena"
    assert (machine / "hoods" / "4x" / "snapshot.json").is_file()
    assert (machine / "hoods" / "fi" / "snapshot.json").is_file()
    work = read_hood_snapshot(machine / "hoods" / "work" / "snapshot.json")
    assert {run.local_name for run in work.runs} == {"work.committer"}


def test_inventory_synthesizes_run_for_linked_commit_without_local_artifact(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(inventory, "_indexed_records", lambda _target: ((), []))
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
                git_log(("missing.agent", "missing.agent")),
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

    assert [run.local_name for run in result.runs] == ["missing.agent"]
    assert len(result.runs[0].commits) == 2
    assert result.runs[0].started_at == "1970-01-01T00:00:01+00:00"
    assert result.runs[0].finished_at == "1970-01-01T00:00:02+00:00"
    assert result.eligible_hoods() == ("missing",)
    assert result.diagnostics == (
        "primary commit history for alice.athena.missing.agent: synthesized "
        "publication record because no local artifact remains",
    )

    repo = target.sidecar_path
    repo.mkdir()
    counts = reconcile_agent_hoods(target, repo, identity=identity, inventory=result)

    assert counts.hoods_published == 1
    assert (repo / "agents" / "alice.athena.missing.agent" / "README.md").is_file()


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


def test_inventory_disambiguates_historical_runs_that_share_a_timestamp_id(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("SASE_HOME", str(home))
    artifacts = home / "projects" / "proj" / "artifacts" / "ace-run"
    timestamp = "20260723120000"
    artifact = write_artifact(artifacts, timestamp, "foo.live")
    monkeypatch.setattr(
        inventory,
        "_indexed_records",
        lambda _target: ((make_record(artifact, timestamp),), []),
    )
    monkeypatch.setattr(
        inventory,
        "_dismissed_records",
        lambda _target: (
            (
                {
                    "agent_name": "foo.dismissed",
                    "raw_suffix": timestamp,
                    "status": "DONE",
                },
                "dismissed.json",
            ),
        ),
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
            return subprocess.CompletedProcess(
                args,
                0,
                git_log(("foo.live",)),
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

    assert {run.local_name for run in result.runs} == {
        "foo.dismissed",
        "foo.live",
    }
    assert len({run.source_run_id for run in result.runs}) == 2
    assert any(
        "was shared by 2 records and was deterministically disambiguated" in diagnostic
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
        / "foo"
        / "snapshot.json"
    )
    assert len({run.source_run_id for run in snapshot.runs}) == 2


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


def test_inventory_selection_excludes_and_diagnoses_classifier_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = AgentOwnerIdentity("alice", "athena")
    good = make_inventory_run("good.agent", "1", source_label="/artifacts/good")
    bad = make_inventory_run("bad.agent", "2", source_label="/artifacts/bad")
    hoods = inventory_models.ProjectHoodInventory(owner, "proj", (good, bad))

    def local_hood(name: str, *_args: object) -> str:
        if name == "bad.agent":
            raise RuntimeError("bad local hood")
        return "good"

    monkeypatch.setattr(inventory_models, "publication_hood", local_hood)

    assert hoods.eligible_hoods() == ("good",)
    assert hoods.diagnostics == (
        "/artifacts/bad: excluded from agent hood inventory: bad local hood",
    )

    runs = inventory_models.ProjectHoodInventory(owner, "proj", (good, bad))

    def name_in_hood(name: str, *_args: object) -> str:
        if name == "bad.agent":
            raise RuntimeError("bad hood membership")
        return "good"

    monkeypatch.setattr(inventory_models, "publication_hood", name_in_hood)

    assert runs.hood_runs("good") == (good,)
    assert runs.diagnostics == (
        "/artifacts/bad: excluded from agent hood inventory: bad hood membership",
    )


def test_historical_associations_builds_reserved_set_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sase.agent.names as agent_names

    names = tuple(f"perf.agent{index}" for index in range(50)) + ("perf.session",)
    builds: list[set[str]] = []

    def counting() -> set[str]:
        builds.append({"perf.session"})
        return {"perf.session"}

    monkeypatch.setattr(
        agent_names, "get_reserved_agent_session_names_for_display", counting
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
            return subprocess.CompletedProcess(args, 0, git_log(names), "")
        return subprocess.CompletedProcess(args, 1, "", "unused")

    owner = AgentOwnerIdentity("alice", "athena")
    identity = AgentIdentitySnapshot(owner)
    target = make_target(tmp_path)
    result = inventory_history.historical_associations(target, identity, runner)

    # One registry snapshot per inventory build, not one per footer.
    assert len(builds) == 1
    sessions = {lane.local_name: lane.is_agent_session for lane in result.lane_commits}
    assert sessions["perf.session"] is True
    assert sessions["perf.agent0"] is False

    # A registry change is observed by the next build, never memoized.
    def counting_changed() -> set[str]:
        builds.append({"perf.session", "perf.other"})
        return {"perf.session", "perf.other"}

    monkeypatch.setattr(
        agent_names,
        "get_reserved_agent_session_names_for_display",
        counting_changed,
    )
    other_names = names + ("perf.other",)

    def other_runner(
        _cwd: Path,
        args: list[str],
        *,
        network: bool = False,
        op: str = "",
    ) -> subprocess.CompletedProcess[str]:
        del network, op
        if args[0] == "log":
            return subprocess.CompletedProcess(args, 0, git_log(other_names), "")
        return subprocess.CompletedProcess(args, 1, "", "unused")

    later = inventory_history.historical_associations(target, identity, other_runner)
    assert len(builds) == 2
    later_sessions = {
        lane.local_name: lane.is_agent_session for lane in later.lane_commits
    }
    assert later_sessions["perf.other"] is True


def test_history_cache_parses_only_commits_added_after_cached_head(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "home"))
    target = make_target(tmp_path)
    identity = AgentIdentitySnapshot(AgentOwnerIdentity("alice", "athena"))
    old_head = "a" * 40
    new_head = "b" * 40
    old_log = git_log(("foo.old",))
    new_log = (
        f"{'c' * 40}\x002\x00new subject\x00new subject\n\n"
        "SASE_AGENT=alice.athena.foo.new\x00"
    )
    log_calls: list[list[str]] = []
    heads = [old_head, new_head, new_head]
    parse_calls: list[str] = []
    parse = inventory_history.parse_trailing_commit_tag_values

    def parse_spy(message: str):
        parse_calls.append(message)
        return parse(message)

    monkeypatch.setattr(
        inventory_history, "parse_trailing_commit_tag_values", parse_spy
    )

    def runner(
        _cwd: Path,
        args: list[str],
        *,
        network: bool = False,
        op: str = "",
    ) -> subprocess.CompletedProcess[str]:
        del network, op
        if args == ["rev-parse", "HEAD"]:
            return subprocess.CompletedProcess(args, 0, f"{heads.pop(0)}\n", "")
        if args[:2] == ["merge-base", "--is-ancestor"]:
            return subprocess.CompletedProcess(args, 0, "", "")
        if args[0] == "log":
            log_calls.append(args)
            return subprocess.CompletedProcess(
                args,
                0,
                old_log if len(log_calls) == 1 else new_log,
                "",
            )
        return subprocess.CompletedProcess(args, 1, "", "unused")

    first = inventory_history.historical_associations(target, identity, runner)
    second = inventory_history.historical_associations(target, identity, runner)
    third = inventory_history.historical_associations(target, identity, runner)

    assert len(first.run_commits["foo.old"]) == 1
    assert set(second.run_commits) == {"foo.old", "foo.new"}
    assert second == third
    assert log_calls == [
        ["log", inventory_history._HISTORY_LOG_FORMAT],
        ["log", inventory_history._HISTORY_LOG_FORMAT, f"{old_head}..{new_head}"],
    ]
    assert len(parse_calls) == 2


def test_history_rewrite_falls_back_to_full_cache_rebuild(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "home"))
    target = make_target(tmp_path)
    identity = AgentIdentitySnapshot(AgentOwnerIdentity("alice", "athena"))
    heads = ["a" * 40, "b" * 40]
    log_calls: list[list[str]] = []

    def runner(
        _cwd: Path,
        args: list[str],
        *,
        network: bool = False,
        op: str = "",
    ) -> subprocess.CompletedProcess[str]:
        del network, op
        if args == ["rev-parse", "HEAD"]:
            return subprocess.CompletedProcess(args, 0, f"{heads.pop(0)}\n", "")
        if args[:2] == ["merge-base", "--is-ancestor"]:
            return subprocess.CompletedProcess(args, 1, "", "rewritten history")
        if args[0] == "log":
            log_calls.append(args)
            return subprocess.CompletedProcess(args, 0, git_log(("foo.current",)), "")
        return subprocess.CompletedProcess(args, 1, "", "unused")

    inventory_history.historical_associations(target, identity, runner)
    rebuilt = inventory_history.historical_associations(target, identity, runner)

    assert set(rebuilt.run_commits) == {"foo.current"}
    assert log_calls == [
        ["log", inventory_history._HISTORY_LOG_FORMAT],
        ["log", inventory_history._HISTORY_LOG_FORMAT],
    ]


def test_historical_associations_routes_research_swarms_fallbacks_and_foreign_owners(
    tmp_path: Path,
) -> None:
    owner = AgentOwnerIdentity("alice", "athena")
    identity = AgentIdentitySnapshot(owner)
    target = make_target(tmp_path)
    shas = {index: f"{index:040x}" for index in range(1, 9)}
    log = "".join(
        (
            f"{shas[1]}\x001\x00solo\x00solo\n\nSASE_AGENT=alice.athena.research.9o.final\x00",
            f"{shas[2]}\x002\x00machine\x00machine\n\nSASE_AGENT=athena.research.9o.worker\nSASE_MACHINE=athena\x00",
            f"{shas[3]}\x003\x00member\x00member\n\nSASE_AGENT=alice.athena.research.9o.sess--code\x00",
            (
                f"{shas[4]}\x004\x00lane\x00lane\n\n"
                "SASE_AGENT=[alice.athena.research.9o.sess][2]\n\n"
                "[2]: https://github.com/acme/project--agents/blob/main/"
                "sessions/alice.athena.research.9o.sess.md\x00"
            ),
            f"{shas[5]}\x005\x00fb-dot\x00fb-dot\n\nSASE_AGENT=alice.athena.research.9o--code.sub\x00",
            f"{shas[6]}\x006\x00fb-root\x00fb-root\n\nSASE_AGENT=alice.athena.research--plan.9o\x00",
            f"{shas[7]}\x007\x00foreign\x00foreign\n\nSASE_AGENT=bob.zeus.research.9o.foreign\nSASE_MACHINE=zeus\x00",
            f"{shas[8]}\x008\x00sim\x00sim\n\nSASE_AGENT=researcher.9o\x00",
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

    history = inventory_history.historical_associations(target, identity, runner)

    assert set(history.run_commits) == {
        "research.9o.final",
        "research.9o.worker",
        "research.9o.sess--code",
        "research.9o--code.sub",
        "research--plan.9o",
        "researcher.9o",
    }
    assert [
        lane.local_name for lane in history.lane_commits if lane.is_agent_session
    ] == ["research.9o.sess"]

    def _run(
        name: str,
        suffix: str,
        commits: tuple[CommitRecord, ...],
        *,
        agent_session_name: str | None = None,
    ) -> inventory_models.InventoryRun:
        return inventory_models.InventoryRun(
            f"run-{suffix}",
            name,
            f"alice.athena.{name}",
            "completed",
            "2026-07-23T12:00:00+00:00",
            "2026-07-23T12:01:00+00:00",
            None,
            (),
            commits,
            None,
            None,
            agent_session_name,
            None,
            (),
            f"2026072312000{suffix}",
        )

    runs = (
        _run(
            "research.9o.sess--code",
            "1",
            (CommitRecord(shas[3], "member", 3),),
            agent_session_name="research.9o.sess",
        ),
        _run("research.9o.final", "2", (CommitRecord(shas[1], "solo", 1),)),
        _run("research.9o--code.sub", "3", (CommitRecord(shas[5], "fb-dot", 5),)),
        _run("research--plan.9o", "4", (CommitRecord(shas[6], "fb-root", 6),)),
        _run("researcher.9o", "5", (CommitRecord(shas[8], "sim", 8),)),
    )
    model = inventory_models.ProjectHoodInventory(
        owner, "proj", runs, lane_commits=history.lane_commits
    )
    assert model.eligible_hoods() == ("research", "research.9o", "researcher")
    assert [
        lane.local_name for lane in model.agent_session_lane_commits("research.9o")
    ] == ["research.9o.sess"]
    assert model.agent_session_lane_commits("research") == ()
    assert [run.local_name for run in model.hood_runs("research")] == [
        "research.9o--code.sub",
        "research--plan.9o",
    ]


def test_inventory_history_propagates_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = make_target(tmp_path)
    identity = AgentIdentitySnapshot(AgentOwnerIdentity("alice", "athena"))

    def raise_timeout(*_args: object, **_kwargs: object) -> None:
        raise PublicationDrainTimedOut("history alarm")

    monkeypatch.setattr(
        inventory_history, "_reserved_agent_session_names_once", raise_timeout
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
            return subprocess.CompletedProcess(args, 0, git_log(("research.9o.a",)), "")
        return subprocess.CompletedProcess(args, 1, "", "unused")

    with pytest.raises(PublicationDrainTimedOut, match="history alarm"):
        inventory_history.historical_associations(target, identity, runner)
