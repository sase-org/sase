"""Focused tests for the reusable agent-session-shell substrate."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from sase.gate_turn._settlement_support import done_marker
from sase.turns.followup import (
    FollowupLaunchResult,
    FollowupPersistence,
    fork_target_for_settled_starter,
    record_followup_launched,
    wait_for_followup_started,
)
from sase.turns.member import create_agent_session_turn_member
from sase.turns.naming import SequenceSuffixSpec, allocate_turn_suffix
from sase.turns.settlement import (
    TurnSettlementConfig,
    settle_turn_claim_and_followup,
    stamp_turn_finished_at,
)
from sase.turns.state import (
    TurnStateConfig,
    is_real_turn_member,
    is_turn_member_role,
    turn_state_bucket,
    turn_state_is_terminal,
)
from sase.turns.status import (
    TurnStatusPair,
    effective_turn_status,
    turn_status_pair,
    turn_status_style,
)


@pytest.fixture(autouse=True)
def _sandbox_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))


def test_create_agent_session_turn_member_layers_kind_role_and_metadata() -> None:
    artifacts_dir = create_agent_session_turn_member(
        "proj",
        {
            "name": "acme--0",
            "agent_session": "acme",
            "model": "claude-sonnet-5",
            "workspace_dir": "/work/acme",
            "agent_clan": "clan-a",
            "vcs_ref": ["git", "home"],
        },
        agent_session="acme",
        suffix="--gate",
        prev_artifacts_timestamp="20260812120000",
        workspace_num=3,
        shell_kind="proc",
        agent_session_role="gate",
        metadata={"gate_id": "g123", "pid": None},
        inherited_metadata_fields=("agent_clan",),
    )

    meta = json.loads((Path(artifacts_dir) / "agent_meta.json").read_text())
    assert meta["name"] == "acme--gate"
    assert meta["workflow_name"] == "acme"
    assert meta["agent_session"] == "acme"
    assert meta["agent_session_role"] == "gate"
    assert "agent_family" not in meta
    assert "agent_family_role" not in meta
    assert meta["role_suffix"] == "--gate"
    assert meta["parent_timestamp"] == "20260812120000"
    assert meta["workspace_num"] == 3
    assert meta["turn_kind"] == "monitor"
    assert meta["gate_id"] == "g123"
    assert meta["pid"] is None
    assert "process_identity" not in meta
    workflow_state = json.loads(
        (Path(artifacts_dir) / "workflow_state.json").read_text()
    )
    assert workflow_state["pid"] is None
    assert "process_identity" not in workflow_state
    assert meta["model"] == "claude-sonnet-5"
    assert meta["workspace_dir"] == "/work/acme"
    assert meta["agent_clan"] == "clan-a"
    assert meta["vcs_ref"] == ["git", "home"]


def test_allocate_turn_suffix_uses_first_suffix_then_template_allocator() -> None:
    spec = SequenceSuffixSpec(first_suffix="--gate", sequence_template="--gate-@")

    assert (
        allocate_turn_suffix(
            "acme",
            has_existing_shell=False,
            spec=spec,
        )
        == "--gate"
    )
    assert (
        allocate_turn_suffix(
            "acme",
            has_existing_shell=True,
            spec=spec,
            allocator=lambda lane, template: f"{template.removesuffix('@')}7",
        )
        == "--gate-7"
    )


def test_status_and_state_helpers_are_parameterized() -> None:
    state = TurnStateConfig(
        agent_session_role="gate",
        buckets={"running": "Running", "approved": "Done", "rejected": "Failed"},
    )
    pair = turn_status_pair(
        " OPEN ",
        "CLOSED",
        default_start="OPEN",
        default_stop="CLOSED",
        max_chars=20,
        ellipsis="...",
    )

    assert isinstance(pair, TurnStatusPair)
    assert pair.start == "OPEN"
    assert turn_state_bucket("approved", state) == "Done"
    assert turn_state_is_terminal("approved", state) is True
    assert turn_state_is_terminal("running", state) is False
    assert is_turn_member_role("gate", config=state) is True
    assert is_turn_member_role(None, "--mon", config=state) is False
    assert is_real_turn_member("gate", "g123", config=state) is True
    assert (
        turn_status_style(
            pair,
            shell_state="running",
            accents=("#00D7AF",),
            failure_states={"rejected"},
            settled_ok_states={"approved"},
            failure_style="bold red",
        )
        == "bold #00D7AF"
    )
    assert (
        effective_turn_status(
            pair,
            shell_state="approved",
            settled=False,
            terminal_states={"approved", "rejected"},
        )
        == "CLOSED"
    )


def test_nonterminal_states_stay_open_when_bucket_is_not_running() -> None:
    state = TurnStateConfig(
        agent_session_role="monitor",
        buckets={"staged": "Running", "held": "Failed", "failed": "Failed"},
        nonterminal_states=frozenset({"held"}),
    )

    assert turn_state_bucket("held", state) == "Failed"
    assert turn_state_is_terminal("held", state) is False
    assert turn_state_is_terminal("failed", state) is True
    assert turn_state_is_terminal("staged", state) is False


def test_fork_target_prefers_the_agent_session_transcript() -> None:
    assert (
        fork_target_for_settled_starter(
            starter_name="acme--code",
            agent_session_name="acme",
            settled=True,
        )
        == "acme"
    )
    assert (
        fork_target_for_settled_starter(
            starter_name="acme--code",
            agent_session_name=None,
            settled=True,
        )
        == "acme"
    )
    assert (
        fork_target_for_settled_starter(
            starter_name="acme--code",
            agent_session_name="acme",
            settled=True,
            prefer_exact_starter=True,
        )
        == "acme--code"
    )
    assert (
        fork_target_for_settled_starter(
            starter_name="acme--code",
            agent_session_name="acme",
            settled=False,
        )
        is None
    )


def test_settle_turn_claim_and_followup_uses_configured_fields() -> None:
    config = TurnSettlementConfig(
        next_action_field="gate_next_action",
        agent_field="gate_followup_agent",
        outcome_field="gate_followup_outcome",
        error_field="gate_followup_error",
        degraded_reason_field="gate_followup_degraded_reason",
        prompt_path_field="gate_followup_prompt_path",
        canceled_reason_field="gate_followup_canceled_reason",
        lost_state="lost",
        stopped_state="stopped",
        lost_followup_error="lost gate",
        degraded_outcome="launched-degraded",
        fallback_followup_error="follow-up failed",
        missing_project_error="missing project",
    )
    meta: dict[str, Any] = {"gate_next_action": "continue"}
    updated: dict[str, Any] = {}
    releases: list[tuple[dict[str, Any], str | None]] = []

    def update_meta_field(_artifacts_dir: str, key: str, value: Any) -> None:
        updated[key] = value

    def release_claim(
        release_meta: dict[str, Any],
        project_name: str | None,
    ) -> str | None:
        releases.append((release_meta, project_name))
        return None

    result = settle_turn_claim_and_followup(
        "/tmp/artifacts",
        meta,
        shell_state="completed",
        project_name="proj",
        config=config,
        release_claim=release_claim,
        launch_followup=lambda *_args, **_kwargs: FollowupLaunchResult(
            launched=True,
            degraded_reason="fresh claim",
            agent_name="acme--1",
        ),
        launch_kwargs={},
        update_meta_field=update_meta_field,
    )

    assert result is None
    assert releases == [(meta, "proj")]
    assert meta["gate_followup_outcome"] == "launched-degraded"
    assert meta["gate_followup_degraded_reason"] == "fresh claim"
    assert updated["gate_followup_outcome"] == "launched-degraded"
    assert updated["gate_followup_degraded_reason"] == "fresh claim"


def test_settle_turn_claim_and_followup_records_suppressed_without_launching() -> None:
    config = TurnSettlementConfig(
        next_action_field="monitor_next_action",
        agent_field="monitor_followup_agent",
        outcome_field="monitor_followup_outcome",
        error_field="monitor_followup_error",
        degraded_reason_field="monitor_followup_degraded_reason",
        prompt_path_field="monitor_followup_prompt_path",
        canceled_reason_field="monitor_followup_canceled_reason",
        lost_state="lost",
        stopped_state="stopped",
        lost_followup_error="lost monitor",
        degraded_outcome="launched-degraded",
        fallback_followup_error="follow-up failed",
        missing_project_error="missing project",
    )
    meta: dict[str, Any] = {"monitor_next_action": "Resume the land agent."}
    updated: dict[str, Any] = {}
    launches: list[object] = []

    def launch_followup(*_args: object, **_kwargs: object) -> FollowupLaunchResult:
        launches.append(True)
        return FollowupLaunchResult(launched=True, agent_name="acme--1")

    result = settle_turn_claim_and_followup(
        "/tmp/artifacts",
        meta,
        shell_state="stopped",
        project_name="proj",
        config=config,
        release_claim=lambda _meta, _project: None,
        launch_followup=launch_followup,
        launch_kwargs={},
        update_meta_field=lambda _path, key, value: updated.__setitem__(key, value),
    )

    assert result is None
    assert launches == []
    assert meta["monitor_followup_outcome"] == "suppressed"
    assert updated["monitor_followup_outcome"] == "suppressed"


def test_record_followup_launched_uses_configured_agent_field() -> None:
    meta: dict[str, object] = {}
    updated: dict[str, object] = {}

    result = record_followup_launched(
        "/tmp/artifacts",
        meta,
        agent_name="acme--1",
        degraded_reason=None,
        launched_artifacts_dir="/tmp/followup",
        pid=123,
        persistence=FollowupPersistence(
            agent_field="turn_followup_agent",
            error_field="shell_followup_error",
            prompt_path_field="shell_followup_prompt_path",
            degraded_reason_field="shell_followup_degraded_reason",
            prompt_filename="prompt.md",
            prompt_label="Prompt",
        ),
        update_meta_field=lambda _path, key, value: updated.__setitem__(key, value),
    )

    assert result.launched is True
    assert result.artifacts_dir == "/tmp/followup"
    assert result.pid == 123
    assert meta["turn_followup_agent"] == "acme--1"
    assert updated["turn_followup_agent"] == "acme--1"


def test_wait_for_followup_started_returns_true_when_run_started(
    tmp_path: Path,
) -> None:
    followup_dir = tmp_path / "followup"
    followup_dir.mkdir()
    (followup_dir / "agent_meta.json").write_text(
        json.dumps({"run_started_at": "2026-09-06T12:00:00+00:00"}),
        encoding="utf-8",
    )

    assert wait_for_followup_started(str(followup_dir), None, timeout_seconds=0.01)


def test_wait_for_followup_started_returns_false_on_done_marker(
    tmp_path: Path,
) -> None:
    followup_dir = tmp_path / "followup"
    followup_dir.mkdir()
    (followup_dir / "agent_meta.json").write_text("{}", encoding="utf-8")
    (followup_dir / "done.json").write_text("{}", encoding="utf-8")

    assert not wait_for_followup_started(str(followup_dir), None, timeout_seconds=5.0)


def test_wait_for_followup_started_rereads_meta_after_dead_pid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    followup_dir = tmp_path / "followup"
    followup_dir.mkdir()
    meta_path = followup_dir / "agent_meta.json"
    meta_path.write_text("{}", encoding="utf-8")

    def dead_after_start(_pid: int) -> bool:
        meta_path.write_text(
            json.dumps({"run_started_at": "2026-09-06T12:00:00+00:00"}),
            encoding="utf-8",
        )
        return False

    monkeypatch.setattr("sase.turns.followup_starter._pid_is_running", dead_after_start)

    assert wait_for_followup_started(str(followup_dir), 999, timeout_seconds=5.0)


def test_wait_for_followup_started_returns_false_on_dead_pid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    followup_dir = tmp_path / "followup"
    followup_dir.mkdir()
    (followup_dir / "agent_meta.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(
        "sase.turns.followup_starter._pid_is_running", lambda _pid: False
    )

    assert not wait_for_followup_started(str(followup_dir), 999, timeout_seconds=5.0)


def test_wait_for_followup_started_returns_false_on_timeout(
    tmp_path: Path,
) -> None:
    followup_dir = tmp_path / "followup"
    followup_dir.mkdir()
    (followup_dir / "agent_meta.json").write_text("{}", encoding="utf-8")

    assert not wait_for_followup_started(
        str(followup_dir),
        None,
        timeout_seconds=0.01,
        poll_seconds=0.01,
    )


_REPO_ROOT = Path(__file__).resolve().parents[2]
_KNOWN_SHELL_DONE_WRITERS = frozenset(
    {
        "src/sase/monitor/supervise_finish.py",
        "src/sase/monitor/_proc_adapter_followup.py",
        "src/sase/monitor/settlement_recovery.py",
        "src/sase/monitor/start_runtime.py",
        "src/sase/gate_turn/_settlement_publish.py",
        "src/sase/gate_turn/settlement.py",
    }
)


def test_stamp_turn_finished_at_records_a_numeric_instant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("sase.turns.settlement.time.time", lambda: 1_779_999_999.5)
    marker: dict[str, Any] = {"outcome": "monitored"}

    stamp_turn_finished_at(marker)

    assert marker["finished_at"] == 1_779_999_999.5


def test_gate_done_marker_stamps_finished_at_through_shared_helper(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("sase.turns.settlement.time.time", lambda: 1_779_999_999.5)

    marker = done_marker({"artifacts_dir": ""}, gate_state="answered", reason=None)

    assert marker["finished_at"] == 1_779_999_999.5
    assert marker["outcome"] == "gated"


def test_shell_done_marker_writers_stamp_finished_at_through_shared_helper() -> None:
    found: set[str] = set()
    missing: list[str] = []
    for root in (
        _REPO_ROOT / "src" / "sase" / "monitor",
        _REPO_ROOT / "src" / "sase" / "gate_turn",
    ):
        for path in sorted(root.rglob("*.py")):
            source = path.read_text(encoding="utf-8")
            if "write_done_marker_and_update_index(" not in source:
                continue
            relative = path.relative_to(_REPO_ROOT).as_posix()
            found.add(relative)
            if "stamp_turn_finished_at(" not in source and "done_marker(" not in source:
                missing.append(relative)

    assert _KNOWN_SHELL_DONE_WRITERS <= found, (
        "expected shell done-marker writers were missing: "
        f"{sorted(_KNOWN_SHELL_DONE_WRITERS - found)}"
    )
    assert missing == [], (
        "done-marker writers must stamp finished_at via "
        f"stamp_turn_finished_at: {missing}"
    )
