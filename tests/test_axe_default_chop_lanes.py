"""Living contract for the shipped lanes: chop membership, triggers, and timing."""

from __future__ import annotations

from sase.axe.config import load_axe_config
from sase.scripts._bead_cancel_checks_pass import WORK_SECONDS
from sase.scripts._bead_task_triage_admission import _ADMISSION_PASS_BUDGET_SECONDS
from sase.scripts.sase_chop_reboot_recovery import (
    WORK_SECONDS as RECOVERY_WORK_SECONDS,
)

from tests._axe_default_chop_triggers_helpers import PATCH_GLOB_CHOPS, default_chop


def test_stale_running_cleanup_has_an_unconditional_backstop() -> None:
    """The hooks lane waits for process exits; the checks lane trusts no trigger."""
    hooks_chop = default_chop("hooks", "stale_running_cleanup")
    checks_cfg = load_axe_config()
    checks_chop = next(
        chop
        for chop in checks_cfg.lumberjacks["checks"].chops
        if chop.name == "stale_running_cleanup"
    )
    assert hooks_chop.trigger == {"provider": "process_exit", "max_quiet": "60s"}
    assert checks_chop.trigger == {"provider": "always"}


def test_orphan_agent_scope_reap_keeps_the_always_trigger() -> None:
    """Process death leaves no fs event; the scope reaper stays unguarded."""
    chop = default_chop("checks", "orphan_agent_scope_reap")
    assert chop.script == "sase_job_orphan_agent_scope_reap"
    assert chop.trigger == {"provider": "always"}
    assert chop.timeout == 120


def test_waits_lane_holds_bead_checks_and_epic_recovery_jobs() -> None:
    """``wait_checks`` moved to ``agent_waits``; ``sidecar_auto_sync`` to ``sidecar_sync``."""
    cfg = load_axe_config()
    assert sorted(c.name for c in cfg.lumberjacks["waits"].chops) == [
        "agent_auto_restart",
        "bead_cancel_checks",
        "bead_claim_checks",
        "epic_launch_flush",
        "epic_liveness",
        "epic_rearm",
        "escalation_chop",
        "reboot_recovery",
    ]
    reboot_recovery = default_chop("waits", "reboot_recovery")
    assert reboot_recovery.script == "sase_job_reboot_recovery"
    # A pass can end with one more slow step.
    assert reboot_recovery.timeout > 2 * RECOVERY_WORK_SECONDS
    bead_cancel_checks = default_chop("waits", "bead_cancel_checks")
    assert bead_cancel_checks.script == "sase_job_bead_cancel_checks"
    # Longer than a pass stops agents for, plus the last look.
    assert bead_cancel_checks.timeout == 2 * WORK_SECONDS
    epic_launch_flush = default_chop("waits", "epic_launch_flush")
    assert epic_launch_flush.trigger == {"provider": "always"}
    assert epic_launch_flush.run_every == 30
    epic_liveness = default_chop("waits", "epic_liveness")
    assert epic_liveness.script == "sase_job_epic_liveness"
    assert epic_liveness.trigger == {"provider": "always"}
    assert epic_liveness.run_every == 60
    assert epic_liveness.timeout == 40
    epic_rearm = default_chop("waits", "epic_rearm")
    assert epic_rearm.script == "sase_job_epic_rearm"
    assert epic_rearm.trigger == {"provider": "always"}
    assert epic_rearm.run_every == 60
    assert epic_rearm.timeout == 40
    assert epic_rearm.enabled is not False


def test_agent_auto_restart_job_watches_doorbell_and_lock() -> None:
    """The auto-restart sweep fires on doorbells with a 60s quiet backstop."""
    chop = default_chop("waits", "agent_auto_restart")
    assert chop.script == "sase_job_agent_auto_restart"
    assert chop.trigger.get("provider") == "fs"
    assert chop.trigger.get("max_quiet") == "60s"


def test_shipped_launch_admission_lane() -> None:
    """The fast job has a lane of its own; TaskTriage keeps the slow backstop."""
    lanes = load_axe_config().lumberjacks
    assert lanes["launch_admission"].interval == 2
    (chop,) = lanes["launch_admission"].chops
    assert chop.script == "sase_job_approved_launch_admission"
    assert chop.timeout > _ADMISSION_PASS_BUDGET_SECONDS
    assert lanes["checks"].interval == 300
    assert "bead_task_triage" in [c.name for c in lanes["checks"].chops]


def test_shipped_lane_split_config() -> None:
    """Living contract: ``agent_waits`` = wait_checks @ 2s; ``sidecar_sync`` = sidecar @ 30s."""
    cfg = load_axe_config()
    agent_waits = cfg.lumberjacks["agent_waits"]
    assert agent_waits.interval == 2
    assert [c.name for c in agent_waits.chops] == ["wait_checks"]
    wait_checks = default_chop("agent_waits", "wait_checks")
    assert wait_checks.trigger.get("provider") == "fs"
    assert wait_checks.trigger.get("max_quiet") == "120s"

    sidecar_sync = cfg.lumberjacks["sidecar_sync"]
    assert sidecar_sync.interval == 30
    assert [c.name for c in sidecar_sync.chops] == ["sidecar_auto_sync"]
    sync_chop = default_chop("sidecar_sync", "sidecar_auto_sync")
    assert sync_chop.trigger == {"provider": "always"}
    assert sync_chop.run_every is None
    assert sync_chop.timeout == 120


def test_runner_ready_poll_interval_is_half_second() -> None:
    """The parked runner stats ``ready.json`` every 0.5 s; fallback cadence is unchanged."""
    from sase.axe import run_agent_wait  # noqa: PLC0415

    assert run_agent_wait._WAIT_READY_POLL_INTERVAL == 0.5
    assert run_agent_wait._WAIT_DEPENDENCY_FALLBACK_INTERVAL == 60.0


def test_shipped_hooks_lane_has_exactly_seven_fs_guarded_chops() -> None:
    """Living contract: all 8 hooks-lane chops are guarded, seven of them by ``fs``."""
    cfg = load_axe_config()
    hooks_lane = cfg.lumberjacks["hooks"]
    fs_guarded = [c.name for c in hooks_lane.chops if c.trigger.get("provider") == "fs"]
    others = {
        c.name: c.trigger.get("provider")
        for c in hooks_lane.chops
        if c.name not in fs_guarded
    }
    assert sorted(fs_guarded) == sorted(PATCH_GLOB_CHOPS + ("pending_checks_poll",))
    assert others == {"stale_running_cleanup": "process_exit"}
