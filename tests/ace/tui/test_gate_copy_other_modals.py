"""Copy-key coverage for the sudo, launch, and HITL gate modals."""

from __future__ import annotations

import shlex
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from textual import events
from textual.pilot import Pilot
from textual.screen import ModalScreen
from textual.widgets import SelectionList, Static

from sase.ace.testing import AcePage, wait_for
from sase.ace.tui.modals.gate_copy_items import GATE_VALUE_KEY_POOL
from sase.ace.tui.modals.gate_copy_modal import GateCopyModal
from sase.ace.tui.modals.launch_approval_modal import LaunchApprovalModal
from sase.ace.tui.modals.sudo_copy_items import build_sudo_copy_context
from sase.ace.tui.modals.sudo_request_modal import (
    SudoCommandReviewData,
    SudoRequestModal,
    SudoRequestModalData,
)
from sase.ace.tui.modals.workflow_hitl_modal import (
    WorkflowHITLInput,
    WorkflowHITLModal,
)
from sase.ace.tui.widgets.single_line_vim_text_area import SingleLineVimTextArea

from ._custom_gate_modal_helpers import GateTestApp, StyledGateTestApp

_LONG_ARGV = (
    "/usr/bin/bash",
    "-c",
    "printf '%s\\n' \"it's $HOME\" && install -m 0644 "
    "/tmp/build/output/very/long/path/service.conf /etc/service/service.conf",
)
_LONG_COMMAND = shlex.join(_LONG_ARGV)
_SHORT_COMMAND = "/usr/bin/true --verify"


@pytest.fixture(name="clipboard")
def clipboard_fixture(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """Collect clipboard writes instead of touching the host clipboard."""
    copied: list[str] = []

    def collect(content: str) -> bool:
        copied.append(content)
        return True

    monkeypatch.setattr(
        "sase.ace.tui.actions.clipboard._delivery.copy_to_system_clipboard", collect
    )
    yield copied


def _sudo_data(request_id: str = "sudo-copy") -> SudoRequestModalData:
    return SudoRequestModalData(
        request_id=request_id,
        title="Install service config",
        sender="sudo",
        reason="Install one reviewed file",
        commands=(
            SudoCommandReviewData("install", _LONG_ARGV, "sha-install"),
            SudoCommandReviewData(
                "verify", ("/usr/bin/true", "--verify"), "sha-verify"
            ),
        ),
        run_as="root",
        cwd="/srv",
        env=(("LC_ALL", "C"),),
        timeout_seconds=30,
        stop_policy="stop_on_failure",
        output_policy="none",
        machine="athena",
        manifest_sha256="sha-manifest",
        risk_badges=("root",),
    )


def _hitl(output: Any, output_types: dict[str, str] | None = None) -> WorkflowHITLModal:
    return WorkflowHITLModal(
        WorkflowHITLInput(
            step_name="review",
            step_type="agent",
            output=output,
            workflow_name="test",
            output_types=output_types or {},
        )
    )


async def _open(
    pilot: Pilot[None], modal: ModalScreen, results: list[Any] | None = None
) -> None:
    pilot.app.push_screen(modal, (results if results is not None else []).append)
    await wait_for(pilot, lambda: modal.is_mounted and pilot.app.focused is not None)


async def _open_panel(pilot: Pilot[None]) -> GateCopyModal:
    await pilot.press("y")
    await wait_for(pilot, lambda: isinstance(pilot.app.screen, GateCopyModal))
    await pilot.pause()
    screen = pilot.app.screen
    assert isinstance(screen, GateCopyModal)
    return screen


async def test_sudo_copies_the_whole_command_the_checklist_cuts(
    clipboard: list[str],
) -> None:
    results: list[Any] = []
    modal = SudoRequestModal(_sudo_data())
    async with StyledGateTestApp().run_test(size=(120, 40)) as pilot:
        await _open(pilot, modal, results)
        checklist = modal.query_one("#sudo-command-list", SelectionList)
        checklist.deselect("install")
        checklist.highlighted = 1
        await pilot.pause()
        assert len(_LONG_COMMAND) > 92
        label = str(checklist.get_option_at_index(0).prompt)
        assert label.endswith("...")
        assert _LONG_COMMAND not in label

        panel = await _open_panel(pilot)
        assert "without its directory, environment or user" in panel.context.subtitle
        assert [(row.key, row.label) for row in panel.context.rows] == [
            ("1", "install"),
            ("2", "verify"),
        ]
        await pilot.press("1")
        await wait_for(pilot, lambda: bool(clipboard))
        await wait_for(pilot, lambda: pilot.app.screen is modal)

        assert clipboard == [_LONG_COMMAND]
        assert shlex.split(clipboard[0]) == list(_LONG_ARGV)
        assert modal._selected_command_ids() == ("verify",)
        assert checklist.highlighted == 1
        assert checklist.has_focus
        assert results == []


async def test_sudo_queued_y_enter_copies_and_leaves_the_request_alone(
    clipboard: list[str],
) -> None:
    results: list[Any] = []
    modal = SudoRequestModal(_sudo_data())
    async with GateTestApp().run_test(size=(120, 40)) as pilot:
        await _open(pilot, modal, results)
        pilot.app.post_message(events.Key("y", "y"))
        pilot.app.post_message(events.Key("enter", "\r"))
        await wait_for(pilot, lambda: bool(clipboard))
        await wait_for(pilot, lambda: pilot.app.screen is modal)

        assert clipboard == [_LONG_COMMAND]
        assert modal._selected_command_ids() == ("install", "verify")
        assert results == []


async def test_sudo_panel_starts_on_the_first_command_not_yet_copied(
    clipboard: list[str],
) -> None:
    async with GateTestApp().run_test(size=(120, 40)) as pilot:
        modal = SudoRequestModal(_sudo_data())
        await _open(pilot, modal)
        assert (await _open_panel(pilot)).context.initial_row_key == "1"
        await pilot.press("enter")
        await wait_for(pilot, lambda: modal._copied_texts() == {_LONG_COMMAND})
        await pilot.press("escape")
        await wait_for(pilot, lambda: pilot.app.screen is not modal)

        # The marks follow the request, so closing and reopening keeps them.
        await _open(pilot, SudoRequestModal(_sudo_data()))
        panel = await _open_panel(pilot)
        assert [row.marker for row in panel.context.rows] == ["✓", None]
        assert panel.context.initial_row_key == "2"
        assert panel.context.sections[0].title == "COMMANDS · 1 of 2 copied"
        await pilot.press("enter")
        await wait_for(pilot, lambda: len(clipboard) == 2)
        assert clipboard == [_LONG_COMMAND, _SHORT_COMMAND]

        other = SudoRequestModal(_sudo_data("another-request"))
        await _open(pilot, other)
        assert other._copied_texts() == set()


def test_sudo_row_previews_keep_the_real_program_and_cut_only_the_end() -> None:
    two_lines = "/usr/bin/bash -c 'echo a\necho b'"
    context = build_sudo_copy_context(
        [("long", _LONG_COMMAND), ("lines", two_lines)], frozenset()
    )
    long, lines = context.rows
    assert long.value == _LONG_COMMAND
    assert long.preview.endswith("…")
    assert _LONG_COMMAND.startswith(long.preview[:-1])
    assert (lines.value, lines.preview, lines.badge) == (
        two_lines,
        "/usr/bin/bash -c 'echo a",
        "+1 lines",
    )


def test_sudo_rows_past_the_last_key_never_claim_the_start() -> None:
    commands = [(f"c{n}", f"run {n}") for n in range(len(GATE_VALUE_KEY_POOL) + 2)]
    keyed = frozenset(command for _id, command in commands[:-2])
    context = build_sudo_copy_context(commands, keyed)
    assert [row.key for row in context.rows[-2:]] == ["", ""]
    assert context.initial_row_key is None


async def test_y_typed_in_the_sudo_feedback_box_is_text(clipboard: list[str]) -> None:
    modal = SudoRequestModal(_sudo_data())
    async with GateTestApp().run_test(size=(120, 40)) as pilot:
        await _open(pilot, modal)
        feedback = modal.query_one("#sudo-deny-feedback", SingleLineVimTextArea)
        feedback.focus()
        await wait_for(pilot, lambda: feedback.has_focus)
        await pilot.press("w", "h", "y")
        await pilot.pause()
        assert feedback.text == "why"
        assert pilot.app.screen is modal

        modal.query_one("#sudo-command-list", SelectionList).focus()
        await pilot.pause()
        await _open_panel(pilot)
        assert feedback.text == "why"
        assert clipboard == []


async def test_launch_copies_the_file_and_not_the_humanized_preview(
    clipboard: list[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        "sase.project_display_names.humanize_vcs_refs_in_text",
        lambda text: text.replace("#gh:acme__app", "+app"),
    )
    written = "# Launch\r\n\r\n#gh:acme__app Fix the `é` bug\n"
    preview = tmp_path / "launch_preview.md"
    preview.write_bytes(written.encode("utf-8"))
    results: list[Any] = []
    modal = LaunchApprovalModal(preview_file=str(preview), request_id="r")
    async with GateTestApp().run_test(size=(120, 40)) as pilot:
        await _open(pilot, modal, results)
        shown = str(modal.query_one("#launch-approval-content", Static).render())
        assert "+app Fix" in shown
        assert "\r" not in shown
        await pilot.press("y")
        await wait_for(pilot, lambda: bool(clipboard))
        assert clipboard == [written]
        assert pilot.app.screen is modal
        assert results == []


@pytest.mark.parametrize(
    ("content", "warning"),
    [
        (None, "No launch preview file was attached"),
        ("missing", "The launch preview could not be read"),
        (b"ok \xff\n", "The launch preview contains invalid UTF-8"),
        (b"", "The launch preview is empty"),
    ],
    ids=["none", "missing", "invalid", "empty"],
)
async def test_launch_without_a_whole_preview_warns_and_copies_nothing(
    clipboard: list[str], tmp_path: Path, content: bytes | str | None, warning: str
) -> None:
    preview = tmp_path / "launch_preview.md"
    if isinstance(content, bytes):
        preview.write_bytes(content)
    modal = LaunchApprovalModal(
        preview_file=None if content is None else str(preview), request_id="r"
    )
    app = GateTestApp()
    async with app.run_test(size=(120, 40)) as pilot:
        await _open(pilot, modal)
        await pilot.press("y")
        await wait_for(pilot, lambda: bool(app.recorded_notifications))
        assert app.recorded_notifications == [(warning, "warning")]
        assert app.screen is modal
        assert clipboard == []


async def test_hitl_copies_the_output_without_its_attached_files(
    clipboard: list[str], tmp_path: Path
) -> None:
    report = tmp_path / "report.md"
    report.write_text("attached body\n", encoding="utf-8")
    results: list[Any] = []
    modal = _hitl({"status": "ready", "report": str(report)}, {"report": "path"})
    async with GateTestApp().run_test(size=(120, 40)) as pilot:
        await _open(pilot, modal, results)
        await pilot.press("y")
        await wait_for(pilot, lambda: bool(clipboard))
        assert clipboard == [f"status: ready\nreport: {report}\n"]
        assert pilot.app.screen is modal
        assert results == []


@pytest.mark.parametrize(
    ("output", "expected"),
    [({"_data": ["a", "b"]}, "- a\n- b\n"), ("plain text", "plain text")],
    ids=["wrapped", "text"],
)
async def test_hitl_copies_the_same_text_it_shows(
    clipboard: list[str], output: Any, expected: str
) -> None:
    async with GateTestApp().run_test(size=(120, 40)) as pilot:
        await _open(pilot, _hitl(output))
        await pilot.press("y")
        await wait_for(pilot, lambda: bool(clipboard))
        assert clipboard == [expected]


async def test_hitl_without_output_warns_and_copies_nothing(
    clipboard: list[str],
) -> None:
    app = GateTestApp()
    async with app.run_test(size=(120, 40)) as pilot:
        await _open(pilot, _hitl(""))
        await pilot.press("y")
        await wait_for(pilot, lambda: bool(app.recorded_notifications))
        assert app.recorded_notifications == [
            ("This step has no output to copy", "warning")
        ]
        assert clipboard == []


async def test_every_footer_names_the_copy_key() -> None:
    async with GateTestApp().run_test(size=(120, 40)) as pilot:
        for modal, footer, hint in (
            (SudoRequestModal(_sudo_data()), "#sudo-request-footer", "y copy"),
            (
                LaunchApprovalModal(preview_file=None, request_id="r"),
                "#launch-approval-footer",
                "y=Copy",
            ),
            (_hitl("out"), "#hitl-footer", "y=Copy"),
        ):
            await _open(pilot, modal)
            assert hint in str(modal.query_one(footer, Static).render())


async def test_percent_copy_mode_still_receives_y(
    monkeypatch: pytest.MonkeyPatch, clipboard: list[str], tmp_path: Path
) -> None:
    preview = tmp_path / "launch_preview.md"
    preview.write_text("# Launch\n", encoding="utf-8")
    async with AcePage() as page:
        forwarded: list[str] = []

        def handle(key: str) -> bool:
            forwarded.append(key)
            page.app._copy_mode_active = False
            return True

        monkeypatch.setattr(page.app, "_handle_copy_key", handle)
        modals: tuple[ModalScreen, ...] = (
            SudoRequestModal(replace(_sudo_data(), request_id="percent")),
            LaunchApprovalModal(preview_file=str(preview), request_id="r"),
            _hitl("out"),
        )
        for count, modal in enumerate(modals, start=1):
            page.app.push_screen(modal)
            await page.expect_modal(type(modal).__name__)
            page.app._copy_mode_active = True
            await page.press("y")
            await page.expect_modal(type(modal).__name__)
            assert forwarded == ["y"] * count
        assert clipboard == []
