"""Launch-wiring tests for prompt input collection (sase-4r.5, sase-9q.5).

Pins the contract that ``_finish_agent_launch`` gates on everything the prompt
needs collected: raw ``<placeholder>`` tags written in the body plus declared
frontmatter ``input:`` arguments. Either kind opens the Prompt Inputs panel (and
launches nothing until the user confirms), optional-only declared inputs
substitute their defaults without a panel, and a prompt with nothing to collect
launches unchanged. The collected values are substituted into every segment
before ``_submit_launch_proc`` records the resolved prompt.
"""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any, cast

import pytest

import sase.agent.prompt_placeholder_inputs as plan_module
import sase.history.prompt_placeholders as placeholder_store
from sase.ace.tui._app_action_availability import check_app_action
from sase.ace.tui.actions._event_base import EventHandlersBase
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

_REQUIRED_PROMPT = "---\ninput:\n  service: word\n---\nRefactor {{ service }}"
_OPTIONAL_PROMPT = "---\ninput:\n  dry_run:\n    type: bool\n    default: false\n---\nrun={{ dry_run }}"


@pytest.fixture(autouse=True)
def recorded_placeholder_texts(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[list[str]]:
    """Capture common-placeholder recording instead of touching ``~/.sase``."""
    recorded: list[str] = []
    monkeypatch.setattr(
        placeholder_store, "record_prompt_placeholders", recorded.append
    )
    yield recorded


def _disable_collection(monkeypatch: pytest.MonkeyPatch) -> None:
    """Turn off ``ace.prompt_inputs.collect_raw_placeholders``."""
    monkeypatch.setattr(
        plan_module,
        "load_merged_config",
        lambda: {"ace": {"prompt_inputs": {"collect_raw_placeholders": False}}},
    )


class _PromptActivityApp(EventHandlersBase, _FakeApp):
    """Launch harness that can model mounted and bar-less prompt contexts."""

    def __init__(self, *, bar_mounted: bool) -> None:
        _FakeApp.__init__(self)
        self._bar_mounted = bar_mounted
        # Phase ``tick-compare-skip``: ``_prompt_input_active`` reads the
        # explicit ``_active_prompt_bar`` reference, not the DOM query, so
        # the harness publishes it alongside the stubbed query the
        # context-preservation fallback still consults.
        self._active_prompt_bar = cast(
            "PromptInputBar | None",
            SimpleNamespace(is_mounted=True) if bar_mounted else None,
        )
        self._screen_stack = [object()]
        self.current_tab = "agents"
        self.screen = object()
        self._prompt_editor_suspended = False

    def query(self, selector: Any) -> list[object]:
        if selector is PromptInputBar and self._bar_mounted:
            return [object()]
        return []


def _repeat_action_available(app: _PromptActivityApp) -> bool:
    return (
        check_app_action(app, "start_agent_from_patch", (), lambda *_args: True)
        is not False
    )


def test_prompt_without_inputs_launches_directly() -> None:
    app = _FakeApp()

    app._finish_agent_launch("plain prompt")

    assert app.pushed_screens == []  # no modal
    assert len(app.launch_tasks) == 1
    assert app.launch_tasks[0]["prompt"] == "plain prompt"


def test_optional_only_prompt_substitutes_defaults_without_modal() -> None:
    app = _FakeApp()

    app._finish_agent_launch(_OPTIONAL_PROMPT)

    assert app.pushed_screens == []  # all defaulted -> no modal
    assert len(app.launch_tasks) == 1
    assert app.launch_tasks[0]["prompt"] == "run=False"


def test_required_input_opens_modal_then_launches_substituted() -> None:
    app = _FakeApp()

    app._finish_agent_launch(_REQUIRED_PROMPT)

    # The modal is shown and nothing launches until the user confirms.
    assert len(app.pushed_screens) == 1
    screen, callback = app.pushed_screens[0]
    assert isinstance(screen, InputCollectionModal)
    assert app.launch_tasks == []

    # Confirming with values renders them into the segment and launches.
    callback(
        PromptInputsResult(
            "launch",
            PromptInputValues(
                placeholders={},
                declared={"service": "billing"},
            ),
        )
    )
    assert len(app.launch_tasks) == 1
    assert app.launch_tasks[0]["prompt"] == "Refactor billing"


def test_required_input_modal_cancel_launches_nothing() -> None:
    app = _FakeApp()

    app._finish_agent_launch(_REQUIRED_PROMPT)
    _screen, callback = app.pushed_screens[0]
    callback(None)  # user cancelled the modal

    assert app.launch_tasks == []
    assert ("Input collection cancelled", None) in app.notifications


def test_required_input_modal_cancel_releases_barless_context() -> None:
    app = _PromptActivityApp(bar_mounted=False)

    app._finish_agent_launch(_REQUIRED_PROMPT)
    _screen, callback = app.pushed_screens[0]
    callback(None)

    assert app.launch_tasks == []
    assert app._prompt_context is None
    assert _repeat_action_available(app)


def test_required_input_modal_cancel_preserves_mounted_bar_context() -> None:
    app = _PromptActivityApp(bar_mounted=True)

    app._finish_agent_launch(_REQUIRED_PROMPT)
    _screen, callback = app.pushed_screens[0]
    callback(None)

    assert app.launch_tasks == []
    assert app._prompt_context is not None
    assert not _repeat_action_available(app)


def test_optional_input_error_releases_barless_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _PromptActivityApp(bar_mounted=False)

    def fail_render(_prompt: str, _values: dict[str, str]) -> str:
        raise PromptInputError("broken default")

    monkeypatch.setattr(
        "sase.agent.prompt_inputs.render_prompt_with_inputs",
        fail_render,
    )

    app._finish_agent_launch(_OPTIONAL_PROMPT)

    assert app.launch_tasks == []
    assert app._prompt_context is None
    assert _repeat_action_available(app)


def test_invalid_collected_value_does_not_launch() -> None:
    app = _FakeApp()

    prompt = "---\ninput:\n  retries: int\n---\n{{ retries }}"
    app._finish_agent_launch(prompt)
    _screen, callback = app.pushed_screens[0]
    callback(
        PromptInputsResult(
            "launch",
            PromptInputValues(
                placeholders={},
                declared={"retries": "three"},
            ),
        )
    )  # fails int validation in render

    assert app.launch_tasks == []
    assert any(sev == "error" for _msg, sev in app.notifications)


def test_invalid_collected_value_releases_barless_context() -> None:
    app = _PromptActivityApp(bar_mounted=False)

    prompt = "---\ninput:\n  retries: int\n---\n{{ retries }}"
    app._finish_agent_launch(prompt)
    _screen, callback = app.pushed_screens[0]
    callback(
        PromptInputsResult(
            "launch",
            PromptInputValues(
                placeholders={},
                declared={"retries": "three"},
            ),
        )
    )

    assert app.launch_tasks == []
    assert app._prompt_context is None
    assert _repeat_action_available(app)


def test_invalid_collected_value_preserves_mounted_bar_context() -> None:
    app = _PromptActivityApp(bar_mounted=True)

    prompt = "---\ninput:\n  retries: int\n---\n{{ retries }}"
    app._finish_agent_launch(prompt)
    _screen, callback = app.pushed_screens[0]
    callback(
        PromptInputsResult(
            "launch",
            PromptInputValues(
                placeholders={},
                declared={"retries": "three"},
            ),
        )
    )

    assert app.launch_tasks == []
    assert app._prompt_context is not None
    assert not _repeat_action_available(app)


def test_raw_placeholder_opens_panel_then_launches_substituted(
    recorded_placeholder_texts: list[str],
) -> None:
    app = _FakeApp()

    app._finish_agent_launch("Refactor <the plan> and report back")

    assert len(app.pushed_screens) == 1
    screen, callback = app.pushed_screens[0]
    assert isinstance(screen, InputCollectionModal)
    assert screen._allow_apply is False
    assert app.launch_tasks == []
    assert recorded_placeholder_texts == []  # nothing learned until confirm

    callback(
        PromptInputsResult(
            "launch",
            PromptInputValues(placeholders={"the plan": "sase-9q"}, declared={}),
        )
    )
    assert len(app.launch_tasks) == 1
    assert app.launch_tasks[0]["prompt"] == "Refactor sase-9q and report back"
    # D7: the tags are learned from the pre-substitution body.
    assert recorded_placeholder_texts == ["Refactor <the plan> and report back"]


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


def test_raw_placeholder_panel_cancel_leaves_bar_and_launches_nothing(
    recorded_placeholder_texts: list[str],
) -> None:
    app = _FakeApp()

    app._finish_agent_launch("Refactor <the plan>", keep_bar=True)
    _screen, callback = app.pushed_screens[0]
    callback(None)

    assert app.launch_tasks == []
    assert app.unmount_calls == []  # prompt bar stays mounted with the draft
    assert recorded_placeholder_texts == []
    assert ("Input collection cancelled", None) in app.notifications


def test_literal_marked_placeholder_survives_into_the_launched_prompt() -> None:
    app = _FakeApp()

    app._finish_agent_launch("Refactor <the plan> now")
    _screen, callback = app.pushed_screens[0]
    callback(
        PromptInputsResult("launch", PromptInputValues(placeholders={}, declared={}))
    )

    assert app.launch_tasks[0]["prompt"] == "Refactor <the plan> now"


def test_backticked_placeholder_only_prompt_launches_immediately() -> None:
    app = _FakeApp()

    app._finish_agent_launch("keep `<div>` literal")

    assert app.pushed_screens == []
    assert app.launch_tasks[0]["prompt"] == "keep `<div>` literal"


def test_placeholder_and_declared_input_collected_on_one_page() -> None:
    app = _FakeApp()
    prompt = "---\ninput:\n  service: word\n---\nRefactor {{ service }} in <the file>"

    app._finish_agent_launch(prompt)

    screen, callback = app.pushed_screens[0]
    assert isinstance(screen, InputCollectionModal)
    callback(
        PromptInputsResult(
            "launch",
            PromptInputValues(
                placeholders={"the file": "app.py"},
                declared={"service": "billing"},
            ),
        )
    )
    assert app.launch_tasks[0]["prompt"] == "Refactor billing in app.py"


def test_multi_segment_placeholder_is_collected_once_and_applied_to_both() -> None:
    app = _FakeApp()

    app._finish_agent_launch("fix <target>\n---\ntest <target>")

    screen, callback = app.pushed_screens[0]
    assert isinstance(screen, InputCollectionModal)
    callback(
        PromptInputsResult(
            "launch", PromptInputValues(placeholders={"target": "parser"}, declared={})
        )
    )
    assert app.launch_tasks[0]["prompt"] == "fix parser\n---\ntest parser"


def test_collect_raw_placeholders_disabled_launches_without_panel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _disable_collection(monkeypatch)
    app = _FakeApp()

    app._finish_agent_launch("Refactor <the plan> and report back")

    assert app.pushed_screens == []
    assert app.launch_tasks[0]["prompt"] == "Refactor <the plan> and report back"


def test_collect_raw_placeholders_disabled_still_collects_declared_inputs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _disable_collection(monkeypatch)
    app = _FakeApp()

    app._finish_agent_launch(_REQUIRED_PROMPT)

    screen, callback = app.pushed_screens[0]
    assert isinstance(screen, InputCollectionModal)
    assert screen._placeholders == []
    callback(
        PromptInputsResult(
            "launch",
            PromptInputValues(placeholders={}, declared={"service": "billing"}),
        )
    )
    assert app.launch_tasks[0]["prompt"] == "Refactor billing"


def test_apply_result_in_launch_path_is_noop(
    recorded_placeholder_texts: list[str],
) -> None:
    app = _FakeApp()

    app._finish_agent_launch("Refactor <the plan> and report back")
    _screen, callback = app.pushed_screens[0]
    callback(
        PromptInputsResult(
            "apply", PromptInputValues(placeholders={"the plan": "x"}, declared={})
        )
    )

    assert app.launch_tasks == []
    assert recorded_placeholder_texts == []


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
        _OPTIONAL_PROMPT,
        keep_bar=True,
        submission_origin=origin,
    )

    assert app.launch_tasks == []
    assert bar.consume_calls == []
