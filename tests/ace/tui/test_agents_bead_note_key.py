"""Add note from an Agents-tab row, in the running app."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from textual.widgets import TextArea

from sase.ace.testing import AcePage
from sase.ace.tui.commands import build_command_catalog, is_command_available
from sase.ace.tui.commands.context import extract_command_context
from sase.ace.tui.modals.bead_note_modal import BeadNoteModal
from sase.ace.tui.models._agent_loader_normalization import normalize_loaded_agents
from sase.ace.tui.models.agent import Agent
from sase.ace.tui.widgets import KeybindingFooter
from sase.ace.tui.widgets.artifacts.beads_pane import ArtifactsBeadsPane
from sase.bead.changes.interrupt import InterruptChoice
from sase.bead.project import BEADS_DIRNAME_ROOT, BeadProject
from tests.ace.tui._agent_archive_actions_helpers import make_owner, open_archive
from tests.ace.tui._artifacts_beads_helpers import snapshot
from tests.ace.tui._held_bead_note import HeldAuthoring
from tests.ace.tui._leader_keymap_helpers import FakeApp
from tests.ace.tui.visual._ace_png_snapshot_helpers import (
    patch_startup_loaders,
    wait_for_startup,
)
from tests.ace.tui.widgets._agent_display_helpers import make_agent
from tests.test_bead.bead_changes_test_helpers import (
    BeadChangesWorld,
    make_bead_changes_world,
)

_COMMAND = "leader.add_bead_note"


@pytest.fixture
def world(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> BeadChangesWorld:
    made = make_bead_changes_world(tmp_path, monkeypatch, capsys)
    made.as_person()
    monkeypatch.setattr(
        "sase.bead.workspace.resolve_primary_workspace_for_project",
        lambda _project: made.person_store,
    )
    monkeypatch.setattr(
        "sase.bead.changes.interrupt.interrupt_choice",
        lambda _issue: InterruptChoice("mon-1", "Stop `just check` now"),
    )
    return made


def _row(name: str, minute: int, bead_id: str | None = None, **fields: Any) -> Agent:
    return make_agent(
        **{
            "cl_name": name,
            "agent_name": name,
            "project_file": "/p/alpha/alpha.sase",
            "start_time": datetime(2026, 12, 23, 12, minute),
            "raw_suffix": f"2026122312{minute:02}00",
            "bead_id": bead_id,
            **fields,
        }
    )


def _page(monkeypatch: pytest.MonkeyPatch, *agents: Agent) -> AcePage:
    patch_startup_loaders(monkeypatch, agents=list(agents))
    return AcePage(initial_tab="agents")


async def _start(page: AcePage, selected: str) -> None:
    await wait_for_startup(page)
    await _select(page, selected)


async def _select(page: AcePage, name: str) -> None:
    app = page.app
    app.current_idx = next(
        index for index, row in enumerate(app._agents) if row.agent_name == name
    )
    await page.pause()
    assert app._get_selected_agent().agent_name == name


async def _dialog(page: AcePage) -> BeadNoteModal:
    await page.expect_modal("BeadNoteModal")
    modal = page.app.screen
    assert isinstance(modal, BeadNoteModal)
    return modal


def _text(modal: BeadNoteModal) -> str:
    return modal.query_one("#bead-note-text", TextArea).text


def _footer(page: AcePage) -> list[tuple[str, str]]:
    layout = page.app.query_one("#keybinding-footer", KeybindingFooter)
    return (layout._last_layout_inputs or ([], None))[0]


def _in_palette(page: AcePage, command: str = _COMMAND) -> bool:
    spec = next(
        spec
        for spec in build_command_catalog(page.app._keymap_registry)
        if spec.id == command
    )
    return is_command_available(spec, extract_command_context(page.app))


async def test_the_key_saves_a_note_on_the_selected_rows_bead(
    world: BeadChangesWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with _page(
        monkeypatch, _row("worker", 1, world.bead_id), _row("other", 2, "alpha-404")
    ) as page:
        # Nothing here may depend on the Beads pane.
        await page.app.query("#artifacts-beads-pane").remove()
        await _start(page, "worker")
        notify = Mock()
        monkeypatch.setattr(page.app, "notify", notify)
        refresh = Mock(wraps=page.app._refresh_agents_display)
        monkeypatch.setattr(page.app, "_refresh_agents_display", refresh)

        await page.press("comma", "n")
        assert (await _dialog(page)).bead_id == world.bead_id
        await page.press("H", "i", "ctrl+s")
        await page.expect_modal(None)
        await page.wait_for(lambda _state: notify.call_count == 1)
        assert refresh.call_args.kwargs == {"list_changed": False, "defer_detail": True}

        # This time the person moves on before the note is saved.
        held = HeldAuthoring(monkeypatch, hold="Yo")
        await page.press("comma", "n")
        await _dialog(page)
        refresh.reset_mock()
        await page.press("Y", "o", "ctrl+s")
        await _select(page, "other")
        held.release.set()
        await page.wait_for(lambda _state: notify.call_count == 2)
        assert not any(call.kwargs for call in refresh.call_args_list)

    assert _notes(world) == ["Hi", "Yo"]


async def test_repeating_the_key_starts_blank_for_the_row_selected_now(
    world: BeadChangesWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with _page(
        monkeypatch, _row("worker", 1, world.bead_id), _row("other", 2, "alpha-404")
    ) as page:
        await _start(page, "worker")
        await page.press("comma", "n")
        first = await _dialog(page)
        await page.wait_for(
            lambda _state: first.query_one("#bead-note-interrupt").display
        )
        await page.press("H", "i", "ctrl+r", "escape")
        await page.expect_modal(None)
        await _select(page, "other")

        await page.press("comma", "comma")
        again = await _dialog(page)
        assert again is not first
        assert (again.bead_id, _text(again)) == ("alpha-404", "")
        assert again.interrupt_requested is None


async def test_the_key_does_nothing_while_a_prompt_has_the_focus(
    world: BeadChangesWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with _page(monkeypatch, _row("worker", 1, world.bead_id)) as page:
        await _start(page, "worker")
        page.app._show_prompt_input_bar_for_home()
        await page.wait_for(lambda _state: isinstance(page.app.focused, TextArea))
        await page.press("comma", "n")

        assert len(page.app.screen_stack) == 1
        assert page.app.focused.text.endswith(",n")


async def test_the_hint_the_palette_and_the_toast_follow_the_row(
    world: BeadChangesWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with _page(
        monkeypatch,
        _row("worker", 1, world.bead_id),
        _row("idle", 2),
        _row("away", 3, world.bead_id, fleet_origin_alias="apollo"),
    ) as page:
        await _start(page, "worker")
        assert ("n", "bead note") not in _footer(page)
        await page.press("comma")
        assert ("n", "bead note") in _footer(page)
        # A background refresh redraws the footer while the key is awaited.
        page.app._refresh_agent_footer_bindings_only()
        assert ("n", "bead note") in _footer(page)
        await page.press("escape")
        assert _in_palette(page)

        notify = Mock()
        monkeypatch.setattr(page.app, "notify", notify)
        for name, reason in (
            ("idle", "idle follows no bead."),
            ("away", 'away is on apollo. To add a note, run `sase bead note <bead> "'),
        ):
            await _select(page, name)
            await page.press("comma")
            assert ("n", "bead note") not in _footer(page)
            await page.press("n")
            assert notify.call_args.args[0].startswith(reason)
            assert notify.call_args.kwargs == {"severity": "warning", "markup": False}
            assert not _in_palette(page)

        await _select(page, "worker")
        monkeypatch.setattr(page.app, "_current_group_key", ("alpha",))
        assert not _in_palette(page)
        await page.press("comma", "n")
        assert notify.call_args.args[0] == "Select an agent first."
        assert len(page.app.screen_stack) == 1


@pytest.mark.parametrize("stranger_first", [False, True])
@pytest.mark.parametrize("bead_on", ["turn", "monitor"])
async def test_agents_that_started_together_never_get_each_others_notes(
    monkeypatch: pytest.MonkeyPatch, bead_on: str, stranger_first: bool
) -> None:
    def turn(name: str, minute: int, **fields: Any) -> Agent:
        bead = "alpha-1" if name.endswith(bead_on) else None
        return _row(name, minute, bead, agent_session="worker", **fields)

    root = turn("worker", 0, agent_session_role="root")
    first = turn("worker--turn", 1, parent_timestamp=root.raw_suffix)
    monitor = turn(
        "worker--monitor",
        2,
        agent_session_role="monitor",
        monitor_id="mon-1",
        monitor_state="running",
        parent_timestamp=first.raw_suffix,
    )
    stranger = _row(
        "stranger",
        1,
        "beta-42" if bead_on == "turn" else None,
        agent_session="stranger",
        project_file="/p/beta/beta.sase",
    )
    ours = [root, first, monitor]
    rows = [stranger, *ours] if stranger_first else [*ours, stranger]
    loaded = normalize_loaded_agents(rows, [], is_process_running=lambda _pid: True)
    opened = Mock()
    monkeypatch.setattr("sase.ace.tui.actions.bead_note_flow.open_bead_note", opened)

    async with _page(monkeypatch, *loaded) as page:
        await wait_for_startup(page)
        for row in rows:
            page.app._fold_manager.expand(row.raw_suffix)
        page.app._refilter_agents()
        notify = Mock()
        monkeypatch.setattr(page.app, "notify", notify)

        for name in ("worker", "worker--turn", "worker--monitor"):
            await _select(page, name)
            assert _in_palette(page)
            await page.press("comma", "n")
            assert opened.call_args.args == (page.app, "alpha", "alpha-1")
        assert opened.call_count == 3

        await _select(page, "stranger")
        await page.press("comma", "n")
        if bead_on == "turn":
            assert opened.call_args.args == (page.app, "beta", "beta-42")
            return
        # The refusal opens no dialog, so nothing can be saved or stopped.
        assert opened.call_count == 3
        assert notify.call_args.args[0] == "stranger follows no bead."
        assert not _in_palette(page)


@pytest.mark.parametrize(
    ("local", "machines", "offered"),
    [
        (True, ["apollo"], True),
        (True, ["apollo", "mac"], True),
        (False, ["apollo"], False),
        (False, ["apollo", "mac"], False),
    ],
)
async def test_a_clan_with_an_agent_here_offers_the_note_everywhere(
    world: BeadChangesWorld,
    monkeypatch: pytest.MonkeyPatch,
    local: bool,
    machines: list[str],
    offered: bool,
) -> None:
    def member(name: str, minute: int, bead: str, **fields: Any) -> Agent:
        clan = {"agent_clan": "crew", "agent_clan_generation": "g"}
        return _row(f"crew.{name}", minute, bead, **clan, **fields)

    rows = [
        member(machine, minute, "alpha-9", fleet_origin_alias=machine)
        for minute, machine in enumerate(machines)
    ]
    if local:
        rows.append(member("here", 9, world.bead_id))

    async with _page(monkeypatch, *rows) as page:
        await wait_for_startup(page)
        [page.app.current_idx] = [
            index for index, row in enumerate(page.app._agents) if row.is_clan_container
        ]
        await page.pause()
        notify = Mock()
        monkeypatch.setattr(page.app, "notify", notify)

        assert _in_palette(page) is offered
        await page.press("comma")
        assert (("n", "bead note") in _footer(page)) is offered
        await page.press("n")
        if offered:
            assert (await _dialog(page)).bead_id == world.bead_id
        else:
            assert notify.call_args.args[0].startswith("crew is on ")
            assert len(page.app.screen_stack) == 1


@pytest.mark.parametrize("beads", [True, False], ids=["a_bead", "no_beads"])
async def test_the_beads_pane_offers_the_note_only_for_a_selected_bead(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, beads: bool
) -> None:
    value = snapshot(tmp_path, project=None)
    if not beads:
        value = replace(value, tasks=(), epics=(), phases_by_epic={})
    monkeypatch.setattr(
        "sase.ace.tui.widgets.artifacts.beads_pane.load_beads_snapshot",
        lambda _project, **_kwargs: value,
    )
    opened = Mock()
    monkeypatch.setattr("sase.ace.tui.actions.bead_note_flow.open_bead_note", opened)

    async with AcePage(initial_tab="patches") as page:
        assert not _in_palette(page)
        await page.press(page.artifacts_digit("beads"))
        pane = page.query_one_widget("#artifacts-beads-pane", ArtifactsBeadsPane)
        await page.wait_for(lambda _state: pane.snapshot is value)
        if beads:
            assert pane.select_entry_target(pane.entry_targets()[0])

        assert _in_palette(page) is beads
        assert _in_palette(page, "app.beads_add_note")
        await page.press("comma", "n")
        await page.press("N")
        assert opened.call_count == (2 if beads else 0)

        page.app.current_tab = "services"
        await page.pause()
        assert not _in_palette(page)


@pytest.mark.parametrize(
    ("tab", "pane", "opens"),
    [
        ("artifacts", "beads", True),
        ("artifacts", "patches", False),
        ("services", "beads", False),
    ],
)
def test_the_key_repeats_the_beads_panes_own_key_and_nothing_elsewhere(
    tab: str, pane: str, opens: bool
) -> None:
    app = FakeApp(current_tab=tab)
    app.current_artifacts_pane_key = pane
    app.action_beads_add_note = Mock()

    assert app._handle_leader_key("n") is True

    assert app.action_beads_add_note.called is opens
    assert app.refresh_count == 1


def test_an_archived_row_is_read_only() -> None:
    from sase.ace.tui.actions.agents._bead_note import (
        add_note_to_selected_row,
        can_add_bead_note,
    )

    owner = make_owner(inbox_agent=_row("worker", 1, "alpha-1"))
    owner._agents_with_children = [owner._inbox_agent]
    assert can_add_bead_note(owner)

    open_archive(owner)
    assert not can_add_bead_note(owner)
    add_note_to_selected_row(owner)
    assert owner.notices[0][0].startswith(",n acts on inbox agents")


def _notes(world: BeadChangesWorld) -> list[str]:
    with BeadProject(world.person_store, beads_dirname=BEADS_DIRNAME_ROOT) as store:
        return [note.text for note in store.show(world.bead_id).notes]
