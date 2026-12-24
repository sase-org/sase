"""Launch-wiring tests for prompts submitted from a prompt bar's own panes.

Covers what ``_finish_agent_launch`` does with a ``PromptSubmissionOrigin``: the
placeholder labels a relaunched pane inherits, consuming the submitted pane only
once its launch is accepted, and applying collected values back to the panes.
"""

from __future__ import annotations

from typing import cast

import pytest

from sase.ace.tui.modals.input_collection_modal import InputCollectionModal
from sase.ace.tui.widgets.prompt_input_bar import (
    PlaceholderApplyOutcome,
    PromptInputBar,
    PromptSubmissionOrigin,
)
from sase.ace.tui.widgets.prompt_stack import PromptStackState
from sase.agent.prompt_inputs import PromptInputError
from sase.agent.prompt_placeholder_inputs import PromptInputsResult, PromptInputValues

from tests.ace.tui._agent_launch_helpers import _FakeApp
from tests.ace.tui._prompt_input_collection_launch_helpers import (
    OPTIONAL_PROMPT,
    record_placeholder_texts_fixture,  # noqa: F401 (registers the autouse fixture)
)


class _ConsumeBar:
    """Record consume_submitted_pane calls from the launch pipeline."""

    def __init__(self) -> None:
        self.is_mounted = True
        self.consume_calls: list[PromptSubmissionOrigin] = []
        self.apply_calls: list[tuple[object, tuple[str, ...], dict[str, str]]] = []
        self.apply_outcome = PlaceholderApplyOutcome(
            changed_pane_count=1,
            applied_name_count=1,
            remaining_count=0,
        )

    def can_apply_placeholder_values(self, stack: object) -> bool:
        del stack
        return self.is_mounted

    def apply_placeholder_values(
        self,
        stack: object,
        item_ids: tuple[str, ...],
        values: dict[str, str],
    ) -> PlaceholderApplyOutcome:
        self.apply_calls.append((stack, item_ids, values))
        return self.apply_outcome

    def consume_submitted_pane(self, origin: PromptSubmissionOrigin) -> bool:
        self.consume_calls.append(origin)
        return True


def _selected_pane_origin() -> tuple[_ConsumeBar, PromptSubmissionOrigin]:
    bar = _ConsumeBar()
    stack = PromptStackState.from_text("keep sibling\n---\nRefactor <the plan>")
    origin = PromptSubmissionOrigin(
        bar=cast(PromptInputBar, bar),
        stack=stack,
        item_ids=(stack.selected_item.item_id,),
        consume_on_accept=True,
    )
    return bar, origin


@pytest.mark.parametrize("consume_on_accept", (False, True))
@pytest.mark.parametrize("prompt_origin", ("typed", "generated"))
def test_relaunch_inherited_fields_launch_directly_for_submit_origins(
    consume_on_accept: bool,
    prompt_origin: str,
) -> None:
    command = (
        'sase artifact create -p "<absolute-report-path>" -l '
        '"research:<repo-relative-report-path>"'
    )
    bar = _ConsumeBar()
    stack = PromptStackState.from_panes([command, "a later pane"])
    stack.inherited_placeholder_labels = frozenset(
        {"absolute-report-path", "repo-relative-report-path"}
    )
    origin = PromptSubmissionOrigin(
        bar=cast(PromptInputBar, bar),
        stack=stack,
        item_ids=(stack.items[0].item_id,),
        consume_on_accept=consume_on_accept,
    )
    app = _FakeApp()

    app._finish_agent_launch(
        command,
        keep_bar=consume_on_accept,
        prompt_origin=prompt_origin,  # type: ignore[arg-type]
        submission_origin=origin,
    )

    assert app.pushed_screens == []
    assert app.launch_tasks[0]["prompt"] == command
    assert bar.consume_calls == ([origin] if consume_on_accept else [])


def test_relaunch_collects_only_new_placeholder_and_required_declared_input(
    recorded_placeholder_texts: list[str],
) -> None:
    command = (
        'sase artifact create -p "<absolute-report-path>" -l '
        '"research:<repo-relative-report-path>"'
    )
    prompt = "---\ninput:\n  service: word\n---\n" + command + " and <new-label>"
    bar = _ConsumeBar()
    stack = PromptStackState.single(prompt)
    stack.inherited_placeholder_labels = frozenset(
        {"absolute-report-path", "repo-relative-report-path"}
    )
    origin = PromptSubmissionOrigin(
        bar=cast(PromptInputBar, bar),
        stack=stack,
        item_ids=(stack.selected_item.item_id,),
        consume_on_accept=False,
    )
    app = _FakeApp()

    app._finish_agent_launch(prompt, submission_origin=origin)

    screen, callback = app.pushed_screens[0]
    assert isinstance(screen, InputCollectionModal)
    assert [field.text for field in screen._placeholders] == ["new-label"]
    assert [field.name for field in screen._required] == ["service"]
    assert screen._allow_apply is True
    callback(
        PromptInputsResult(
            "launch",
            PromptInputValues(
                placeholders={"new-label": "ticket-42"},
                declared={"service": "billing"},
            ),
        )
    )

    assert app.launch_tasks[0]["prompt"] == command + " and ticket-42"
    assert recorded_placeholder_texts == [
        'sase artifact create -p "" -l "research:" and <new-label>'
    ]


def test_selected_pane_accept_consumes_origin_after_launch() -> None:
    bar, origin = _selected_pane_origin()
    app = _FakeApp()

    app._finish_agent_launch(
        "plain prompt",
        keep_bar=True,
        submission_origin=origin,
    )

    assert len(app.launch_tasks) == 1
    assert bar.consume_calls == [origin]


def test_selected_pane_placeholder_cancel_does_not_consume() -> None:
    bar, origin = _selected_pane_origin()
    app = _FakeApp()

    app._finish_agent_launch(
        "Refactor <the plan>",
        keep_bar=True,
        submission_origin=origin,
    )
    _screen, callback = app.pushed_screens[0]
    callback(None)

    assert app.launch_tasks == []
    assert bar.consume_calls == []
    assert app.unmount_calls == []


def test_selected_pane_placeholder_confirm_consumes_origin() -> None:
    bar, origin = _selected_pane_origin()
    app = _FakeApp()

    app._finish_agent_launch(
        "Refactor <the plan>",
        keep_bar=True,
        submission_origin=origin,
    )
    _screen, callback = app.pushed_screens[0]
    callback(
        PromptInputsResult(
            "launch",
            PromptInputValues(placeholders={"the plan": "sase-1w8"}, declared={}),
        )
    )

    assert len(app.launch_tasks) == 1
    assert app.launch_tasks[0]["prompt"] == "Refactor sase-1w8"
    assert bar.consume_calls == [origin]


def test_selected_pane_apply_result_does_not_launch_or_consume(
    recorded_placeholder_texts: list[str],
) -> None:
    bar, origin = _selected_pane_origin()
    app = _FakeApp()
    prompt_context = app._prompt_context

    app._finish_agent_launch(
        "Refactor <the plan>",
        keep_bar=True,
        submission_origin=origin,
    )
    screen, callback = app.pushed_screens[0]
    assert isinstance(screen, InputCollectionModal)
    assert screen._allow_apply is True
    callback(
        PromptInputsResult(
            "apply",
            PromptInputValues(placeholders={"the plan": "sase-1w8"}, declared={}),
        )
    )

    assert app.launch_tasks == []
    assert bar.consume_calls == []
    assert app.unmount_calls == []
    assert app._prompt_context is prompt_context
    assert recorded_placeholder_texts == []
    assert bar.apply_calls == [
        (origin.stack, origin.item_ids, {"the plan": "sase-1w8"})
    ]
    assert ("Applied 1 placeholder (0 remaining)", None) in app.notifications


def test_stale_origin_apply_keeps_values_recoverable() -> None:
    bar, origin = _selected_pane_origin()
    bar.apply_outcome = PlaceholderApplyOutcome(
        stale=True,
        missing_item_ids=origin.item_ids,
    )
    app = _FakeApp()

    app._finish_agent_launch(
        "Refactor <the plan>",
        keep_bar=True,
        submission_origin=origin,
    )
    _screen, callback = app.pushed_screens[0]
    callback(
        PromptInputsResult(
            "apply",
            PromptInputValues(
                placeholders={"the plan": "recovered value"}, declared={}
            ),
        )
    )

    assert app.launch_tasks == []
    assert bar.apply_calls == [
        (origin.stack, origin.item_ids, {"the plan": "recovered value"})
    ]
    assert any(
        severity == "warning" and "<the plan> → recovered value" in message
        for message, severity in app.notifications
    )


def test_dead_prompt_session_apply_keeps_values_recoverable() -> None:
    bar, origin = _selected_pane_origin()
    app = _FakeApp()

    app._finish_agent_launch(
        "Refactor <the plan>",
        keep_bar=True,
        submission_origin=origin,
    )
    _screen, callback = app.pushed_screens[0]
    app._prompt_context = None
    callback(
        PromptInputsResult(
            "apply",
            PromptInputValues(placeholders={"the plan": "still visible"}, declared={}),
        )
    )

    assert bar.apply_calls == []
    assert app.launch_tasks == []
    assert any(
        severity == "warning" and "<the plan> → still visible" in message
        for message, severity in app.notifications
    )


def test_partial_origin_apply_reports_surviving_panes() -> None:
    bar, origin = _selected_pane_origin()
    second_id = origin.stack.items[0].item_id
    origin = PromptSubmissionOrigin(
        bar=origin.bar,
        stack=origin.stack,
        item_ids=(origin.item_ids[0], second_id),
        consume_on_accept=False,
    )
    bar.apply_outcome = PlaceholderApplyOutcome(
        changed_pane_count=1,
        applied_name_count=1,
        remaining_count=1,
        missing_item_ids=(second_id,),
    )
    app = _FakeApp()

    app._finish_agent_launch(
        "Refactor <the plan>",
        keep_bar=True,
        submission_origin=origin,
    )
    _screen, callback = app.pushed_screens[0]
    callback(
        PromptInputsResult(
            "apply",
            PromptInputValues(placeholders={"the plan": "new value"}, declared={}),
        )
    )

    assert bar.apply_calls == [
        (origin.stack, origin.item_ids, {"the plan": "new value"})
    ]
    assert (
        "Applied 1 placeholder (1 remaining); applied to 1 of 2 panes",
        "warning",
    ) in app.notifications


def test_project_tag_preflight_rejection_does_not_consume() -> None:
    bar, origin = _selected_pane_origin()
    app = _FakeApp()
    app._preflight_project_tags = lambda _prompt: False  # type: ignore[method-assign]

    app._finish_agent_launch(
        "+nope do work",
        keep_bar=True,
        submission_origin=origin,
    )

    assert app.launch_tasks == []
    assert bar.consume_calls == []
    assert app.unmount_calls == []


def test_input_error_does_not_consume(monkeypatch: pytest.MonkeyPatch) -> None:
    bar, origin = _selected_pane_origin()
    app = _FakeApp()

    def fail_render(_prompt: str, _values: dict[str, str]) -> str:
        raise PromptInputError("broken default")

    monkeypatch.setattr(
        "sase.agent.prompt_inputs.render_prompt_with_inputs",
        fail_render,
    )

    app._finish_agent_launch(
        OPTIONAL_PROMPT,
        keep_bar=True,
        submission_origin=origin,
    )

    assert app.launch_tasks == []
    assert bar.consume_calls == []
