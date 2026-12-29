"""Configured projects this machine has not registered, in the Projects tab."""

from __future__ import annotations

import subprocess
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from textual.widgets import Input, OptionList, Static

from sase import workspace_provider
from sase.ace.testing.wait import wait_for
from sase.ace.tui.modals.new_project_configure import NewProjectConfigure
from sase.ace.tui.modals.new_project_modal import NewProjectModal
from sase.ace.tui.modals.new_project_review import NewProjectReview
from sase.ace.tui.modals.project_inventory_counts import ProjectCountsLoadResult
from sase.ace.tui.modals.projects_pane import ProjectsPane
from sase.config import core
from sase.core.project_lifecycle_wire import ProjectRecordWire
from sase.main import project_handler_add as add
from sase.main.parser import create_parser
from sase.project_onboarding import configured

from .project_management_modal_test_helpers import (
    ProjectsPaneTestApp,
    make_project_record,
)

_CONFIG = """\
projects:
  fleet:
    repo: gh:bbugyi200/code
    aliases: [tailnet]
  beta: gh:bbugyi200/other
  broken: {aliases: [nope]}
"""
_KEY = "gh_bbugyi200__code"


@pytest.fixture
def records(monkeypatch: pytest.MonkeyPatch) -> list[ProjectRecordWire]:
    rows = [make_project_record("beta", state="disabled"), make_project_record("alpha")]
    base = "sase.ace.tui.modals.projects_pane"
    monkeypatch.setattr(f"{base}.list_project_records", lambda *_a, **_k: list(rows))
    monkeypatch.setattr(
        f"{base}.collect_project_inventory_counts",
        lambda *_: ProjectCountsLoadResult({}),
    )
    monkeypatch.setattr(f"{base}.resolve_current_project", lambda **_: None)
    return rows


@pytest.fixture
def config(
    records: list[ProjectRecordWire], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Path:
    directory = tmp_path / "config"
    directory.mkdir()
    monkeypatch.setattr(core, "CONFIG_DIR", directory)
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "sase-home"))
    core.clear_config_cache()
    path = directory / "sase.yml"
    path.write_text(_CONFIG)
    return path


def _registered_fleet(checkout: Path) -> ProjectRecordWire:
    """Return the record a finished add leaves, with a matching real origin."""
    subprocess.run(["git", "init", "-q", str(checkout)], check=True)
    origin = "https://github.com/bbugyi200/code.git"
    subprocess.run(
        ["git", "-C", str(checkout), "remote", "add", "origin", origin], check=True
    )
    record = make_project_record(_KEY, display_name="fleet", aliases=["tailnet"])
    return replace(record, workspace_dir=str(checkout))


def _names(pane: ProjectsPane) -> list[str]:
    options = pane.query_one("#projects-list", OptionList)
    return [str(options.get_option_at_index(i).id) for i in range(options.option_count)]


async def _open(pilot: Any) -> ProjectsPane:
    pane = pilot.app.query_one("#projects", ProjectsPane)
    await wait_for(pilot, lambda: "+fleet" in _names(pane))
    return pane


def _select(pane: ProjectsPane, identity: str) -> None:
    pane._refresh_options(preferred_project=identity)
    assert pane._selected_project_name() == identity


def _detail(pane: ProjectsPane) -> str:
    return str(pane.query_one("#projects-detail", Static).render())


async def test_rows_summary_filter_and_details(config: Path) -> None:
    async with ProjectsPaneTestApp().run_test(size=(140, 40)) as pilot:
        pane = await _open(pilot)
        assert _names(pane) == ["alpha", "beta", "+fleet", "+beta", "+broken"]
        assert "not set up:1" in pane._summary_text().plain
        options = pane.query_one("#projects-list", OptionList)
        assert str(options.get_option_at_index(2).prompt).split() == [
            *("fleet", "gh", "◌", "not", "set", "up", "-", "-", "-", "-")
        ]

        _select(pane, "+fleet")
        for text in (
            "+fleet",
            "gh:bbugyi200/code",
            "tailnet",
            "sase.yml",
            "The first +fleet launch sets it up. Enter sets it up now.",
        ):
            assert text in _detail(pane)
        _select(pane, "+beta")
        assert "✗ conflict" in _detail(pane) and "Fix: " in _detail(pane)
        _select(pane, "+broken")
        assert "✗ invalid" in _detail(pane) and "repo is required" in _detail(pane)

        filter_input = pane.query_one("#projects-filter", Input)
        for text, expected in (
            ("FLEET", ["+fleet"]),
            ("tailnet", ["+fleet"]),
            ("bbugyi200/other", ["+beta"]),
            ("not set up", ["empty"]),
        ):
            filter_input.value = text
            await wait_for(pilot, lambda want=expected: _names(pane) == want)


async def test_config_is_read_off_the_event_loop(
    config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    threads: list[int] = []
    load = configured.load_configured_projects

    def spy(*args: Any, **kwargs: Any) -> Any:
        threads.append(threading.get_ident())
        return load(*args, **kwargs)

    monkeypatch.setattr(configured, "load_configured_projects", spy)
    async with ProjectsPaneTestApp().run_test() as pilot:
        await _open(pilot)
    assert threads and threading.get_ident() not in threads


async def test_record_actions_are_unavailable(config: Path) -> None:
    async with ProjectsPaneTestApp().run_test(size=(200, 40)) as pilot:
        pane = await _open(pilot)
        _select(pane, "+fleet")
        for key in ("a", "d", "A", "e", "i", "c", "m", "r", "w", "ctrl+d"):
            pane._set_status("")
            await pilot.press(key)
            assert "+fleet is not set up here" in pane._status_message, key
            assert len(pilot.app.screen_stack) == 1
        assert not pane._marked_projects and pane._active_subtab == "projects"

        hints = pane._hints_text()
        assert "set up" in hints and "R reload" in hints and "init all" in hints
        for text in ("disable", "aliases", "edit", "mark", "current", "delete"):
            assert text not in hints
        await pilot.press("j")
        assert "set up" not in pane._hints_text()
        await pilot.press("enter")
        await pilot.pause()
        assert len(pilot.app.screen_stack) == 1
        assert "cannot be set up" in pane._status_message

        # A marked set supplies the records, so the cursor row does not matter.
        pane._marked_projects = {"alpha"}
        _select(pane, "+fleet")
        assert [r.project_name for r in pane._target_records()] == ["alpha"]
        assert "marked:1" in pane._hints_text()


async def test_reload_rereads_config_and_keeps_rows_on_error(
    config: Path, records: list[ProjectRecordWire]
) -> None:
    async with ProjectsPaneTestApp().run_test(size=(140, 40)) as pilot:
        pane = await _open(pilot)
        _select(pane, "+fleet")
        config.write_text("projects: {fleet: gh:bbugyi200/code, next: git:next}\n")
        await pilot.press("R")
        await wait_for(pilot, lambda: _names(pane)[-2:] == ["+fleet", "+next"])
        assert pane._selected_project_name() == "+fleet"

        config.write_text("projects: [bad\n")
        await pilot.press("R")
        await wait_for(pilot, lambda: "config: " in pane._summary_text().plain)
        assert "+next" in _names(pane)

        # Another process registered it: the selection follows the new record.
        records.append(make_project_record(_KEY, display_name="fleet"))
        await pilot.press("R")
        assert "+fleet" not in _names(pane)
        assert pane._selected_project_name() == _KEY


async def test_no_configured_projects_changes_nothing(config: Path) -> None:
    config.write_text("{}\n")
    async with ProjectsPaneTestApp().run_test() as pilot:
        pane = pilot.app.query_one("#projects", ProjectsPane)
        worker = pane._configured_worker
        await wait_for(pilot, lambda: worker is not None and worker.is_finished)
        await pilot.pause()
        assert _names(pane) == ["alpha", "beta"]
        assert "not set up" not in pane._summary_text().plain


@pytest.fixture
def review_documents(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Show each submitted plan as its own check result, fully offline."""
    documents: list[dict[str, Any]] = []

    def start_check(self: NewProjectReview, document: dict[str, Any], **_: Any) -> None:
        documents.append(document)
        self.show_document(document)

    monkeypatch.setattr(NewProjectReview, "start_check", start_check)
    monkeypatch.setattr(workspace_provider, "probe_repo", lambda *_: None)
    monkeypatch.setattr(
        workspace_provider,
        "describe_repo_creation",
        lambda *_: pytest.fail("configured setup must not discover creation"),
    )
    return documents


async def test_enter_opens_review_then_success_selects_the_record(
    config: Path,
    records: list[ProjectRecordWire],
    review_documents: list[dict[str, Any]],
    tmp_path: Path,
) -> None:
    async with ProjectsPaneTestApp().run_test(size=(140, 40)) as pilot:
        pane = await _open(pilot)
        _select(pane, "+fleet")
        await pilot.press("enter")
        await wait_for(pilot, lambda: bool(review_documents))
        modal = pilot.app.screen
        assert isinstance(modal, NewProjectModal)
        assert modal._state.stage == "review"
        document = review_documents[0]
        assert document["project"]["name"] == "fleet"
        assert document["project"]["aliases"] == ["tailnet"]
        assert document["target"]["identity_key"] == "github.com/bbugyi200/code"

        # The reviewed command reproduces the same configured target in the CLI.
        argv = [a for a in document["apply_argv"][1:] if a not in ("--yes", "--json")]
        request = add._request_from_args(create_parser(only="project").parse_args(argv))
        assert request["target"]["configured"] is True
        assert request["requested"]["name"] == "fleet"
        assert request["requested"]["aliases"] == ["tailnet"]

        # Back reaches Configure with a live preview; leaving it closes the wizard.
        await pilot.press("escape")
        assert modal._state.stage == "configure"
        name = modal.query_one("#new-project-configure-name", Input)
        assert name.value == "fleet"
        name.value = "renamed"
        await wait_for(
            pilot,
            lambda: (
                modal._local_plan_draft is not None
                and modal._local_plan_draft.name == "renamed"
            ),
        )
        modal.query_one(NewProjectConfigure).focus()
        modal._leave_configure()
        await wait_for(pilot, lambda: len(pilot.app.screen_stack) == 1)
        assert pane._selected_project_name() == "+fleet"

        await pilot.press("enter")
        await wait_for(pilot, lambda: len(review_documents) == 2)
        records.append(_registered_fleet(tmp_path / "checkout"))
        modal = pilot.app.screen
        assert isinstance(modal, NewProjectModal)
        modal._ready_key = _KEY
        modal._dismiss_ready("added")
        await wait_for(pilot, lambda: len(pilot.app.screen_stack) == 1)
        worker = pane._configured_worker
        await wait_for(pilot, lambda: worker is not None and worker.is_finished)
        await pilot.pause()
        assert pane._selected_project_name() == _KEY
        assert "+fleet" not in _names(pane)


async def test_entry_removed_before_enter_reports_and_closes(
    config: Path, review_documents: list[dict[str, Any]]
) -> None:
    async with ProjectsPaneTestApp().run_test(size=(140, 40)) as pilot:
        pane = await _open(pilot)
        _select(pane, "+fleet")
        config.write_text("projects: {}\n")
        await pilot.press("enter")
        modal = pilot.app.screen
        assert isinstance(modal, NewProjectModal)
        state = modal.query_one("#new-project-review-state", Static)
        await wait_for(pilot, lambda: "no longer in" in str(state.render()))
        await pilot.press("escape")
        await wait_for(pilot, lambda: len(pilot.app.screen_stack) == 1)
        assert not review_documents
