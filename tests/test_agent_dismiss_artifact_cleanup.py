"""Tests for artifact cleanup performed while dismissing agents."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from tests._agent_dismiss_helpers import make_agent


def test_dismiss_side_effects_delete_artifact_index_row(tmp_path) -> None:  # type: ignore[no-untyped-def]
    """Marker deletion also removes the stale SQLite index row best-effort."""
    from sase.ace.tui.actions.agents._dismiss_persistence import (
        persist_dismiss_side_effects,
    )

    agent = make_agent(
        raw_suffix="20240101120000",
        artifacts_dir=str(tmp_path / "artifacts"),
    )

    with (
        patch("sase.ace.dismissed_agents.save_dismissed_bundle"),
        patch(
            "sase.ace.tui.actions.agents._dismiss_persistence."
            "delete_agent_artifact_index_artifacts"
        ) as mock_delete_index,
        patch(
            "sase.ace.tui.actions.agents._dismiss_persistence.delete_agent_artifacts"
        ) as mock_delete_artifacts,
    ):
        persist_dismiss_side_effects(agent, [agent])

    mock_delete_index.assert_called_once_with([str(tmp_path / "artifacts")])
    mock_delete_artifacts.assert_called_once_with(str(tmp_path / "artifacts"))


def test_dismiss_side_effects_register_expected_delete_before_artifact_cleanup(
    tmp_path,
) -> None:  # type: ignore[no-untyped-def]
    """Dismiss persistence can notify the watcher before deleting artifacts."""
    from sase.ace.tui.actions.agents._dismiss_persistence import (
        persist_dismiss_side_effects,
    )

    agent = make_agent(
        raw_suffix="20240101120000",
        artifacts_dir=str(tmp_path / "artifacts"),
    )
    registered: list[str | None] = []

    with (
        patch("sase.ace.dismissed_agents.save_dismissed_bundle"),
        patch(
            "sase.ace.tui.actions.agents._dismiss_persistence."
            "delete_agent_artifact_index_artifacts"
        ),
        patch(
            "sase.ace.tui.actions.agents._dismiss_persistence.delete_agent_artifacts"
        ) as mock_delete_artifacts,
    ):
        persist_dismiss_side_effects(
            agent,
            [agent],
            register_expected_deletion=registered.append,
        )

    mock_delete_artifacts.assert_called_once_with(
        str(tmp_path / "artifacts"),
        before_delete=registered.append,
    )


def test_delete_agent_artifacts_deletes_artifact_index_row(  # type: ignore[no-untyped-def]
    tmp_path,
) -> None:
    """Shared marker cleanup deletes the stale SQLite index row itself."""
    from sase.ace.tui.actions.agents._killing_utils import delete_agent_artifacts

    artifacts_dir = tmp_path / "artifacts"
    artifacts_dir.mkdir()
    done_marker = artifacts_dir / "done.json"
    done_marker.write_text("{}", encoding="utf-8")

    with (
        patch(
            "sase.ace.tui.actions.agents._killing_utils."
            "delete_agent_artifact_index_artifacts"
        ) as mock_delete_index,
        patch(
            "sase.ace.tui.actions.agents._killing_utils.try_delete_agent_artifacts",
            return_value=False,
        ),
    ):
        delete_agent_artifacts(str(artifacts_dir))

    mock_delete_index.assert_called_once_with([str(artifacts_dir)])
    assert not done_marker.exists()


def test_delete_agent_artifacts_resolves_waiters_before_deleting_done_marker(  # type: ignore[no-untyped-def]
    tmp_path,
    monkeypatch,
) -> None:
    """Dismissing a completed dependency should not strand active waiters."""
    from sase.ace.tui.actions.agents._killing_utils import delete_agent_artifacts

    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    parent_dir = tmp_path / ".sase/projects/proj/artifacts/ace-run/20260706130831"
    waiter_dir = tmp_path / ".sase/projects/proj/artifacts/ace-run/20260706131004"
    parent_dir.mkdir(parents=True)
    waiter_dir.mkdir(parents=True)
    (parent_dir / "agent_meta.json").write_text(
        json.dumps({"name": "b"}),
        encoding="utf-8",
    )
    (parent_dir / "done.json").write_text(
        json.dumps({"outcome": "completed"}),
        encoding="utf-8",
    )
    (waiter_dir / "agent_meta.json").write_text(
        json.dumps({"name": "b--launch"}),
        encoding="utf-8",
    )
    (waiter_dir / "waiting.json").write_text(
        json.dumps(
            {
                "waiting_for": ["b"],
                "wait_for_artifacts": [
                    {
                        "project_name": "proj",
                        "timestamp": parent_dir.name,
                        "artifact_dir": str(parent_dir),
                        "name": "b",
                    }
                ],
                "cl_name": "waiter-cl",
                "timestamp": waiter_dir.name,
            }
        ),
        encoding="utf-8",
    )

    with (
        patch(
            "sase.ace.tui.actions.agents._killing_utils."
            "delete_agent_artifact_index_artifacts"
        ) as mock_delete_index,
        patch(
            "sase.ace.tui.actions.agents._killing_utils.try_delete_agent_artifacts",
            return_value=False,
        ),
    ):
        delete_agent_artifacts(str(parent_dir))

    ready = json.loads((waiter_dir / "ready.json").read_text(encoding="utf-8"))
    assert ready == {"resolved_deps": ["b"]}
    mock_delete_index.assert_called_once_with([str(parent_dir)])
    assert not (parent_dir / "done.json").exists()


def _write_bead_gated_waiter_fixture(tmp_path) -> tuple:  # type: ignore[no-untyped-def]
    parent_dir = tmp_path / ".sase/projects/proj/artifacts/ace-run/20260706130831"
    waiter_dir = tmp_path / ".sase/projects/proj/artifacts/ace-run/20260706131004"
    parent_dir.mkdir(parents=True)
    waiter_dir.mkdir(parents=True)
    (parent_dir / "agent_meta.json").write_text(
        json.dumps({"name": "proj-1.1"}),
        encoding="utf-8",
    )
    (parent_dir / "done.json").write_text(
        json.dumps({"outcome": "completed"}),
        encoding="utf-8",
    )
    (waiter_dir / "agent_meta.json").write_text(
        json.dumps({"name": "proj-1.2"}),
        encoding="utf-8",
    )
    (waiter_dir / "waiting.json").write_text(
        json.dumps(
            {
                "waiting_for": ["proj-1.1"],
                "wait_for_artifacts": [
                    {
                        "project_name": "proj",
                        "timestamp": parent_dir.name,
                        "artifact_dir": str(parent_dir),
                        "name": "proj-1.1",
                    }
                ],
                "wait_for_beads": ["proj-1.1"],
                "cl_name": "waiter-cl",
                "timestamp": waiter_dir.name,
            }
        ),
        encoding="utf-8",
    )
    return parent_dir, waiter_dir


def test_delete_agent_artifacts_keeps_bead_gated_waiter_parked(  # type: ignore[no-untyped-def]
    tmp_path,
    monkeypatch,
) -> None:
    """Dismissing a delegated phase agent must not bypass its open bead wait."""
    from sase.ace.tui.actions.agents._killing_utils import delete_agent_artifacts

    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    parent_dir, waiter_dir = _write_bead_gated_waiter_fixture(tmp_path)

    with (
        patch(
            "sase.ace.tui.actions.agents._killing_utils."
            "delete_agent_artifact_index_artifacts"
        ),
        patch(
            "sase.ace.tui.actions.agents._killing_utils.try_delete_agent_artifacts",
            return_value=False,
        ),
        patch(
            "sase.ace.tui.actions.agents._killing_utils.closed_bead_ids_for_project",
            return_value=frozenset(),
        ) as mock_closed_ids,
    ):
        delete_agent_artifacts(str(parent_dir))

    assert not (waiter_dir / "ready.json").exists()
    waiting = json.loads((waiter_dir / "waiting.json").read_text(encoding="utf-8"))
    assert waiting["wait_for_beads"] == ["proj-1.1"]
    assert waiting["resolved_deps"]
    mock_closed_ids.assert_called_once_with("proj")


def test_delete_agent_artifacts_releases_bead_gated_waiter_when_bead_closed(  # type: ignore[no-untyped-def]
    tmp_path,
    monkeypatch,
) -> None:
    from sase.ace.tui.actions.agents._killing_utils import delete_agent_artifacts

    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    parent_dir, waiter_dir = _write_bead_gated_waiter_fixture(tmp_path)

    with (
        patch(
            "sase.ace.tui.actions.agents._killing_utils."
            "delete_agent_artifact_index_artifacts"
        ),
        patch(
            "sase.ace.tui.actions.agents._killing_utils.try_delete_agent_artifacts",
            return_value=False,
        ),
        patch(
            "sase.ace.tui.actions.agents._killing_utils.closed_bead_ids_for_project",
            return_value=frozenset({"proj-1.1"}),
        ),
    ):
        delete_agent_artifacts(str(parent_dir))

    ready = json.loads((waiter_dir / "ready.json").read_text(encoding="utf-8"))
    assert ready == {"resolved_deps": ["proj-1.1"]}


def test_delete_agent_artifacts_keeps_bead_gated_waiter_on_missing_store(  # type: ignore[no-untyped-def]
    tmp_path,
    monkeypatch,
) -> None:
    """An unavailable bead store fails closed and keeps the waiter parked."""
    from sase.ace.tui.actions.agents._killing_utils import delete_agent_artifacts

    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    parent_dir, waiter_dir = _write_bead_gated_waiter_fixture(tmp_path)

    with (
        patch(
            "sase.ace.tui.actions.agents._killing_utils."
            "delete_agent_artifact_index_artifacts"
        ),
        patch(
            "sase.ace.tui.actions.agents._killing_utils.try_delete_agent_artifacts",
            return_value=False,
        ),
        patch(
            "sase.ace.tui.actions.agents._killing_utils.closed_bead_ids_for_project",
            return_value=None,
        ),
    ):
        delete_agent_artifacts(str(parent_dir))

    assert not (waiter_dir / "ready.json").exists()


def test_delete_agent_artifacts_keeps_waiter_with_other_unresolved_dependency(  # type: ignore[no-untyped-def]
    tmp_path,
    monkeypatch,
) -> None:
    """Dismissing one completed dep must not unblock a multi-dep waiter early."""
    from sase.ace.tui.actions.agents._killing_utils import delete_agent_artifacts

    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    parent_dir = tmp_path / ".sase/projects/proj/artifacts/ace-run/20260706130831"
    waiter_dir = tmp_path / ".sase/projects/proj/artifacts/ace-run/20260706131004"
    parent_dir.mkdir(parents=True)
    waiter_dir.mkdir(parents=True)
    (parent_dir / "agent_meta.json").write_text(
        json.dumps({"name": "b"}),
        encoding="utf-8",
    )
    (parent_dir / "done.json").write_text(
        json.dumps({"outcome": "completed"}),
        encoding="utf-8",
    )
    (waiter_dir / "agent_meta.json").write_text(
        json.dumps({"name": "multi-waiter"}),
        encoding="utf-8",
    )
    (waiter_dir / "waiting.json").write_text(
        json.dumps(
            {
                "waiting_for": ["b", "c"],
                "wait_for_artifacts": [
                    {
                        "project_name": "proj",
                        "timestamp": parent_dir.name,
                        "artifact_dir": str(parent_dir),
                        "name": "b",
                    }
                ],
                "cl_name": "waiter-cl",
                "timestamp": waiter_dir.name,
            }
        ),
        encoding="utf-8",
    )

    with (
        patch(
            "sase.ace.tui.actions.agents._killing_utils."
            "delete_agent_artifact_index_artifacts"
        ),
        patch(
            "sase.ace.tui.actions.agents._killing_utils.try_delete_agent_artifacts",
            return_value=False,
        ),
    ):
        delete_agent_artifacts(str(parent_dir))

    assert not (waiter_dir / "ready.json").exists()
    waiting = json.loads((waiter_dir / "waiting.json").read_text(encoding="utf-8"))
    assert waiting["resolved_deps"] == [
        "b",
        {
            "name": "b",
            "project_name": "proj",
            "timestamp": parent_dir.name,
            "artifact_dir": str(parent_dir),
        },
    ]
    assert not (parent_dir / "done.json").exists()

    c_dir = tmp_path / ".sase/projects/proj/artifacts/ace-run/20260706131105"
    c_dir.mkdir()
    (c_dir / "agent_meta.json").write_text(json.dumps({"name": "c"}), encoding="utf-8")
    (c_dir / "done.json").write_text(
        json.dumps({"outcome": "completed"}), encoding="utf-8"
    )
    from sase.core.wait_dependency_resolution import (
        build_wait_dependency_index,
        dependency_resolution_status,
    )

    index = build_wait_dependency_index(
        "proj", projects_root=tmp_path / ".sase/projects"
    )
    assert dependency_resolution_status(
        index,
        waiting["waiting_for"],
        waiting["wait_for_artifacts"],
        waiting["resolved_deps"],
        self_artifact_dir=waiter_dir,
    ).resolved


def test_delete_failed_dependency_leaves_waiter_untouched(  # type: ignore[no-untyped-def]
    tmp_path,
    monkeypatch,
) -> None:
    from sase.ace.tui.actions.agents._killing_utils import delete_agent_artifacts

    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    parent_dir = tmp_path / ".sase/projects/proj/artifacts/ace-run/20260706130831"
    waiter_dir = tmp_path / ".sase/projects/proj/artifacts/ace-run/20260706131004"
    parent_dir.mkdir(parents=True)
    waiter_dir.mkdir(parents=True)
    (parent_dir / "agent_meta.json").write_text(
        json.dumps({"name": "b"}), encoding="utf-8"
    )
    (parent_dir / "done.json").write_text(
        json.dumps({"outcome": "killed"}), encoding="utf-8"
    )
    (waiter_dir / "agent_meta.json").write_text(
        json.dumps({"name": "b--launch"}), encoding="utf-8"
    )
    original_waiting = {
        "waiting_for": ["b"],
        "wait_for_artifacts": [
            {
                "project_name": "proj",
                "timestamp": parent_dir.name,
                "artifact_dir": str(parent_dir),
                "name": "b",
            }
        ],
        "cl_name": "waiter-cl",
        "timestamp": waiter_dir.name,
    }
    (waiter_dir / "waiting.json").write_text(
        json.dumps(original_waiting), encoding="utf-8"
    )

    with (
        patch(
            "sase.ace.tui.actions.agents._killing_utils."
            "delete_agent_artifact_index_artifacts"
        ),
        patch(
            "sase.ace.tui.actions.agents._killing_utils.try_delete_agent_artifacts",
            return_value=False,
        ),
    ):
        delete_agent_artifacts(str(parent_dir))

    assert not (waiter_dir / "ready.json").exists()
    assert json.loads((waiter_dir / "waiting.json").read_text()) == original_waiting


def _write_run(runs: Path, timestamp: str, name: str) -> Path:
    run = runs / timestamp
    run.mkdir(parents=True)
    (run / "agent_meta.json").write_text(json.dumps({"name": name}), encoding="utf-8")
    return run


def _write_completed_run(runs: Path, timestamp: str, name: str) -> Path:
    run = _write_run(runs, timestamp, name)
    (run / "done.json").write_text(
        json.dumps({"outcome": "completed"}), encoding="utf-8"
    )
    return run


def _write_waiter(runs: Path, timestamp: str, name: str, *, waits_for: str) -> Path:
    run = _write_run(runs, timestamp, name)
    (run / "waiting.json").write_text(
        json.dumps({"waiting_for": [waits_for], "timestamp": timestamp}),
        encoding="utf-8",
    )
    return run


def _delete_and_count_index_builds(artifacts_dir: Path) -> int:
    """Delete one agent's artifacts and count the project-wide index builds."""
    from sase.ace.tui.actions.agents._killing_utils import delete_agent_artifacts
    from sase.core import wait_dependency_resolution

    with (
        patch(
            "sase.ace.tui.actions.agents._killing_utils."
            "delete_agent_artifact_index_artifacts"
        ),
        patch.object(
            wait_dependency_resolution,
            "build_wait_dependency_index",
            wraps=wait_dependency_resolution.build_wait_dependency_index,
        ) as build,
    ):
        delete_agent_artifacts(str(artifacts_dir))
    assert not (artifacts_dir / "done.json").exists()
    return build.call_count


@pytest.fixture
def runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    return tmp_path / ".sase/projects/proj/artifacts/ace-run"


def test_delete_without_a_waiter_builds_no_dependency_index(runs: Path) -> None:
    finished = _write_completed_run(runs, "20260706130831", "b")
    _write_completed_run(runs, "20260706130900", "other")

    assert _delete_and_count_index_builds(finished) == 0


def test_delete_with_an_unrelated_waiter_builds_no_dependency_index(
    runs: Path,
) -> None:
    finished = _write_completed_run(runs, "20260706130831", "b")
    waiter = _write_waiter(runs, "20260706131004", "waiter", waits_for="other")
    before = (waiter / "waiting.json").read_text(encoding="utf-8")

    assert _delete_and_count_index_builds(finished) == 0

    assert not (waiter / "ready.json").exists()
    assert (waiter / "waiting.json").read_text(encoding="utf-8") == before


def test_two_waiters_of_one_deletion_share_one_dependency_index(runs: Path) -> None:
    finished = _write_completed_run(runs, "20260706130831", "b")
    waiters = [
        _write_waiter(runs, "20260706131004", "first", waits_for="b"),
        _write_waiter(runs, "20260706131005", "second", waits_for="b"),
    ]

    assert _delete_and_count_index_builds(finished) == 1

    for waiter in waiters:
        ready = json.loads((waiter / "ready.json").read_text(encoding="utf-8"))
        assert ready == {"resolved_deps": ["b"]}


def test_each_deletion_builds_its_own_dependency_index(runs: Path) -> None:
    """The second deletion must see that the first agent is gone."""
    first = _write_completed_run(runs, "20260706130831", "b")
    second = _write_completed_run(runs, "20260706130900", "c")
    _write_waiter(runs, "20260706131004", "waits-for-b", waits_for="b")
    _write_waiter(runs, "20260706131005", "waits-for-c", waits_for="c")

    assert _delete_and_count_index_builds(first) == 1
    assert _delete_and_count_index_builds(second) == 1


def test_bulk_dismiss_fallback_batches_artifact_index_deletes(tmp_path) -> None:  # type: ignore[no-untyped-def]
    """Per-agent fallback should issue a *single* artifact-index delete call."""
    from sase.ace.tui.actions.agents._dismiss_persistence import (
        persist_bulk_dismiss_side_effects,
    )

    a1 = make_agent(
        cl_name="a",
        raw_suffix="20240101120000",
        artifacts_dir=str(tmp_path / "a1"),
    )
    a2 = make_agent(
        cl_name="b",
        raw_suffix="20240101130000",
        artifacts_dir=str(tmp_path / "a2"),
    )
    a3 = make_agent(
        cl_name="c",
        raw_suffix="20240101140000",
        artifacts_dir=str(tmp_path / "a3"),
    )

    with (
        patch("sase.ace.dismissed_agents.save_dismissed_bundle"),
        patch(
            "sase.ace.tui.actions.agents._dismiss_persistence."
            "delete_agent_artifact_index_artifacts"
        ) as mock_delete_index,
        patch(
            "sase.ace.tui.actions.agents._dismiss_persistence.delete_agent_artifacts"
        ) as mock_delete_artifacts,
    ):
        persist_bulk_dismiss_side_effects([a1, a2, a3], [a1, a2, a3])

    mock_delete_index.assert_called_once()
    assert mock_delete_index.call_args[0][0] == [
        str(tmp_path / "a1"),
        str(tmp_path / "a2"),
        str(tmp_path / "a3"),
    ]
    assert mock_delete_artifacts.call_count == 3
