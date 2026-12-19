"""Fence-aware segment boundary tests for bead-work preview, cleanup, and launch."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sase.bead.cli_work_cleanup import (
    BeadWorkSlot,
    prepare_selected_bead_work_force_reuse,
    preview_bead_work_force_reuse,
    preview_bead_work_launch_selection,
)
from sase.bead.cli_work_launch import launch_bead_work_agents
from sase.bead.work import VCSLaunchContext

from .cli_work_helpers import write_bead_agent_meta


def _fenced_two_segment_query(*, force_reuse: bool) -> str:
    bang = "!" if force_reuse else ""
    return (
        f"+sase\n"
        f"%id({bang}lead, bead=dev-1)\n"
        "Review this literal example:\n"
        "````markdown\n"
        "```text\n"
        "---\n"
        "%id(!fake-nested, bead=dev-999)\n"
        "```\n"
        "---\n"
        "%id:!fake-colon\n"
        "%id(!fake-paren, clan=evil)\n"
        "````\n"
        "---\n"
        f"+sase\n"
        f"%id({bang}worker, clan=dev-1, bead=dev-2)\n"
        "~~~~text\n"
        "---\n"
        "%id(!fake-tilde, bead=dev-888)\n"
        "~~~~\n"
        "Run second segment."
    )


def _slots() -> tuple[BeadWorkSlot, ...]:
    return (
        BeadWorkSlot(
            slot_id="lead",
            owner_name="lead",
            expected_bead_id="dev-1",
            launch_name="lead",
        ),
        BeadWorkSlot(
            slot_id="dev-1.worker",
            owner_name="dev-1.worker",
            expected_bead_id="dev-2",
            launch_name="dev-1.worker",
        ),
    )


def test_preview_launch_selection_ignores_fenced_separators_and_fake_ids(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: fake_home)

    query = _fenced_two_segment_query(force_reuse=True)
    preview = preview_bead_work_launch_selection(
        query,
        slots=_slots(),
        directive_names={"lead", "dev-1.worker"},
        bead_assignees={"dev-1": "", "dev-2": ""},
    )

    assert preview.selection is not None
    assert preview.selection.launch_names == frozenset({"lead", "dev-1.worker"})
    assert preview.targets == ()


def test_preview_launch_selection_allows_empty_query(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: fake_home)

    preview = preview_bead_work_launch_selection(
        "",
        slots=(),
        directive_names=set(),
        bead_assignees={},
    )

    assert preview.selection is not None
    assert preview.selection.launch_names == frozenset()
    assert preview.targets == ()


def test_legacy_preview_ignores_fenced_separators_and_fake_ids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owners: dict[str, dict[str, Any]] = {
        "lead": {"state": "active", "artifacts_dir": "/agents/lead"},
        "dev-1.worker": {"state": "done", "artifacts_dir": "/agents/worker"},
        "fake-nested": {"state": "active", "artifacts_dir": "/agents/fake"},
        "fake-colon": {"state": "active", "artifacts_dir": "/agents/fake"},
        "fake-paren": {"state": "active", "artifacts_dir": "/agents/fake"},
        "fake-tilde": {"state": "active", "artifacts_dir": "/agents/fake"},
    }
    monkeypatch.setattr(
        "sase.agent.names.lookup_registered_name",
        lambda name: owners.get(name),
    )
    monkeypatch.setattr(
        "sase.agent.names.get_live_agent_name_subset",
        lambda names: {"lead": "/agents/lead"} if "lead" in names else {},
    )
    monkeypatch.setattr(
        "sase.agent.names.find_named_agent",
        lambda name: (
            SimpleNamespace(
                name=name,
                artifacts_dir="/agents/worker",
                is_done=True,
                outcome="completed",
            )
            if name == "dev-1.worker"
            else None
        ),
    )

    query = _fenced_two_segment_query(force_reuse=True)
    preview = preview_bead_work_force_reuse(
        query,
        expected_names={"lead", "dev-1.worker"},
    )

    assert [(t.name, t.action) for t in preview.targets] == [
        ("lead", "KILL"),
        ("dev-1.worker", "REMOVE"),
    ]


def test_cleanup_apply_and_launch_capture_preserve_fenced_literals(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_home = tmp_path / "home"
    write_bead_agent_meta(
        fake_home, "lead", bead_id="dev-1", done=True, outcome="failed"
    )
    write_bead_agent_meta(
        fake_home, "dev-1.worker", bead_id="dev-2", done=True, outcome="failed"
    )
    monkeypatch.setattr(Path, "home", lambda: fake_home)

    from sase.agent.names import rebuild_name_registry

    rebuild_name_registry()

    query = _fenced_two_segment_query(force_reuse=True)
    slots = _slots()
    bead_assignees = {"dev-1": "", "dev-2": ""}

    preview = preview_bead_work_launch_selection(
        query,
        slots=slots,
        directive_names={"lead", "dev-1.worker"},
        bead_assignees=bead_assignees,
    )
    assert preview.selection is not None
    selection = preview.selection
    assert selection.launch_names == frozenset({"lead", "dev-1.worker"})
    assert [(t.name, t.action) for t in selection.destructive_targets] == [
        ("lead", "REMOVE"),
        ("dev-1.worker", "REMOVE"),
    ]

    wiped: list[tuple[str, ...]] = []
    monkeypatch.setattr(
        "sase.bead.cli_work_cleanup_apply.wipe_force_reuse_owners",
        lambda names, **_kwargs: wiped.append(tuple(names)),
    )

    rewritten_query = prepare_selected_bead_work_force_reuse(
        query,
        selection=selection,
        bead_assignees=bead_assignees,
    )

    assert wiped == [("lead", "dev-1.worker")]
    assert "%id(lead, bead=dev-1)" in rewritten_query
    assert "%id(worker, clan=dev-1, bead=dev-2)" in rewritten_query
    assert "%id(!lead, bead=dev-1)" not in rewritten_query
    assert "%id(!worker, clan=dev-1, bead=dev-2)" not in rewritten_query
    # Literal fake %id lines and separators inside long fences stay untouched.
    assert "%id(!fake-nested, bead=dev-999)" in rewritten_query
    assert "%id:!fake-colon" in rewritten_query
    assert "%id(!fake-paren, clan=evil)" in rewritten_query
    assert "%id(!fake-tilde, bead=dev-888)" in rewritten_query

    captured: dict[str, Any] = {}
    monkeypatch.setattr(
        "sase.agent.launcher.launch_planned_bead_work_agents",
        lambda **kwargs: captured.update(kwargs) or ["launched-1", "launched-2"],
    )

    envs = (
        {"SASE_BEAD_ID": "dev-1"},
        {"SASE_BEAD_ID": "dev-2"},
    )
    results = launch_bead_work_agents(
        rewritten_query,
        segment_extra_env=envs,
        expected_names=set(selection.launch_names),
        launch_context=VCSLaunchContext(vcs_workflow="git", project_name="sase"),
    )

    assert results == ["launched-1", "launched-2"]
    assert len(captured["segments"]) == len(envs) == 2
    assert captured["expected_names"] == {"lead", "dev-1.worker"}
    assert captured["segment_extra_env"] == envs
    assert captured["project_name"] == "sase"
    assert "%id(lead, bead=dev-1)" in captured["segments"][0]
    assert "%id(!fake-nested, bead=dev-999)" in captured["segments"][0]
    assert "%id:!fake-colon" in captured["segments"][0]
    assert "%id(!fake-paren, clan=evil)" in captured["segments"][0]
    assert "%id(worker, clan=dev-1, bead=dev-2)" in captured["segments"][1]
    assert "%id(!fake-tilde, bead=dev-888)" in captured["segments"][1]


def test_launch_bead_work_agents_handles_empty_query(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}
    monkeypatch.setattr(
        "sase.agent.launcher.launch_planned_bead_work_agents",
        lambda **kwargs: captured.update(kwargs) or [],
    )

    results = launch_bead_work_agents(
        "",
        segment_extra_env=(),
        expected_names=set(),
        launch_context=VCSLaunchContext(vcs_workflow="git", project_name="sase"),
    )

    assert results == []
    assert captured["segments"] == []
    assert captured["segment_extra_env"] == ()
    assert captured["expected_names"] == set()
