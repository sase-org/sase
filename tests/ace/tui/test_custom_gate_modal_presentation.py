"""Title, header, and review-shell layout coverage for the shared gate modal."""

from __future__ import annotations

from typing import Any

import pytest
from textual.containers import VerticalScroll
from textual.content import Content
from textual.widgets import Static

from sase.ace.tui.modals.custom_gate_modal import CustomGateModal
from sase.notification_gates.presentation import GateChip

from ._custom_gate_modal_helpers import GateTestApp, StyledGateTestApp, data, option


async def test_preview_composes_two_pane_shell_with_document_border_title() -> None:
    modal = CustomGateModal(
        data(
            options=(option("proceed"),),
            branches=(("proceed",),),
            preview_name="change.md",
            preview_text="# Change\n",
        )
    )

    async with GateTestApp().run_test(size=(120, 40)) as pilot:
        pilot.app.push_screen(modal)
        await pilot.pause()

        assert modal.query_one(".gate-review-body")
        assert modal.query_one(".gate-review-actions")
        scroll = modal.query_one("#custom-gate-review-scroll", VerticalScroll)
        assert scroll.has_class("gate-review-document")
        assert scroll.border_title == "change.md"
        assert not modal.query_one("#custom-gate-container").has_class(
            "gate-review-shell--compact"
        )
        assert modal.has_class("-gate-review-wide")


async def test_preview_uses_narrow_breakpoint_below_threshold() -> None:
    modal = CustomGateModal(
        data(
            options=(option("proceed"),),
            branches=(("proceed",),),
            preview_name="change.md",
            preview_text="# Change\n",
        )
    )

    async with GateTestApp().run_test(size=(90, 40)) as pilot:
        pilot.app.push_screen(modal)
        await pilot.pause()

        assert modal.has_class("-gate-review-narrow")
        assert not modal.has_class("-gate-review-wide")


async def test_previewless_gate_composes_compact_actions_only() -> None:
    modal = CustomGateModal(
        data(options=(option("proceed"),), branches=(("proceed",),))
    )

    async with GateTestApp().run_test(size=(120, 40)) as pilot:
        pilot.app.push_screen(modal)
        await pilot.pause()

        shell = modal.query_one("#custom-gate-container")
        assert shell.has_class("gate-review-shell--compact")
        assert not modal.query(".gate-review-body")
        assert not modal.query(".gate-review-document")
        actions = modal.query_one("#custom-gate-review-scroll", VerticalScroll)
        assert actions.has_class("gate-review-actions--compact")


def _title(**overrides: Any) -> Content:
    return CustomGateModal(
        data(options=(option("proceed"),), branches=(("proceed",),), **overrides)
    )._title()


def _style_of(title: Content, text: str) -> str:
    """Return the one style that covers all of *text*."""
    start = title.plain.index(text)
    styles = [
        str(span.style)
        for span in title.spans
        if span.start <= start and span.end >= start + len(text)
    ]
    assert len(styles) == 1
    return styles[0]


def test_title_skips_absent_parts_and_a_kind_that_repeats_the_headline() -> None:
    assert _title().plain == "🛡️ Custom Gate\nreview-agent"
    assert _title(sender="").plain == "🛡️ Custom Gate"


def test_title_puts_the_headline_above_chip_kind_sender_and_filer() -> None:
    title = _title(
        title="Task Triage",
        gate_title="Review follow-up",
        chip=GateChip("≈", "flake", "#AF87FF"),
        origin_agent="claude_coder",
    )

    assert title.plain == (
        "🛡️ Review follow-up\n"
        "≈ flake  ·  Task Triage  ·  review-agent  ·  filed by @claude_coder"
    )
    assert _style_of(title, "🛡️ Review follow-up") == "bold cyan"
    assert _style_of(title, "≈ flake") == "bold #AF87FF"
    assert _style_of(title, "Task Triage") == "$foreground-muted"
    assert _style_of(title, "review-agent") == "bold"
    assert _style_of(title, "filed by ") == "$foreground-muted"
    assert _style_of(title, "@claude_coder") == "bold $text-primary"
    assert _style_of(title, "  ·  ") == "$foreground-disabled"


def test_title_leaves_the_request_id_to_the_debug_view() -> None:
    assert "custom-ace" not in _title(gate_title="Deploy").plain


def test_title_degrades_malformed_chip_color() -> None:
    title = _title(chip=GateChip("≈", "flake", "not-a-color"))

    assert _style_of(title, "≈ flake") == "bold"


def test_title_shows_markup_in_every_part_literally() -> None:
    title = _title(
        title="[red]kind[/]",
        gate_title="[b]Ship[/b]",
        sender="[link]",
        chip=GateChip("[", "x[/]y"),
    )

    assert title.plain == "🛡️ [b]Ship[/b]\n[ x[/]y  ·  [red]kind[/]  ·  [link]"


def test_title_falls_back_to_the_recorded_filer_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(_name: str) -> str:
        raise ValueError("unknown agent")

    monkeypatch.setattr("sase.core.agent_identity_facade.present_agent_name", refuse)

    assert _title(origin_agent="far/agent").plain.endswith("filed by @far/agent")


async def test_header_wraps_and_keeps_the_filer_out_of_the_context_pane() -> None:
    modal = CustomGateModal(
        data(
            options=(option("proceed"),),
            branches=(("proceed",),),
            title="Task Triage",
            gate_title="Review the follow-up " * 5,
            origin_agent="claude_coder",
        )
    )

    async with StyledGateTestApp().run_test(size=(80, 40)) as pilot:
        pilot.app.push_screen(modal)
        await pilot.pause()

        header = modal.query_one("#custom-gate-title", Static)
        assert header.render() == modal._title()
        assert header.size.height > 2
        assert not modal.query("#custom-gate-origin")
        context = modal.query_one("#custom-gate-review-scroll").children[0]
        assert isinstance(context, Static)
        assert context.render() == "Context"


async def test_password_warning_renders_exact_system_password_warning() -> None:
    modal = CustomGateModal(
        data(
            options=(option("proceed"),),
            branches=(("proceed",),),
            password_warning=True,
        )
    )

    async with GateTestApp().run_test(size=(120, 40)) as pilot:
        pilot.app.push_screen(modal)
        await pilot.pause()

        warning = modal.query_one("#custom-gate-password-warning", Static)
        assert modal.query_one("#custom-gate-review-scroll").children[0] is warning
        assert "Never enter your system password here" in warning.render().plain
        assert warning.has_class("gate-review-password-warning")
