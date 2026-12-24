"""Launch-wiring tests for collecting raw ``<placeholder>`` tags.

Covers the Prompt Inputs panel a raw tag opens before anything launches, the
substitution and learning that confirming performs, the tags that stay literal,
and the ``ace.prompt_inputs.collect_raw_placeholders`` switch.
"""

from __future__ import annotations

import pytest

import sase.agent.prompt_placeholder_inputs as plan_module
from sase.ace.tui.modals.input_collection_modal import InputCollectionModal
from sase.agent.prompt_placeholder_inputs import PromptInputsResult, PromptInputValues

from tests.ace.tui._agent_launch_helpers import _FakeApp
from tests.ace.tui._prompt_input_collection_launch_helpers import (
    REQUIRED_PROMPT,
    record_placeholder_texts_fixture,  # noqa: F401 (registers the autouse fixture)
)


def _disable_collection(monkeypatch: pytest.MonkeyPatch) -> None:
    """Turn off ``ace.prompt_inputs.collect_raw_placeholders``."""
    monkeypatch.setattr(
        plan_module,
        "load_merged_config",
        lambda: {"ace": {"prompt_inputs": {"collect_raw_placeholders": False}}},
    )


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

    app._finish_agent_launch(REQUIRED_PROMPT)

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
