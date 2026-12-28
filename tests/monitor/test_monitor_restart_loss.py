"""A command that a restart cut off: how it settles, and how a person goes on.

The machines here have no service host, so nothing brings anybody back by itself.
``tests/test_reboot_commands.py`` covers the recovery that does.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from sase.agent._user_kill_intent import write_user_kill_intent
from sase.monitor import _settlement_followup as settlement
from sase.monitor.continuation_delivery import adopt_ordinary_continuation_delivery
from sase.monitor.resume import MonitorResumeError
from sase.workspace_provider.retention_record import WorkspaceRetentionRecord
from tests._reboot_command_helpers import (
    RESUME,
    SHOW,
    Commands,
    commands,  # noqa: F401 (registers the fixture)
    meta_of,
    notices,
    result_of,
)
from tests._reboot_replay_helpers import DEAD_PID

NONE = {"action": "none"}
VERIFY = {"profile": "verify", "prepared_completion_ref": "file:explicit:sealed"}


def _continue(next_action: str, **route: str) -> dict[str, str]:
    return {"action": "continue", "next_action": next_action, **route}


def test_a_lost_command_starts_nobody_and_says_how_to_go_on(
    commands: Commands,  # noqa: F811
) -> None:
    monitor = commands.watch()
    commands.machine.boot("b")

    record = commands.settle(monitor)

    assert (record.monitor_state, record.settled) == ("lost", True)
    assert record.followup_outcome == "not-launchable"
    assert RESUME in (record.followup_error or "")
    assert result_of(monitor)["monitor_termination_reason"] == "reboot"
    assert commands.launches() == []
    # Nobody promised to start the agent, so the clean workspace is free.
    assert commands.claim(monitor) is None
    (notice,) = notices("monitor")
    assert notice.notes[1:] == [
        "Command `just build` never reported an outcome",
        f"To start its follow-up agent: `{RESUME}`",
    ]

    commands.settle(monitor)
    assert len(notices("monitor")) == 1


def test_the_follow_up_agent_is_told_the_truth(commands: Commands) -> None:  # noqa: F811
    monitor = commands.watch(output="compiled 3 of 9\n")
    commands.machine.boot("b")

    resumed = commands.resume(monitor)

    assert (resumed.spawned, resumed.agent_name) == (True, "acme--1")
    prompt = commands.prompt()
    assert "# Monitored command was cut off by a restart" in prompt
    assert "The machine restarted while this command was running" in prompt
    assert "It may have run in part." in prompt
    assert "before you run it again" in prompt
    assert "| **Outcome** | UNKNOWN — the machine restarted |" in prompt
    assert "| **Finished** | unknown |" in prompt
    assert "compiled 3 of 9" in prompt
    assert (
        prompt.rstrip()
        .removesuffix("%macros_enabled:true")
        .rstrip()
        .endswith("Fix the build.")
    )
    for claim in ("finished\n", "FAILED", "COMPLETED", "nothing was committed"):
        assert claim not in prompt
    meta = meta_of(monitor)
    assert meta["monitor_followup_outcome"] == "launched"
    assert "monitor_followup_error" not in meta
    assert "monitor_after_restart" not in meta


def test_an_agent_that_took_over_is_not_started_again(
    commands: Commands,  # noqa: F811
) -> None:
    monitor = commands.watch()
    commands.machine.boot("b")
    commands.resume(monitor)
    (launch,) = commands.launches()
    adopt_ordinary_continuation_delivery(env=launch["env"], agent_name="acme--1")

    again = commands.resume(monitor)

    assert (again.spawned, again.agent_name) == (False, "acme--1")
    assert len(commands.launches()) == 1


def test_a_command_without_a_follow_up_is_only_reported(
    commands: Commands,  # noqa: F811
) -> None:
    monitor = commands.watch(next_action=None)
    commands.machine.boot("b")

    record = commands.settle(monitor)

    assert (record.followup_outcome, record.followup_error) == (None, None)
    assert commands.claim(monitor) is None
    (notice,) = notices("monitor")
    assert SHOW in notice.notes[2] and RESUME not in "".join(notice.notes)
    with pytest.raises(MonitorResumeError) as refused:
        commands.resume(monitor)
    assert refused.value.code == "fire_and_forget"
    assert commands.launches() == []


@pytest.mark.parametrize("accept", ["pass", "no_new_failures"])
def test_an_unknown_result_is_never_committed(
    commands: Commands,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    accept: str,
) -> None:
    def commit(*_args: object, **_kwargs: object) -> None:
        pytest.fail("the host completed work whose check has no result")

    monkeypatch.setattr(settlement, "settle_host_completion", commit)
    monitor = commands.watch(
        command="just check",
        next_action=None,
        freeze={**VERIFY, "prepared_completion_accept": accept},
        monitor_completion_ref=VERIFY["prepared_completion_ref"],
    )
    commands.machine.boot("b")

    record = commands.settle(monitor)

    assert record.host_completion_status is None
    assert "nothing was committed" in (record.followup_error or "")
    (notice,) = notices("monitor")
    assert notice.notes[2] == f"Nothing was committed. To continue: `{RESUME}`"

    # A person goes on with an agent, which has to check the work again.
    assert commands.resume(monitor).spawned
    prompt = commands.prompt()
    assert "so nothing was committed" in prompt
    assert "finish the original task" in prompt
    assert meta_of(monitor).get("monitor_host_completion_status") is None


@pytest.mark.parametrize("shared", [None, "Use the shared step."])
def test_a_policy_that_names_lost_keeps_its_own_action(
    commands: Commands,  # noqa: F811
    shared: str | None,
) -> None:
    policy = {
        "completed": NONE,
        "failed": _continue("Repair it."),
        "timeout": NONE,
        "lost": _continue("Look at the lock first.", model="opus@high"),
    }
    monitor = commands.watch(next_action=shared, freeze={"explicit_policy": policy})
    commands.machine.boot("b")

    assert commands.resume(monitor).spawned

    prompt = commands.prompt()
    assert "Look at the lock first." in prompt
    assert "Repair it." not in prompt and "Use the shared step." not in prompt
    assert "%model:opus@high" in prompt


def test_a_policy_can_want_nobody_after_a_restart(
    commands: Commands,  # noqa: F811
) -> None:
    policy = {"completed": NONE, "failed": NONE, "timeout": NONE, "lost": NONE}
    monitor = commands.watch(freeze={"explicit_policy": policy})
    commands.machine.boot("b")

    record = commands.settle(monitor)

    assert (record.followup_outcome, record.followup_error) == (None, None)
    with pytest.raises(MonitorResumeError) as refused:
        commands.resume(monitor)
    assert refused.value.code == "fire_and_forget"


def test_a_policy_without_lost_treats_it_like_a_failure(
    commands: Commands,  # noqa: F811
) -> None:
    policy = {"completed": NONE, "failed": _continue("Repair it."), "timeout": NONE}
    monitor = commands.watch(next_action=None, freeze={"explicit_policy": policy})
    commands.machine.boot("b")

    assert commands.resume(monitor).spawned
    assert "Repair it." in commands.prompt()


def test_a_monitor_from_before_restarts_had_a_branch_uses_its_next_step(
    commands: Commands,  # noqa: F811
) -> None:
    from sase.continuation_capture.policy import (
        load_frozen_outcome_policy,
        persist_frozen_outcome_policy,
    )

    monitor = commands.watch()
    frozen: dict[str, Any] = dict(load_frozen_outcome_policy(str(monitor)) or {})
    del frozen["branches"]["restarted"], frozen["fingerprint"]
    persist_frozen_outcome_policy(str(monitor), frozen)
    commands.machine.boot("b")

    assert commands.resume(monitor).spawned
    assert "Fix the build." in commands.prompt()


def test_a_command_that_someone_stopped_stays_stopped(
    commands: Commands,  # noqa: F811
) -> None:
    monitor = commands.watch()
    # The machine went down before the supervisor could write it down.
    write_user_kill_intent(monitor, pid=DEAD_PID, source="monitor_stop")
    commands.machine.boot("b")

    record = commands.settle(monitor)

    assert record.monitor_state == "stopped"
    assert record.followup_outcome == "suppressed"
    assert notices("monitor") == [] and commands.launches() == []
    with pytest.raises(MonitorResumeError) as refused:
        commands.resume(monitor)
    assert refused.value.code == "stopped"


def test_a_command_lost_while_the_machine_stayed_up_stays_lost(
    commands: Commands,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    booted_at = datetime(2025, 1, 1, tzinfo=UTC)
    monkeypatch.setattr(
        "sase.monitor.reconcile.current_boot_time_utc", lambda: booted_at
    )
    # Its supervisor never said who it was.
    monitor = commands.watch(
        pid=None,
        monitor_supervisor_identity=None,
        run_started_at="2025-01-02T12:00:00+00:00",
    )

    record = commands.settle(monitor)

    assert record.monitor_state == "lost"
    assert "monitor_termination_reason" not in result_of(monitor)
    with pytest.raises(MonitorResumeError) as refused:
        commands.resume(monitor)
    assert refused.value.code == "lost"
    assert commands.launches() == []


@pytest.mark.parametrize(("reason", "eligible"), [("reboot", True), (None, False)])
def test_a_held_workspace_names_the_command_that_works(
    reason: str | None, eligible: bool
) -> None:
    record = WorkspaceRetentionRecord(
        path="/unused",
        payload={
            "workflow": "ace-monitor",
            "turn_id": "abc123def456",
            "monitor_state": "lost",
            "monitor_termination_reason": reason,
        },
    )
    assert record.monitor_resume_eligible is eligible
