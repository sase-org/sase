"""``lookup_task_swarm``: the recorded owner and every member of a bead's swarm."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from sase.agent import _host_completion_history, host_completion
from sase.agent.host_completion import TaskSwarmStatus, lookup_task_swarm, observe
from tests._host_completion_fakes import patch_projects_root
from tests._host_completion_real import write_project, write_turn

BEAD = "dev-9"
SETTLED = {"finalizer_status": {"status": "success"}}


class _Swarm:
    """Real artifact records of one project, read through a fresh index each time."""

    def __init__(self, tmp_path: Path) -> None:
        self.projects = tmp_path / "projects"
        self.index = tmp_path / "agent_artifact_index.sqlite"
        self.minute = 0
        write_project(self.projects)

    def turn(
        self,
        name: str,
        *,
        owner: str | None = "land",
        bead: str | None = BEAD,
        clan: str | None = BEAD,
        outcome: str | None = None,
        **fields: Any,
    ) -> Path:
        self.minute += 1
        meta = {
            "agent_clan": clan,
            "launch_bead_id": bead,
            "swarm_owner": None if owner is None else f"{BEAD}.{owner}",
        }
        done = None if outcome is None else {"outcome": outcome, "model": "opus"}
        return write_turn(
            self.projects,
            timestamp=f"2026123110{self.minute:02d}00",
            name=name,
            extra_meta={key: value for key, value in meta.items() if value},
            done=done,
            **fields,
        )

    def look(self) -> TaskSwarmStatus | None:
        for suffix in ("", "-wal", "-shm"):
            self.index.with_name(self.index.name + suffix).unlink(missing_ok=True)
        return lookup_task_swarm(BEAD)


@pytest.fixture
def swarm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Swarm:
    made = _Swarm(tmp_path)
    patch_projects_root(monkeypatch, made.projects)
    monkeypatch.setattr(
        _host_completion_history,
        "default_agent_artifact_index_path",
        lambda *_a, **_k: made.index,
    )
    return made


def _verdicts(status: TaskSwarmStatus | None) -> dict[str, tuple[str, str]]:
    assert status is not None
    return {
        name: (member.agent_name, member.completion.verdict)
        for name, member in status.members.items()
    }


def test_the_recorded_owner_and_every_member(swarm: _Swarm) -> None:
    swarm.turn("dev-9.opus", outcome="failed")
    swarm.turn("dev-9.impl.sonnet", pending_question={"question": "Which?"})
    swarm.turn("dev-9.land", waiting={"waiting_for": ["dev-9.opus"]})
    status = swarm.look()
    assert _verdicts(status) == {
        "dev-9.impl.sonnet": ("dev-9.impl.sonnet", "needs_you"),
        "dev-9.land": ("dev-9.land", "unknown"),
        "dev-9.opus": ("dev-9.opus", "failed"),
    }
    assert status is not None and status.owner_name == "dev-9.land"
    assert status.owner is not None and status.owner.completion.waiting


def test_no_name_makes_an_owner(swarm: _Swarm) -> None:
    """A step may be called what another swarm calls its lead."""
    for name in ("final", "land", "s2"):
        swarm.turn(f"dev-9.{name}", owner="s2")
    status = swarm.look()
    assert status is not None and status.owner_name == "dev-9.s2"
    assert set(status.members) == {"dev-9.final", "dev-9.land", "dev-9.s2"}


def test_other_agents_named_under_the_bead_are_no_members(swarm: _Swarm) -> None:
    swarm.turn("dev-9.opus")
    # The epic that the owner's plan became, an older worker, and another bead's swarm.
    swarm.turn("dev-9.1.land", owner=None, bead="dev-9.1", clan="dev-9.1")
    swarm.turn("dev-9", owner=None)
    swarm.turn("dev-9.helper", owner=None)
    swarm.turn("other-dev-9.opus", bead="other-dev-9", clan="other-dev-9")
    assert set(_verdicts(swarm.look())) == {"dev-9.opus"}


def test_a_research_swarm_is_no_task_swarm(swarm: _Swarm) -> None:
    for name in ("cdx", "cld", "final"):
        swarm.turn(f"dev-9.{name}", owner=None)
    assert swarm.look() is None
    assert lookup_task_swarm("dev-8") is None
    assert lookup_task_swarm(" ") is None


def test_a_member_is_its_newest_retry(swarm: _Swarm) -> None:
    swarm.turn("dev-9.opus", outcome="failed")
    assert _verdicts(swarm.look()) == {"dev-9.opus": ("dev-9.opus", "failed")}
    swarm.turn("dev-9.opus.r1", outcome="failed")
    swarm.turn("dev-9.opus.r1.r1", waiting={"waiting_for": []})
    assert _verdicts(swarm.look()) == {"dev-9.opus": ("dev-9.opus.r1.r1", "unknown")}


def test_a_step_named_like_a_retry_stays_a_member(swarm: _Swarm) -> None:
    swarm.turn("dev-9.r1", owner="r2")
    swarm.turn("dev-9.r2", owner="r2")
    assert set(_verdicts(swarm.look())) == {"dev-9.r1", "dev-9.r2"}


def test_a_later_turn_without_the_fields_still_decides(swarm: _Swarm) -> None:
    """A monitor turn does not copy who owns the swarm."""
    swarm.turn("dev-9.opus", outcome="completed")
    swarm.turn(
        "dev-9.opus--1",
        owner=None,
        bead=None,
        agent_session="dev-9.opus",
        outcome="failed",
    )
    status = swarm.look()
    assert _verdicts(status) == {"dev-9.opus": ("dev-9.opus", "failed")}
    assert status is not None
    assert status.members["dev-9.opus"].completion.latest_turn == "dev-9.opus--1"


def test_unreadable_or_contradictory_records_name_no_owner(
    swarm: _Swarm, monkeypatch: pytest.MonkeyPatch
) -> None:
    swarm.turn("dev-9.opus", owner="land")
    swarm.turn("dev-9.sonnet", owner="s2")
    assert swarm.look() == TaskSwarmStatus(BEAD)

    def broken(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("index busy")

    monkeypatch.setattr(_host_completion_history, "query_agent_artifact_index", broken)
    assert swarm.look() == TaskSwarmStatus(BEAD)


def test_observe_gives_the_same_swarm_in_one_read(
    swarm: _Swarm, monkeypatch: pytest.MonkeyPatch
) -> None:
    swarm.turn("dev-9.opus", outcome="failed")
    swarm.turn("dev-9.land", waiting={"waiting_for": ["dev-9.opus"]})
    alone = swarm.look()
    reads: list[int] = []
    query = host_completion.query_history_records

    def counted(filters: Any) -> Any:
        reads.append(len(filters))
        return query(filters)

    monkeypatch.setattr(host_completion, "query_history_records", counted)
    seen = observe(clans=[BEAD], swarms=[BEAD, "dev-8", BEAD])
    assert seen.swarms == {BEAD: alone, "dev-8": None}
    assert seen.clans[BEAD] is not None
    assert reads == [3]
