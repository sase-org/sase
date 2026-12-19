"""Plan-approval verdict refresh after Launch-coder toggles."""

from __future__ import annotations

import unittest.mock as mock

from textual.app import App
from textual.widgets import Button, Static

from sase.ace.tui.modals.gate_branch_controls import GateBranchControls
from sase.ace.tui.modals.plan_approval_modal import PlanApprovalModal
from sase.sdd.plan_validate import validate_plan
from tests.ace.tui._plan_decision_ace_shared import plan_decision_definitions
from tests.plan_validation_helpers import VALID_TALE_PLAN

EXPLICIT_MODEL_PLAN = VALID_TALE_PLAN.replace(
    "size: small\n",
    "size: small\nmodel: claude/opus@xhigh\n",
)
EDITED_MODEL_PLAN = VALID_TALE_PLAN.replace(
    "size: small\n",
    "size: small\nmodel: claude/opus@high\n",
)


class _TestApp(App[None]):
    ENABLE_COMMAND_PALETTE = False


def _plain(widget: object) -> str:
    rendered = widget.render()  # type: ignore[union-attr]
    return rendered.plain if hasattr(rendered, "plain") else str(rendered)


def _write_plan(tmp_path, content: str) -> str:
    path = tmp_path / "plan.md"
    path.write_text(content, encoding="utf-8")
    return str(path)


def _modal(
    plan_file: str,
    *,
    content: str | None,
    decisions: list[dict] | None = None,
    request_id: str = "req-coder-verdict",
) -> PlanApprovalModal:
    return PlanApprovalModal(
        plan_file,
        default_choice="tale",
        plan_content=content,
        decision_definitions=list(decisions or []),
        review_revision=1 if decisions else None,
        request_id=request_id,
    )


async def _toggle_launch_coder_keyboard(pilot, modal: PlanApprovalModal) -> None:
    coder = modal.query_one("#gate-option-0-0", Button)
    coder.focus()
    await pilot.pause()
    await pilot.press("space")
    await pilot.pause()


def _toggle_launch_coder_button(modal: PlanApprovalModal) -> None:
    modal.query_one("#gate-option-0-0", Button).press()


def _wrap_read_after_mount(modal: PlanApprovalModal) -> dict[str, int]:
    reads = {"n": 0}
    orig = modal._read_plan_file

    def _counting() -> str:
        reads["n"] += 1
        return orig()

    modal._read_plan_file = _counting  # type: ignore[method-assign]
    return reads


async def test_explicit_model_verdict_toggles_by_keyboard_and_button(tmp_path) -> None:
    plan_file = _write_plan(tmp_path, EXPLICIT_MODEL_PLAN)
    modal = _modal(plan_file, content=EXPLICIT_MODEL_PLAN)
    async with _TestApp().run_test(size=(120, 40)) as pilot:
        pilot.app.push_screen(modal)
        await pilot.pause()
        reads = _wrap_read_after_mount(modal)
        with mock.patch(
            "sase.sdd.plan_validate.validate_plan",
            wraps=validate_plan,
        ) as patched:
            summary = modal.query_one("#plan-verdict-summary", Static)
            footer = modal.query_one("#plan-approval-footer", Static)
            assert "→ coder + commit · model claude/opus@xhigh" in _plain(summary)
            assert "Tale" in _plain(footer)
            controls = modal.query_one(GateBranchControls)
            assert controls.selected_option_ids(0) == ("approve", "commit")

            before = patched.call_count
            await _toggle_launch_coder_keyboard(pilot, modal)
            assert controls.selected_option_ids(0) == ("commit",)
            assert _plain(summary) == "→ commit"
            assert "model" not in _plain(summary)
            assert "Commit" in _plain(footer)
            assert "Tale" not in _plain(footer)
            assert patched.call_count == before
            assert reads["n"] == 0

            _toggle_launch_coder_button(modal)
            await pilot.pause()
            assert controls.selected_option_ids(0) == ("approve", "commit")
            assert "→ coder + commit · model claude/opus@xhigh" in _plain(summary)
            assert "Tale" in _plain(footer)
            assert patched.call_count == before
            assert reads["n"] == 0


async def test_size_derived_route_and_reviewed_content_edit(tmp_path) -> None:
    plan_file = _write_plan(tmp_path, VALID_TALE_PLAN)
    modal = _modal(plan_file, content=VALID_TALE_PLAN, request_id="req-size-route")
    async with _TestApp().run_test(size=(120, 40)) as pilot:
        pilot.app.push_screen(modal)
        await pilot.pause()
        reads = _wrap_read_after_mount(modal)
        with mock.patch(
            "sase.sdd.plan_validate.validate_plan",
            wraps=validate_plan,
        ) as patched:
            summary = modal.query_one("#plan-verdict-summary", Static)
            assert "→ coder + commit · model @small" in _plain(summary)

            before = patched.call_count
            await _toggle_launch_coder_keyboard(pilot, modal)
            assert _plain(summary) == "→ commit"
            assert patched.call_count == before
            assert reads["n"] == 0

            _toggle_launch_coder_button(modal)
            await pilot.pause()
            assert "→ coder + commit · model @small" in _plain(summary)
            assert patched.call_count == before
            assert reads["n"] == 0

            modal.render_reviewed_content(EDITED_MODEL_PLAN)
            await pilot.pause()
            assert "→ coder + commit · model claude/opus@high" in _plain(summary)
            assert "@small" not in _plain(summary)


async def test_path_only_toggle_does_not_reread_or_revalidate(tmp_path) -> None:
    plan_file = _write_plan(tmp_path, EXPLICIT_MODEL_PLAN)
    modal = _modal(plan_file, content=None, request_id="req-path-only")
    async with _TestApp().run_test(size=(120, 40)) as pilot:
        pilot.app.push_screen(modal)
        await pilot.pause()
        reads = _wrap_read_after_mount(modal)
        with mock.patch(
            "sase.sdd.plan_validate.validate_plan",
            wraps=validate_plan,
        ) as patched:
            summary = modal.query_one("#plan-verdict-summary", Static)
            assert "→ coder + commit · model claude/opus@xhigh" in _plain(summary)
            before = patched.call_count
            await _toggle_launch_coder_keyboard(pilot, modal)
            assert _plain(summary) == "→ commit"
            _toggle_launch_coder_button(modal)
            await pilot.pause()
            assert "→ coder + commit · model claude/opus@xhigh" in _plain(summary)
            assert patched.call_count == before
            assert reads["n"] == 0


async def test_verdict_toggles_with_decisions(tmp_path) -> None:
    plan_file = _write_plan(tmp_path, EXPLICIT_MODEL_PLAN)
    modal = _modal(
        plan_file,
        content=EXPLICIT_MODEL_PLAN,
        decisions=plan_decision_definitions(tmp_path),
        request_id="req-decisions",
    )
    async with _TestApp().run_test(size=(120, 40)) as pilot:
        pilot.app.push_screen(modal)
        await pilot.pause()
        reads = _wrap_read_after_mount(modal)
        with mock.patch(
            "sase.sdd.plan_validate.validate_plan",
            wraps=validate_plan,
        ) as patched:
            summary = modal.query_one("#plan-verdict-summary", Static)
            footer = modal.query_one("#plan-approval-footer", Static)
            text = _plain(summary)
            assert "coder + commit" in text
            assert "claude/opus@xhigh" in text
            assert "Tale" in _plain(footer)

            before = patched.call_count
            await _toggle_launch_coder_keyboard(pilot, modal)
            toggled = _plain(summary)
            assert "claude/opus@xhigh" not in toggled
            assert "commit" in toggled
            assert "coder + commit" not in toggled
            assert "Commit" in _plain(footer)
            assert patched.call_count == before
            assert reads["n"] == 0

            _toggle_launch_coder_button(modal)
            await pilot.pause()
            restored = _plain(summary)
            assert "coder + commit" in restored
            assert "claude/opus@xhigh" in restored
            assert patched.call_count == before
            assert reads["n"] == 0
