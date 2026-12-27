"""fs-trigger fire/skip coverage for the shipped chop defaults.

Verifies the pre-spawn guards wired into ``default_config.yml`` against each
chop's real input surface. This module holds the ``max_quiet`` sweep over every
guarded chop, the chops with a trigger of their own (``pending_checks_poll``
watches the sharded ``~/.sase/checks/`` output directory), and the zero-spawn
idle ticks. The groups that share one trigger, and the lane contract, live in:

* ``test_axe_default_chop_triggers_patch_glob.py``: Patch (ProjectSpec) files.
* ``test_axe_default_chop_triggers_pulse.py``: the project completion pulse.
* ``test_axe_default_chop_lanes.py``: shipped lane membership and timing.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from sase.axe.chop_policy import record_chop_checkpoint_event
from sase.axe.config import AxeConfig, LumberjackConfig, load_axe_config
from sase.axe.lumberjack import Lumberjack
from sase.bead import approved_launch
from sase.core.paths import sase_home
from sase.core.time import get_timezone

from tests._axe_default_chop_triggers_helpers import (
    default_chop,
    fire_and_record,
    tick,
)
from tests._axe_lumberjack_fixtures import streamed_ok

# Every shipped chop that got an fs trigger this phase, and the lane each
# lives in - used by the shared max_quiet sweep below.
_ALL_GUARDED_CHOPS = (
    ("hooks", "hook_checks"),
    ("hooks", "mentor_checks"),
    ("hooks", "workflow_checks"),
    ("hooks", "pending_checks_poll"),
    ("hooks", "comment_zombie_checks"),
    ("hooks", "suffix_transforms"),
    ("hooks", "orphan_cleanup"),
    ("waits", "bead_cancel_checks"),
    ("waits", "bead_claim_checks"),
    ("agent_waits", "wait_checks"),
    ("launch_admission", "approved_launch_admission"),
    ("waits", "reboot_recovery"),
)

# Chops that look again sooner than the usual two minutes.
_MINUTE_QUIET_CHOPS = (
    # A canceled bead's agents must not go on for two minutes.
    "bead_cancel_checks",
    # A grant is meant to be admitted within two minutes, even a missed one.
    "approved_launch_admission",
    # An agent that waits for the network must not wait much longer than that.
    "reboot_recovery",
)


def test_pending_checks_poll_skips_idle_and_fires_on_new_check_result() -> None:
    chop = default_chop("hooks", "pending_checks_poll")
    tz = get_timezone()
    t0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=tz)

    fire_and_record("hooks", chop, now=t0)

    idle = tick("hooks", chop, now=t0 + timedelta(seconds=5))
    assert idle.outcome == "skip", idle.reason

    shard = sase_home() / "checks" / "202601"
    shard.mkdir(parents=True)
    (shard / "demo_pr.txt").write_text("===CHECK_COMPLETE=== 0\n", encoding="utf-8")

    changed = tick("hooks", chop, now=t0 + timedelta(seconds=10))
    assert changed.outcome == "fire"
    assert "changed" in changed.reason


@pytest.mark.parametrize(("lane", "chop_name"), _ALL_GUARDED_CHOPS)
def test_max_quiet_fires_even_with_no_watched_change(lane: str, chop_name: str) -> None:
    """A missed/unobservable change only delays a fire by ``max_quiet``, never loses it."""
    chop = default_chop(lane, chop_name)
    expected = "60s" if chop_name in _MINUTE_QUIET_CHOPS else "120s"
    assert chop.trigger.get("max_quiet") == expected
    tz = get_timezone()
    t0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=tz)

    fire_and_record(lane, chop, now=t0)

    idle = tick(lane, chop, now=t0 + timedelta(seconds=30))
    assert idle.outcome == "skip", idle.reason

    quiet = tick(lane, chop, now=t0 + timedelta(seconds=130))
    assert quiet.outcome == "fire"
    assert "max_quiet" in quiet.reason


def test_reboot_recovery_goes_on_at_once_while_something_happens() -> None:
    """A pass that changed the restart state is followed by the next one."""
    chop = default_chop("waits", "reboot_recovery")
    t0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=get_timezone())
    fire_and_record("waits", chop, now=t0)

    state = sase_home() / "reboot" / "athena.json"
    (state.parent / "launches").mkdir(parents=True)
    state.write_text("{}", encoding="utf-8")
    changed = tick("waits", chop, now=t0 + timedelta(seconds=10))
    assert changed.outcome == "fire" and "changed" in changed.reason

    record_chop_checkpoint_event("waits", chop.name, changed, "observed", now=t0)
    (state.parent / "launches" / "one.json").write_text("{}", encoding="utf-8")
    idle = tick("waits", chop, now=t0 + timedelta(seconds=20))
    assert idle.outcome == "skip", idle.reason


def test_grant_wakes_the_admission_job_and_a_source_report_does_not() -> None:
    chop = default_chop("launch_admission", "approved_launch_admission")
    t0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=get_timezone())
    fire_and_record("launch_admission", chop, now=t0)

    approved_launch.report_source("bob-tag", intake="on", unreviewed=0)
    reported = tick("launch_admission", chop, now=t0 + timedelta(seconds=2))
    assert reported.outcome == "skip", reported.reason

    approved_launch.grant(
        "demo",
        "demo-1",
        request_id="req-1",
        generation=1,
        via="bob-tag",
        by="bridge:test",
    )
    granted = tick("launch_admission", chop, now=t0 + timedelta(seconds=4))
    assert granted.outcome == "fire"
    assert "changed" in granted.reason


@patch("sase.axe.chop_runner.stream_chop_script")
@patch("sase.axe.chop_runner.discover_chop_script")
@patch("sase.axe.check_cycles.find_all_patches", return_value=[])
def test_idle_tick_spawns_nothing_for_fs_guarded_hooks_lane_chops(
    mock_find: MagicMock,
    mock_discover: MagicMock,
    mock_run: MagicMock,
) -> None:
    """An idle lumberjack tick performs zero ``Popen`` calls once warmed up.

    Uses the real shipped hooks-lane chop configs (minus ``stale_running_cleanup``,
    which has no fs proxy and is exempt by design - see
    ``test_stale_running_cleanup_keeps_the_always_trigger_in_both_lanes`` in
    ``test_axe_default_chop_lanes.py``).
    """
    axe_cfg = load_axe_config()
    guarded_chops = [
        chop
        for chop in axe_cfg.lumberjacks["hooks"].chops
        if chop.trigger.get("provider") == "fs"
    ]
    assert len(guarded_chops) == 7

    config = LumberjackConfig(
        name="hooks",
        description="Fast lane fixture",
        interval=5,
        chops=guarded_chops,
    )
    axe_config = AxeConfig(
        max_hook_runners=3, max_agent_runners=3, zombie_timeout_seconds=3600, query=""
    )
    mock_discover.return_value = Path("/fake/script")
    mock_run.side_effect = streamed_ok()

    lumberjack = Lumberjack("hooks", config, axe_config)

    lumberjack._run_tick()
    assert mock_run.call_count == len(guarded_chops)

    mock_run.reset_mock()
    lumberjack._run_tick()
    assert mock_run.call_count == 0


@patch("sase.axe.chop_runner.stream_chop_script")
@patch("sase.axe.chop_runner.discover_chop_script")
@patch("sase.axe.check_cycles.find_all_patches", return_value=[])
def test_idle_agent_waits_tick_spawns_nothing_once_warmed(
    mock_find: MagicMock,
    mock_discover: MagicMock,
    mock_run: MagicMock,
) -> None:
    """An idle ``agent_waits`` tick spawns nothing once the pulse checkpoint warms up."""
    axe_cfg = load_axe_config()
    wait_chops = list(axe_cfg.lumberjacks["agent_waits"].chops)
    assert [c.name for c in wait_chops] == ["wait_checks"]

    config = LumberjackConfig(
        name="agent_waits",
        description="Wait lane fixture",
        interval=2,
        chops=wait_chops,
    )
    axe_config = AxeConfig(
        max_hook_runners=3, max_agent_runners=3, zombie_timeout_seconds=3600, query=""
    )
    mock_discover.return_value = Path("/fake/script")
    mock_run.side_effect = streamed_ok()

    lumberjack = Lumberjack("agent_waits", config, axe_config)

    lumberjack._run_tick()
    assert mock_run.call_count == len(wait_chops)

    mock_run.reset_mock()
    lumberjack._run_tick()
    assert mock_run.call_count == 0
