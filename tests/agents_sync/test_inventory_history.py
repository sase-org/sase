from __future__ import annotations

from pathlib import Path
import subprocess

import pytest

from sase._interruptions import PublicationDrainTimedOut
from sase.agents_sync import inventory_history, inventory_models
from sase.agents_sync.models import CommitRecord
from sase.core.agent_identity_facade import AgentIdentitySnapshot, AgentOwnerIdentity
from tests.agents_sync.inventory_fixtures import (
    git_log,
    make_inventory_run,
    make_target,
)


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
