"""sase's TUI PNG visual snapshots for the updates badge states."""

from __future__ import annotations

import pytest

from sase.ace._update_attempts_model import UpdateFailure
from sase.ace.tui.update_stopwatch import RunningUpdate
from sase.ace.testing import AcePage
from sase.ace.tui.update_gear import PendingUpdateRestart
from sase.ace.tui.widgets import UpdatesAvailableIndicator
from tests.ace.tui.visual._ace_png_snapshot_helpers import (
    patches,
    patch_startup_loaders,
    wait_for_startup,
    wait_for_state,
    wait_for_svg_contains,
    wait_for_visual_idle,
)
from tests.ace.tui.visual.png_diff import AcePngSnapshotFixture

pytestmark = pytest.mark.visual


def _stopwatch_run(
    label: str = "comprehensive update",
    started_at: float = 1000.0,
) -> RunningUpdate:
    return RunningUpdate(
        identity="visual-" + label,
        label=label,
        profile="comprehensive-update|" + label,
        stage="apply",
        started_at=started_at,
    )


async def test_updates_indicator_routine_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Routine updates use the deep moss chip with lime ink."""
    patch_startup_loaders(monkeypatch)

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        await page.expect_state("tab", "patches")
        await wait_for_svg_contains(page, "visual_auth")
        indicator = page.app.query_one(
            "#updates-indicator",
            UpdatesAvailableIndicator,
        )
        indicator.set_available(3)
        await wait_for_state(
            page,
            lambda: indicator.render().plain == "updates:  ⬆ 3 ",
            description="routine updates indicator",
        )
        page.app.refresh(layout=True)
        await page.app.wait_for_refresh()
        await wait_for_visual_idle(page)

        ace_png_visual.assert_page_png(
            page,
            "updates_indicator_routine_120x40",
            title="ACE routine updates indicator",
        )


async def test_updates_indicator_core_rebuild_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A pending core update adds the lime core tag on the same chip."""
    patch_startup_loaders(monkeypatch)

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        await page.expect_state("tab", "patches")
        await wait_for_svg_contains(page, "visual_auth")
        indicator = page.app.query_one(
            "#updates-indicator",
            UpdatesAvailableIndicator,
        )
        indicator.set_available(3, core=True)
        await wait_for_state(
            page,
            lambda: indicator.render().plain == "updates:  ⬆ 3  core ",
            description="core-rebuild updates indicator",
        )
        page.app.refresh(layout=True)
        await page.app.wait_for_refresh()
        await wait_for_visual_idle(page)

        ace_png_visual.assert_page_png(
            page,
            "updates_indicator_core_rebuild_120x40",
            title="ACE core rebuild updates indicator",
        )


async def test_updates_indicator_agent_cli_only_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Agent-CLI-only updates use the sage segment on moss."""
    patch_startup_loaders(monkeypatch)

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        await page.expect_state("tab", "patches")
        await wait_for_svg_contains(page, "visual_auth")
        indicator = page.app.query_one(
            "#updates-indicator",
            UpdatesAvailableIndicator,
        )
        indicator.set_available(0, agent_cli_count=2)
        await wait_for_state(
            page,
            lambda: indicator.render().plain == "updates:  CLI ⬆ 2 ",
            description="agent-CLI-only updates indicator",
        )
        page.app.refresh(layout=True)
        await page.app.wait_for_refresh()
        await wait_for_visual_idle(page)

        ace_png_visual.assert_page_png(
            page,
            "updates_indicator_agent_cli_only_120x40",
            title="ACE agent-CLI-only updates indicator",
        )


async def test_updates_indicator_mixed_routine_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Mixed routine updates join lime and sage segments on one chip."""
    patch_startup_loaders(monkeypatch)

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        await page.expect_state("tab", "patches")
        await wait_for_svg_contains(page, "visual_auth")
        indicator = page.app.query_one(
            "#updates-indicator",
            UpdatesAvailableIndicator,
        )
        indicator.set_available(3, agent_cli_count=2)
        await wait_for_state(
            page,
            lambda: indicator.render().plain == "updates:  ⬆ 3  CLI ⬆ 2 ",
            description="mixed routine updates indicator",
        )
        page.app.refresh(layout=True)
        await page.app.wait_for_refresh()
        await wait_for_visual_idle(page)

        ace_png_visual.assert_page_png(
            page,
            "updates_indicator_mixed_routine_120x40",
            title="ACE mixed routine updates indicator",
        )


async def test_updates_indicator_mixed_core_rebuild_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Mixed core updates keep the core tag plus the sage CLI segment."""
    patch_startup_loaders(monkeypatch)

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        await page.expect_state("tab", "patches")
        await wait_for_svg_contains(page, "visual_auth")
        indicator = page.app.query_one(
            "#updates-indicator",
            UpdatesAvailableIndicator,
        )
        indicator.set_available(3, core=True, agent_cli_count=2)
        await wait_for_state(
            page,
            lambda: indicator.render().plain == "updates:  ⬆ 3  core  CLI ⬆ 2 ",
            description="mixed core-rebuild updates indicator",
        )
        page.app.refresh(layout=True)
        await page.app.wait_for_refresh()
        await wait_for_visual_idle(page)

        ace_png_visual.assert_page_png(
            page,
            "updates_indicator_mixed_core_rebuild_120x40",
            title="ACE mixed core-rebuild updates indicator",
        )


async def test_updates_indicator_updating_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A running update leads the badge with the green gear inset."""
    patch_startup_loaders(monkeypatch)

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        await page.expect_state("tab", "patches")
        await wait_for_svg_contains(page, "visual_auth")
        indicator = page.app.query_one(
            "#updates-indicator",
            UpdatesAvailableIndicator,
        )
        indicator.set_available(3)
        indicator._clock = lambda: 1007.0
        indicator.set_running((_stopwatch_run(started_at=1000.0),))
        await wait_for_state(
            page,
            lambda: indicator.render().plain == "updates:  ⚙  0:07  ⬆ 3 ",
            description="updating updates indicator",
        )
        page.app.refresh(layout=True)
        await page.app.wait_for_refresh()
        await wait_for_visual_idle(page)

        ace_png_visual.assert_page_png(
            page,
            "updates_indicator_updating_120x40",
            title="ACE updating updates indicator",
        )


async def test_updates_indicator_updating_no_counts_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A running update keeps the badge visible with only the gear."""
    patch_startup_loaders(monkeypatch)

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        await page.expect_state("tab", "patches")
        await wait_for_svg_contains(page, "visual_auth")
        indicator = page.app.query_one(
            "#updates-indicator",
            UpdatesAvailableIndicator,
        )
        indicator._clock = lambda: 1007.0
        indicator.set_running((_stopwatch_run(started_at=1000.0),))
        await wait_for_state(
            page,
            lambda: indicator.render().plain == "updates:  ⚙  0:07 ",
            description="updating updates indicator without counts",
        )
        page.app.refresh(layout=True)
        await page.app.wait_for_refresh()
        await wait_for_visual_idle(page)

        ace_png_visual.assert_page_png(
            page,
            "updates_indicator_updating_no_counts_120x40",
            title="ACE updating updates indicator without counts",
        )


async def test_updates_indicator_restart_pending_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A queued restart leads the badge with the yellow gear inset."""
    patch_startup_loaders(monkeypatch)

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        await page.expect_state("tab", "patches")
        await wait_for_svg_contains(page, "visual_auth")
        indicator = page.app.query_one(
            "#updates-indicator",
            UpdatesAvailableIndicator,
        )
        indicator.set_available(3)
        indicator.set_restart_pending(
            PendingUpdateRestart(
                blocker_labels=("comprehensive update",),
                blocker_identities=("comprehensive-update-1",),
                queued_at=1700000000.0,
                restart_by=1700000060.0,
            )
        )
        await wait_for_state(
            page,
            lambda: (
                indicator.gear_state == "restart_pending"
                and indicator.render().plain == "updates:  ⚙  ⬆ 3 "
            ),
            description="restart-pending updates indicator",
        )
        page.app.refresh(layout=True)
        await page.app.wait_for_refresh()
        await wait_for_visual_idle(page)

        ace_png_visual.assert_page_png(
            page,
            "updates_indicator_restart_pending_120x40",
            title="ACE restart-pending updates indicator",
        )


async def test_updates_indicator_failed_no_counts_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A recorded failure keeps the badge visible with only the red gear."""
    patch_startup_loaders(monkeypatch)

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        await page.expect_state("tab", "patches")
        await wait_for_svg_contains(page, "visual_auth")
        indicator = page.app.query_one(
            "#updates-indicator",
            UpdatesAvailableIndicator,
        )
        indicator.set_last_failure(
            UpdateFailure(
                attempt_id="visual-failed-1",
                label="comprehensive update",
                proc_type="comprehensive-update",
                stage="apply",
                started_at=1700000000.0,
                finished_at=1700000010.0,
                error="boom",
                output_tail="",
                interrupted=False,
            )
        )
        await wait_for_state(
            page,
            lambda: indicator.render().plain == "updates:  ⚙ ",
            description="failed updates indicator without counts",
        )
        page.app.refresh(layout=True)
        await page.app.wait_for_refresh()
        await wait_for_visual_idle(page)

        ace_png_visual.assert_page_png(
            page,
            "updates_indicator_failed_no_counts_120x40",
            title="ACE failed updates indicator without counts",
        )


async def test_updates_indicator_with_neighbors_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Mixed + core badge next to the proc/monitor gears in the procs group."""
    import sase.ace.tui.widgets.alias_overrides_indicator as alias_overrides_indicator

    from sase.ace.tui.widgets import ProcIndicator
    from sase.llm_provider import TemporaryLLMOverride

    patch_startup_loaders(monkeypatch)
    alias_override = TemporaryLLMOverride(
        provider="claude",
        model="opus",
        raw_model="claude/opus",
        created_at=100.0,
        expires_at=None,
        source="test",
        effort="max",
    )
    monkeypatch.setattr(
        alias_overrides_indicator,
        "get_active_alias_overrides",
        lambda: {"medium": alias_override},
    )

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        await page.expect_state("tab", "patches")
        await wait_for_svg_contains(page, "visual_auth")
        indicator = page.app.query_one(
            "#updates-indicator",
            UpdatesAvailableIndicator,
        )
        proc_indicator = page.app.query_one("#proc-indicator", ProcIndicator)
        proc_indicator.set_model(1, "1 TUI background proc")
        indicator.set_available(3, core=True, agent_cli_count=2)
        await wait_for_state(
            page,
            lambda: indicator.render().plain == " ⬆ 3  core  CLI ⬆ 2 ",
            description="mixed core-rebuild updates indicator with neighbors",
        )
        await wait_for_state(
            page,
            lambda: proc_indicator.render().plain.strip() != "",
            description="proc and monitor gear chips visible",
        )
        page.app.refresh(layout=True)
        await page.app.wait_for_refresh()
        await wait_for_visual_idle(page)

        ace_png_visual.assert_page_png(
            page,
            "updates_indicator_with_neighbors_120x40",
            title="ACE updates indicator with neighbors",
        )


async def test_updates_indicator_stopwatch_estimating_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Stopwatch with an estimate shortly after the update started."""
    from sase.ace._update_runs_model import UpdateRunHistory

    patch_startup_loaders(monkeypatch)

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        await page.expect_state("tab", "patches")
        await wait_for_svg_contains(page, "visual_auth")
        monkeypatch.setattr(page.app, "_update_proc_indicator", lambda: None)
        indicator = page.app.query_one(
            "#updates-indicator",
            UpdatesAvailableIndicator,
        )
        indicator.set_available(3)
        indicator._clock = lambda: 1010.0
        indicator.set_running((_stopwatch_run(started_at=1000.0),))
        indicator.set_run_history(
            UpdateRunHistory(
                durations_by_profile={
                    "comprehensive-update|comprehensive update": tuple([372.0] * 20)
                }
            )
        )
        await wait_for_state(
            page,
            lambda: indicator.render().plain == "updates:  ⚙  0:10 / ~7m  ⬆ 3 ",
            description="stopwatch estimating updates indicator",
        )
        page.app.refresh(layout=True)
        await page.app.wait_for_refresh()
        await wait_for_visual_idle(page)

        ace_png_visual.assert_page_png(
            page,
            "updates_indicator_stopwatch_estimating_120x40",
            title="ACE stopwatch estimating updates indicator",
        )


async def test_updates_indicator_stopwatch_progress_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Stopwatch about 40% through its estimate beside the counts."""
    from sase.ace._update_runs_model import UpdateRunHistory

    patch_startup_loaders(monkeypatch)

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        await page.expect_state("tab", "patches")
        await wait_for_svg_contains(page, "visual_auth")
        monkeypatch.setattr(page.app, "_update_proc_indicator", lambda: None)
        indicator = page.app.query_one(
            "#updates-indicator",
            UpdatesAvailableIndicator,
        )
        indicator.set_available(3)
        indicator._clock = lambda: 1168.0
        indicator.set_running((_stopwatch_run(started_at=1000.0),))
        indicator.set_run_history(
            UpdateRunHistory(
                durations_by_profile={
                    "comprehensive-update|comprehensive update": tuple([372.0] * 20)
                }
            )
        )
        await wait_for_state(
            page,
            lambda: indicator.render().plain == "updates:  ⚙  2:48 / ~7m  ⬆ 3 ",
            description="stopwatch progress updates indicator",
        )
        page.app.refresh(layout=True)
        await page.app.wait_for_refresh()
        await wait_for_visual_idle(page)

        ace_png_visual.assert_page_png(
            page,
            "updates_indicator_stopwatch_progress_120x40",
            title="ACE stopwatch progress updates indicator",
        )


async def test_updates_indicator_stopwatch_overtime_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Stopwatch past its estimate renders the solid overtime pill."""
    from sase.ace._update_runs_model import UpdateRunHistory

    patch_startup_loaders(monkeypatch)

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        await page.expect_state("tab", "patches")
        await wait_for_svg_contains(page, "visual_auth")
        monkeypatch.setattr(page.app, "_update_proc_indicator", lambda: None)
        indicator = page.app.query_one(
            "#updates-indicator",
            UpdatesAvailableIndicator,
        )
        indicator.set_available(3)
        # Load the run while its samples are still fresh, then advance the
        # clock past the estimate: starting at 1500 would filter out every
        # 372s sample before the estimate is established.
        now = [1100.0]
        indicator._clock = lambda: now[0]
        indicator.set_running((_stopwatch_run(started_at=1000.0),))
        indicator.set_run_history(
            UpdateRunHistory(
                durations_by_profile={
                    "comprehensive-update|comprehensive update": tuple([372.0] * 20)
                }
            )
        )
        await wait_for_state(
            page,
            lambda: "/ ~7m" in indicator.render().plain,
            description="stopwatch estimate before overtime",
        )
        now[0] = 1500.0
        indicator._on_stopwatch_tick()
        await wait_for_state(
            page,
            lambda: indicator.render().plain == "updates:  ⚙  8:20 / ~7m  ⬆ 3 ",
            description="stopwatch overtime updates indicator",
        )
        page.app.refresh(layout=True)
        await page.app.wait_for_refresh()
        await wait_for_visual_idle(page)

        ace_png_visual.assert_page_png(
            page,
            "updates_indicator_stopwatch_overtime_120x40",
            title="ACE stopwatch overtime updates indicator",
        )
