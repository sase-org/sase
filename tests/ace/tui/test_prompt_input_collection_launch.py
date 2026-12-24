"""Launch-wiring tests for prompt input collection (sase-4r.5, sase-9q.5).

Pins the contract that ``_finish_agent_launch`` gates on everything the prompt
needs collected: raw ``<placeholder>`` tags written in the body plus declared
frontmatter ``input:`` arguments. Either kind opens the Prompt Inputs panel (and
launches nothing until the user confirms), optional-only declared inputs
substitute their defaults without a panel, and a prompt with nothing to collect
launches unchanged. The collected values are substituted into every segment
before ``_submit_launch_proc`` records the resolved prompt.

This module covers declared inputs and the prompt context a stopped launch
leaves behind. The ``_placeholders`` module covers raw tags, and the ``_origins``
module covers prompts submitted from a prompt bar's panes.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from sase.ace.tui._app_action_availability import check_app_action
from sase.ace.tui.actions._event_base import EventHandlersBase
from sase.ace.tui.modals.input_collection_modal import InputCollectionModal
from sase.ace.tui.widgets.prompt_input_bar import PromptInputBar
from sase.agent.prompt_inputs import PromptInputError
from sase.agent.prompt_placeholder_inputs import PromptInputsResult, PromptInputValues

from tests.ace.tui._agent_launch_helpers import _FakeApp
from tests.ace.tui._prompt_input_collection_launch_helpers import (
    OPTIONAL_PROMPT,
    REQUIRED_PROMPT,
    record_placeholder_texts_fixture,  # noqa: F401 (registers the autouse fixture)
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

    app._finish_agent_launch(OPTIONAL_PROMPT)

    assert app.pushed_screens == []  # all defaulted -> no modal
    assert len(app.launch_tasks) == 1
    assert app.launch_tasks[0]["prompt"] == "run=False"


def test_required_input_opens_modal_then_launches_substituted() -> None:
    app = _FakeApp()

    app._finish_agent_launch(REQUIRED_PROMPT)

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

    app._finish_agent_launch(REQUIRED_PROMPT)
    _screen, callback = app.pushed_screens[0]
    callback(None)  # user cancelled the modal

    assert app.launch_tasks == []
    assert ("Input collection cancelled", None) in app.notifications


def test_required_input_modal_cancel_releases_barless_context() -> None:
    app = _PromptActivityApp(bar_mounted=False)

    app._finish_agent_launch(REQUIRED_PROMPT)
    _screen, callback = app.pushed_screens[0]
    callback(None)

    assert app.launch_tasks == []
    assert app._prompt_context is None
    assert _repeat_action_available(app)


def test_required_input_modal_cancel_preserves_mounted_bar_context() -> None:
    app = _PromptActivityApp(bar_mounted=True)

    app._finish_agent_launch(REQUIRED_PROMPT)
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

    app._finish_agent_launch(OPTIONAL_PROMPT)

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
