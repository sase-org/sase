from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from sase.agent.bead_binding import (
    BeadBindingConflictError,
    BeadBindingError,
    bind_turn_bead,
)
from sase.axe.agent_meta import (
    live_plan_successor_meta,
    overlay_live_auto_keys,
    write_agent_meta_atomic,
)
from sase.bead.assigned_bead import resolve_assigned_bead_id
from sase.bead.work_types import (
    SASE_BEAD_ID_ENV,
    SASE_EPIC_BEAD_ID_ENV,
    SASE_PHASE_BEAD_ID_ENV,
)


def _write_meta(path: Path, meta: dict[str, object]) -> None:
    path.mkdir(parents=True, exist_ok=True)
    (path / "agent_meta.json").write_text(json.dumps(meta), encoding="utf-8")


def test_resolver_prefers_launch_env_then_live_metadata(tmp_path: Path) -> None:
    _write_meta(
        tmp_path,
        {"phase_bead_id": "meta-phase", "bead_id": "meta-bead"},
    )

    assert resolve_assigned_bead_id(env={}, artifacts_dir=tmp_path) == "meta-phase"
    assert (
        resolve_assigned_bead_id(
            env={SASE_BEAD_ID_ENV: " env-bead ", "SASE_ARTIFACTS_DIR": str(tmp_path)},
            artifacts_dir=tmp_path,
        )
        == "env-bead"
    )
    assert (
        resolve_assigned_bead_id(
            env={SASE_PHASE_BEAD_ID_ENV: "env-phase", SASE_BEAD_ID_ENV: "env-bead"},
            artifacts_dir=tmp_path,
        )
        == "env-phase"
    )


def test_bind_turn_bead_is_one_way_and_idempotent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_meta(tmp_path, {"name": "agent-a"})
    monkeypatch.delenv("SASE_NATIVE_HELPER", raising=False)
    monkeypatch.setattr(
        "sase.agent._staged_handoff_admission._native_helper_is_active",
        lambda: False,
    )
    monkeypatch.setattr(
        "sase.core.agent_artifact_index_lifecycle.update_agent_artifact_index_for_marker_mutation",
        lambda _path: None,
    )

    first = bind_turn_bead(tmp_path, "sase-20d.1", env={})
    replay = bind_turn_bead(tmp_path, "sase-20d.1", env={})
    meta = json.loads((tmp_path / "agent_meta.json").read_text(encoding="utf-8"))

    assert first.bead_id == "sase-20d.1"
    assert first.changed is True
    assert replay == type(first)(bead_id="sase-20d.1", changed=False)
    assert meta["bead_id"] == meta["launch_bead_id"] == "sase-20d.1"


@pytest.mark.parametrize(
    "bound",
    [
        # A swarm member that was launched for another bead takes this one on.
        {"launch_bead_id": "sase-9", "launch_bead_close_event": "event-1"},
        # The binding is older than launch beads.
        {"bead_id": "sase-20d.1"},
    ],
)
def test_binding_a_bead_makes_it_the_launch_bead(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bound: dict[str, object]
) -> None:
    _write_meta(tmp_path, bound)
    monkeypatch.delenv("SASE_NATIVE_HELPER", raising=False)
    monkeypatch.setattr(
        "sase.core.agent_artifact_index_lifecycle.update_agent_artifact_index_for_marker_mutation",
        lambda _path: None,
    )

    assert bind_turn_bead(tmp_path, "sase-20d.1", env={}).changed is True

    meta = json.loads((tmp_path / "agent_meta.json").read_text(encoding="utf-8"))
    assert meta["bead_id"] == meta["launch_bead_id"] == "sase-20d.1"
    assert "launch_bead_close_event" not in meta
    assert bind_turn_bead(tmp_path, "sase-20d.1", env={}).changed is False


def test_a_replay_keeps_the_cancel_a_person_launched_in_spite_of(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    meta: dict[str, object] = {
        "bead_id": "sase-20d.1",
        "launch_bead_id": "sase-20d.1",
        "launch_bead_close_event": "event-1",
    }
    _write_meta(tmp_path, meta)
    monkeypatch.delenv("SASE_NATIVE_HELPER", raising=False)

    assert bind_turn_bead(tmp_path, "sase-20d.1", env={}).changed is False
    assert json.loads((tmp_path / "agent_meta.json").read_text("utf-8")) == meta


@pytest.mark.parametrize(
    "env",
    [
        {SASE_BEAD_ID_ENV: "sase-existing"},
        {SASE_PHASE_BEAD_ID_ENV: "sase-existing"},
        {SASE_EPIC_BEAD_ID_ENV: "sase-existing"},
        {"SASE_NATIVE_HELPER": "yes"},
    ],
)
def test_bind_turn_bead_refuses_conflicting_environment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    env: dict[str, str],
) -> None:
    _write_meta(tmp_path, {})
    monkeypatch.delenv("SASE_NATIVE_HELPER", raising=False)
    monkeypatch.setattr(
        "sase.agent._staged_handoff_admission._native_helper_is_active",
        lambda: False,
    )

    with pytest.raises(BeadBindingConflictError):
        bind_turn_bead(tmp_path, "sase-20d.1", env=env)


@pytest.mark.parametrize(
    "meta",
    [
        {"phase_bead_id": "phase"},
        {"epic_bead_id": "epic"},
        {"bead_id": "another"},
    ],
)
def test_bind_turn_bead_refuses_conflicting_disk_associations(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    meta: dict[str, object],
) -> None:
    _write_meta(tmp_path, meta)
    monkeypatch.delenv("SASE_NATIVE_HELPER", raising=False)
    monkeypatch.setattr(
        "sase.agent._staged_handoff_admission._native_helper_is_active",
        lambda: False,
    )

    with pytest.raises(BeadBindingConflictError):
        bind_turn_bead(tmp_path, "sase-20d.1", env={})


def test_bind_turn_bead_requires_existing_meta_and_nonempty_id(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("SASE_NATIVE_HELPER", raising=False)
    monkeypatch.setattr(
        "sase.agent._staged_handoff_admission._native_helper_is_active",
        lambda: False,
    )
    with pytest.raises(BeadBindingError, match="non-empty"):
        bind_turn_bead(tmp_path, "  ", env={})
    with pytest.raises(BeadBindingError, match="does not exist"):
        bind_turn_bead(tmp_path, "sase-20d.1", env={})


def test_live_bead_binding_survives_runner_and_plan_successor_metadata(
    tmp_path: Path,
) -> None:
    live = {"bead_id": "sase-live.1", "launch_bead_id": "sase-live.1"}
    _write_meta(tmp_path, live)
    launched_for_another: dict[str, object] = {
        "name": "agent-a",
        "launch_bead_id": "sase-9",
        "launch_bead_close_event": "event-1",
    }
    for stale_runner_meta in ({"name": "agent-a"}, launched_for_another):
        overlay_live_auto_keys(tmp_path, stale_runner_meta)
        assert stale_runner_meta == {"name": "agent-a", **live}
    assert live_plan_successor_meta(tmp_path, {"name": "agent-a"}) == {
        "name": "agent-a",
        **live,
    }

    launch_bound_meta: dict[str, object] = {
        "bead_id": "sase-launch.1",
        "launch_bead_id": "sase-launch.1",
    }
    overlay_live_auto_keys(tmp_path, launch_bound_meta)
    assert set(launch_bound_meta.values()) == {"sase-launch.1"}


def test_binding_uses_atomic_agent_meta_writer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_meta(tmp_path, {})
    monkeypatch.delenv("SASE_NATIVE_HELPER", raising=False)
    monkeypatch.setattr(
        "sase.agent._staged_handoff_admission._native_helper_is_active",
        lambda: False,
    )
    monkeypatch.setattr(
        "sase.core.agent_artifact_index_lifecycle.update_agent_artifact_index_for_marker_mutation",
        lambda _path: None,
    )
    original = write_agent_meta_atomic
    calls: list[str] = []

    def record_write(directory: Path | str, meta: object, **kwargs: object) -> None:
        calls.append(str(directory))
        original(directory, meta, **kwargs)  # type: ignore[arg-type]

    with patch("sase.axe.agent_meta.write_agent_meta_atomic", side_effect=record_write):
        bind_turn_bead(tmp_path, "sase-20d.1", env={})

    assert calls == [str(tmp_path)]


def test_sibling_commit_instruction_and_tool_recording_resolve_mid_turn_bead(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.llm_provider.commit_finalizer_prompting import _sibling_commit_instruction
    from sase.tool.argv import ResolvedToolArgv
    from sase.tool.executor_recording import build_begin_request

    _write_meta(tmp_path, {"bead_id": "sase-bob.42"})
    monkeypatch.delenv("SASE_BEAD_ID", raising=False)
    monkeypatch.delenv("SASE_BEAD", raising=False)
    monkeypatch.delenv("SASE_PHASE_BEAD_ID", raising=False)
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(tmp_path))

    instruction = _sibling_commit_instruction()
    assert "sase-bob.42" in instruction

    resolved = ResolvedToolArgv(
        tool_name="check",
        argv=("echo", "ok"),
        extra_args=(),
        display_argv=("echo", "ok"),
        private_argv=None,
        definition={"name": "check", "command": ["echo", "ok"]},
        digest=None,
        cwd=str(tmp_path),
        adhoc=False,
        project_identity="sase",
    )
    begin_req = build_begin_request(
        "run-1",
        resolved=resolved,
        owner_kind=None,
        owner_id=None,
        parent_run_id=None,
        events_path=None,
        stdout_path=None,
        stderr_path=None,
    )
    assert begin_req["bead"] == "sase-bob.42"
