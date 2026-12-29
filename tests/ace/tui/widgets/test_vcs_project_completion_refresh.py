"""The ``+`` and ``#<workflow>:`` menus while their catalog refreshes."""

from __future__ import annotations

import threading
from collections.abc import Iterator

import pytest

from sase.ace.testing import wait_for
from sase.ace.tui.widgets.prompt_completion import PromptCompletionSettings
from sase.ace.tui.widgets.prompt_text_area import PromptTextArea
from sase.ace.tui.widgets.vcs_project_completion import VCS_PROJECT_COMPLETION_KIND
from sase.ace.tui.widgets.vcs_ref_completion import VCS_REF_COMPLETION_KIND
from sase.macro.vcs_project_completion import VcsProjectEntry

from ._completion_helpers import CompletionTestApp

_WIDGETS = "sase.ace.tui.widgets"


class _App(CompletionTestApp):
    def get_prompt_completion_settings(self) -> PromptCompletionSettings:
        return PromptCompletionSettings(history_word_count=0)


def _entry(name: str) -> VcsProjectEntry:
    return VcsProjectEntry(
        name=name,
        vcs_prefix="gh",
        display_tag=f"#gh:{name}",
        provider_display="GitHub",
        key=name,
        tag=f"+{name}",
    )


class _Catalog:
    """Files on disk, the snapshot in memory, and a refresh the test releases."""

    def __init__(self) -> None:
        self.disk: list[VcsProjectEntry] = [_entry("sase")]
        self.memory: list[VcsProjectEntry] | None = None
        self.gate = threading.Event()
        self.refreshes = 0

    def refresh(self) -> None:
        self.refreshes += 1
        self.gate.wait(10)
        self.memory = list(self.disk)


@pytest.fixture
def catalog(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Catalog]:
    state = _Catalog()
    base = f"{_WIDGETS}._file_completion_base"
    monkeypatch.setattr(f"{base}._warm_vcs_completion_catalogs", state.refresh)
    for module in (base, f"{_WIDGETS}.vcs_project_completion"):
        monkeypatch.setattr(
            f"{module}.peek_vcs_project_completion_entries", lambda: state.memory
        )
    monkeypatch.setattr(
        f"{_WIDGETS}.vcs_ref_completion.peek_vcs_ref_candidates",
        lambda _workflow: state.memory,
    )
    monkeypatch.setattr("sase.workspace_provider.get_workflow_names", lambda: {"gh"})
    yield state
    state.gate.set()


def _names(ta: PromptTextArea) -> list[str]:
    return [row.name or row.display for row in ta._file_completion_candidates]


async def test_a_cold_menu_loads_and_then_lists_projects(catalog: _Catalog) -> None:
    app = _App()
    async with app.run_test() as pilot:
        ta = app.query_one(PromptTextArea)
        await pilot.press("+")
        assert _names(ta) == ["loading projects..."]
        catalog.gate.set()
        await wait_for(pilot, lambda: _names(ta) == ["sase"])
        assert ta._completion_kind == VCS_PROJECT_COMPLETION_KIND
        # The mount and the menu shared one refresh.
        assert catalog.refreshes == 1


async def test_an_open_menu_picks_up_a_new_project(catalog: _Catalog) -> None:
    catalog.memory = [_entry("bob"), _entry("sase")]
    catalog.disk = [_entry("alpha"), _entry("bob"), _entry("sase")]
    app = _App()
    async with app.run_test() as pilot:
        ta = app.query_one(PromptTextArea)
        await pilot.press("+")
        assert _names(ta) == ["bob", "sase"]
        ta._file_completion_index = 1
        catalog.gate.set()
        await wait_for(pilot, lambda: _names(ta) == ["alpha", "bob", "sase"])
        # The highlighted row stays the same project.
        assert _names(ta)[ta._file_completion_index] == "sase"


async def test_a_menu_without_a_match_reopens_once_refreshed(
    catalog: _Catalog,
) -> None:
    catalog.memory = [_entry("sase")]
    catalog.disk = [_entry("fleet"), _entry("sase")]
    app = _App()
    async with app.run_test() as pilot:
        ta = app.query_one(PromptTextArea)
        await pilot.press("+", "f", "l")
        assert not ta._file_completion_active
        catalog.gate.set()
        await wait_for(pilot, lambda: ta._file_completion_active)
        assert _names(ta) == ["fleet"]
        assert ta.text == "+fl"


async def test_a_dismissed_menu_stays_closed(catalog: _Catalog) -> None:
    catalog.memory = [_entry("sase")]
    app = _App()
    async with app.run_test() as pilot:
        ta = app.query_one(PromptTextArea)
        await pilot.press("+")
        ta._clear_file_completion()
        catalog.gate.set()
        await wait_for(pilot, lambda: not ta._vcs_project_catalog_inflight)
        await pilot.pause()
        assert not ta._file_completion_active


async def test_a_miss_after_the_refresh_does_not_loop(catalog: _Catalog) -> None:
    catalog.gate.set()
    app = _App()
    async with app.run_test() as pilot:
        ta = app.query_one(PromptTextArea)
        await wait_for(pilot, lambda: not ta._vcs_project_catalog_inflight)
        await pilot.press("+", "z")
        await wait_for(pilot, lambda: not ta._vcs_project_catalog_inflight)
        await pilot.pause()
        assert not ta._file_completion_active
        assert catalog.refreshes == 2


async def test_the_ref_menu_refreshes_too(catalog: _Catalog) -> None:
    app = _App()
    async with app.run_test() as pilot:
        ta = app.query_one(PromptTextArea)
        await pilot.press(*"#gh:")
        assert not ta._file_completion_active
        catalog.gate.set()
        await wait_for(pilot, lambda: ta._file_completion_active)
        assert ta._completion_kind == VCS_REF_COMPLETION_KIND
        assert _names(ta) == ["sase"]
