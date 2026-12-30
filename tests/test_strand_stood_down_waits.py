"""Waits and forks step over a strand recovery that ended without running."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sase.agent.names import resolve_wait_dependency
from sase.axe.run_agent_phases import resolve_wait_chat_paths
from sase.scripts.agent_chat_from_name import _resolve_agent_chat_sources
from tests._agent_chat_from_name_helpers import write_agent

SESSION = "dev-3w.1.2"
ROOT = "20261229131000"
STOOD_DOWN: dict[str, object] = {
    "outcome": "completed",
    "response_path": None,
    "strand_stood_down": True,
}


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.delenv("SASE_ARTIFACTS_DIR", raising=False)


def _chat(home: Path, name: str) -> str:
    return str(home / f"{name}.md")


def _session(home: Path, *, worker: dict[str, object] | None) -> Path:
    """The incident's session: a root, its worker, then the unneeded recovery."""
    meta: dict[str, object] = {"agent_session": SESSION, "workflow_name": SESSION}
    follow_up = {**meta, "parent_timestamp": ROOT}
    write_agent(
        home,
        ROOT,
        f"{SESSION}--plan",
        done={"outcome": "completed", "response_path": _chat(home, "plan")},
        meta={**meta, "role_suffix": "--plan"},
    )
    worker_dir = write_agent(
        home,
        "20261229133504",
        f"{SESSION}--1",
        done=worker,
        meta={**follow_up, "role_suffix": "--1"},
    )
    write_agent(
        home,
        "20261229133731",
        f"{SESSION}--esc_1",
        done=STOOD_DOWN,
        meta={**follow_up, "role_suffix": "--esc_1"},
    )
    return worker_dir


def test_the_session_resolves_and_keeps_the_real_chat(tmp_path: Path) -> None:
    chat = _chat(tmp_path, "worker")
    _session(tmp_path, worker={"outcome": "completed", "response_path": chat})

    assert resolve_wait_dependency(SESSION)
    assert resolve_wait_chat_paths([SESSION]) == [chat]
    [source] = _resolve_agent_chat_sources([SESSION])
    assert source.path == chat
    assert [member.path for member in source.members] == [
        _chat(tmp_path, "plan"),
        chat,
    ]


@pytest.mark.parametrize("worker", [None, {"outcome": "failed"}])
def test_a_live_or_failed_member_still_blocks(
    tmp_path: Path, worker: dict[str, object] | None
) -> None:
    worker_dir = _session(tmp_path, worker=worker)
    assert not resolve_wait_dependency(SESSION)

    chat = {"outcome": "completed", "response_path": _chat(tmp_path, "worker")}
    (worker_dir / "done.json").write_text(json.dumps(chat), encoding="utf-8")
    assert resolve_wait_dependency(SESSION)


def test_an_exact_reference_never_picks_another_turn(tmp_path: Path) -> None:
    chat = _chat(tmp_path, "worker")
    _session(tmp_path, worker={"outcome": "completed", "response_path": chat})

    name = f"{SESSION}--esc_1"
    assert resolve_wait_dependency(name)
    assert resolve_wait_chat_paths([name]) == []
    with pytest.raises(RuntimeError, match="No agent with chat history"):
        _resolve_agent_chat_sources([name])


@pytest.mark.parametrize("reference", ["review", "@epic"])
def test_a_clan_fork_leaves_the_recovery_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reference: str
) -> None:
    waiter = write_agent(tmp_path, "20261229130000", "waiter")
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(waiter))
    chat = _chat(tmp_path, "one")
    clan = {
        "agent_clan": "review",
        "agent_clan_generation": "20261229130500",
        "clan_tribe": "epic",
    }
    write_agent(
        tmp_path,
        "20261229131000",
        "review.one",
        done={"outcome": "completed", "response_path": chat},
        meta=clan,
    )
    write_agent(tmp_path, "20261229132000", "review.esc", done=STOOD_DOWN, meta=clan)

    [source] = _resolve_agent_chat_sources([reference])

    assert (source.kind, source.path) == ("clan", chat)
    assert [member.name for member in source.members] == ["review.one"]
    if not reference.startswith("@"):
        assert resolve_wait_chat_paths([reference]) == [chat]


def test_a_clan_of_only_recoveries_has_nothing_to_fork(tmp_path: Path) -> None:
    write_agent(
        tmp_path,
        "20261229132000",
        "review.esc",
        done=STOOD_DOWN,
        meta={"agent_clan": "review", "agent_clan_generation": "20261229130500"},
    )
    with pytest.raises(RuntimeError, match="No agent with chat history"):
        _resolve_agent_chat_sources(["review"])


def test_an_open_bead_still_blocks_a_wait_on_both(tmp_path: Path) -> None:
    from sase.core.wait_dependency_resolution import (
        WaitDependencyIndex,
        dependency_resolution_status,
        read_json_dict,
    )

    chat = _chat(tmp_path, "worker")
    _session(tmp_path, worker={"outcome": "completed", "response_path": chat})
    index = WaitDependencyIndex.empty()
    runs = tmp_path / ".sase/projects/proj/artifacts/ace-run"
    index.add_many(
        [
            (run, read_json_dict(run / "agent_meta.json") or {}, "proj")
            for run in sorted(runs.iterdir())
        ]
    )

    def resolved(closed: set[str]) -> bool:
        return dependency_resolution_status(
            index, [SESSION], wait_beads=[SESSION], closed_bead_ids=closed
        ).resolved

    assert not resolved(set())
    assert resolved({SESSION})
