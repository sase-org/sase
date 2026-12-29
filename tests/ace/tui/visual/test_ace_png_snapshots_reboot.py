"""The Q menu and reboot screen, with a scripted engine and no system helper."""

from __future__ import annotations

import threading
from typing import Any

import pytest

from sase.ace.testing import AcePage
from sase.ace.tui.modals import _reboot_session, reboot_modal
from sase.reboot.operation_models import (
    Outcome,
    RebootResult,
    RebootUI,
    Stage,
    Step,
    Topic,
)
from sase.reboot.preview_models import RebootPreview
from sase.reboot.returns import ReturnResult
from sase.reboot.rollback import Rollback
from tests.ace.tui._reboot_screen import preview, question
from tests.ace.tui.visual._ace_png_snapshot_helpers import (
    patches,
    patch_startup_loaders,
    wait_for_startup,
    wait_for_svg_contains,
    wait_for_visual_idle,
)
from tests.ace.tui.visual.png_diff import AcePngSnapshotFixture

pytestmark = pytest.mark.visual


@pytest.mark.parametrize(
    ("state", "visible"),
    [
        ("menu", "Reboot athena"),
        ("preview", "notes-cleanup"),
        ("narrow", "notes-cleanup"),
        ("refusal", "Cannot restart"),
        ("pausing", "3 of 5 saved"),
        ("question", "retry save"),
        ("canceled", "3 continued"),
    ],
)
async def test_reboot_screen_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
    state: str,
    visible: str,
) -> None:
    patch_startup_loaders(monkeypatch)
    monkeypatch.setattr("socket.gethostname", lambda: "athena")
    narrow = state == "narrow"
    size = (80, 24) if narrow else (120, 40)
    shown = preview(narrow=narrow)
    if state == "refusal":
        shown = RebootPreview(
            "athena",
            None,
            (
                "Agents and monitors cannot restart this machine. Ask the user through /sase_gate.",
            ),
        )
    monkeypatch.setattr(reboot_modal, "preview_reboot", lambda: shown)

    def run(ui: RebootUI, **kwargs: Any) -> RebootResult:
        ui.progress(Step(Stage.PAUSING, shown.rows[:5], total=5))
        ui.progress(Step(Stage.SAVED, (shown.rows[2],), done=3, total=5))
        if state == "question":
            ui.choose(question(Topic.FAILURES), ui.canceled)
        else:
            tick = threading.Event()
            while not ui.canceled():
                tick.wait(0.05)
        return RebootResult(
            Outcome.CANCELED,
            "You called it off.",
            started=True,
            rollback=Rollback(
                finished=True, results=[ReturnResult(str(i), "back") for i in range(3)]
            ),
        )

    monkeypatch.setattr(_reboot_session, "run_reboot", run)
    async with AcePage(query='"visual"', size=size, patches=patches()) as page:
        await wait_for_startup(page)
        await page.press("Q")
        await page.expect_modal("QuitOptionsModal")
        if state != "menu":
            await page.press("b")
            await page.expect_modal("RebootModal")
        if state in {"pausing", "question", "canceled"}:
            await wait_for_svg_contains(page, "Let agents finish")
            await page.press("y")
            if state == "canceled":
                await wait_for_svg_contains(page, "3 of 5 saved")
                await page.press("escape")
        await wait_for_svg_contains(page, visible)
        await wait_for_visual_idle(page)
        ace_png_visual.assert_page_png(
            page,
            f"reboot_{state}_{size[0]}x{size[1]}",
            title=f"ACE reboot — {state}",
        )
