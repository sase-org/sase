"""The Agents restart notice and the list it opens at two terminal widths."""

from __future__ import annotations

import pytest

from sase.ace.testing import AcePage
from sase.ace.tui.actions.event_refresh import _reboot
from sase.ace.tui.widgets import reboot_line
from sase.reboot.summary import RestartSummary
from tests.ace.tui._reboot_fixtures import NOW, status, summary
from tests.ace.tui.visual._ace_agents_png_snapshot_helpers import pin_agents_visual_now
from tests.ace.tui.visual._ace_png_snapshot_helpers import (
    agents,
    patches,
    patch_startup_loaders,
    wait_for_startup,
    wait_for_visual_idle,
)
from tests.ace.tui.visual._provider_usage_indicator_fixtures import quiet_top_bar
from tests.ace.tui.visual.png_diff import AcePngSnapshotFixture

pytestmark = pytest.mark.visual


def _view(case: str) -> RestartSummary:
    back = status("planner", "back", "Continued in its workspace.")
    paused = status(
        "coder",
        "paused",
        "The machine restarted while it was working.",
        action="resume",
        command="sase reboot resume coder",
        expires_at=1779547020,
    )
    if case == "paused":
        return summary("settled", back, paused)
    if case == "called_off":
        return summary("canceled", back, note="The machine stayed up.")
    return summary(
        "recovering",
        back,
        status(
            "reviewer",
            "needs_you",
            "It was finishing a commit.",
            finishing=True,
            command="sase agent show reviewer",
        ),
        status("tests--mon", "starting", "Handing over the interrupted command."),
        *(
            [paused, status("cleanup", "stopped", "You stopped this agent.")]
            if case == "details"
            else []
        ),
    )


@pytest.mark.parametrize("width", (120, 80))
@pytest.mark.parametrize("case", ("returning", "paused", "called_off", "details"))
async def test_reboot_return_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
    width: int,
    case: str,
) -> None:
    patch_startup_loaders(monkeypatch, agents=agents())
    pin_agents_visual_now(monkeypatch, NOW)
    quiet_top_bar(monkeypatch)
    monkeypatch.setattr(reboot_line, "local_now", lambda: NOW)
    view = _view(case)
    monkeypatch.setattr(_reboot, "read_restart_summary", lambda: view)
    monkeypatch.setattr(_reboot, "_mark_seen", lambda _id: True)
    height = 32 if width == 120 else 24
    async with AcePage(
        query='"visual"', patches=patches(), size=(width, height)
    ) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.wait_for(lambda _s: page.app._reboot_summary == view)
        if case == "details":
            await page.press("comma", "b")
            await page.expect_modal("RebootDetailsModal")
            await page.wait_for(lambda _s: page.app._reboot_summary.seen)
        await wait_for_visual_idle(page)
        name = f"reboot_{case}_{width}x{height}"
        ace_png_visual.assert_page_png(page, name, title=f"ACE {name}")
