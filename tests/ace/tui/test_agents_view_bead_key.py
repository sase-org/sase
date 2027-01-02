"""View bead from an Agents-tab row, in the running app."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from sase.ace.testing import AcePage
from sase.ace.tui.commands import build_command_catalog, is_command_available
from sase.ace.tui.commands.context import extract_command_context
from sase.ace.tui.modals.bead_preview_modal import BeadPreviewModal
from sase.ace.tui.models._agent_tree_fold import agent_fold_key
from sase.ace.tui.models.agent import Agent
from sase.ace.tui.models.agent_archive_reader import ArchiveReaderRuntime
from sase.ace.tui.models.bead_preview import (
    BeadPreview,
    BeadStoreRef,
    BeadStoreToFind,
)
from sase.ace.tui.widgets import KeybindingFooter
from sase.bead.model import Issue
from tests.ace.tui._agent_archive_actions_helpers import make_owner, open_archive
from tests.ace.tui._leader_keymap_helpers import FakeApp
from tests.ace.tui.visual._ace_png_snapshot_helpers import (
    patch_startup_loaders,
    wait_for_startup,
)
from tests.ace.tui.widgets._agent_display_helpers import make_agent

_COMMAND = "leader.view_bead"
_HINT = ("v", "view bead")


def _row(name: str, minute: int, bead_id: str | None = None, **fields: Any) -> Agent:
    return make_agent(
        **{
            "cl_name": name,
            "agent_name": name,
            "project_file": "/p/gh_owner__alpha/gh_owner__alpha.sase",
            "start_time": datetime(2026, 12, 23, 12, minute),
            "raw_suffix": f"2026122312{minute:02}00",
            "bead_id": bead_id,
            **fields,
        }
    )


def _member(name: str, minute: int, bead_id: str | None = None) -> Agent:
    return _row(
        f"crew.{name}", minute, bead_id, agent_clan="crew", agent_clan_generation="g"
    )


@pytest.fixture(autouse=True)
def loads(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """Serve any bead of project alpha, and record what was read from where."""
    made: list[tuple[str, str]] = []

    def load(bead_id: str, store: BeadStoreRef) -> BeadPreview:
        made.append((store.project_key, bead_id))
        return BeadPreview(
            issue=Issue(id=bead_id, title=f"Title of {bead_id}"),
            ancestors=(),
            children=(),
            depends_on=(),
            blocks=(),
            store=store,
            plan_reference=None,
            plan_source=None,
            plan_path=None,
        )

    monkeypatch.setattr(
        "sase.ace.tui.modals.bead_preview_modal.load_bead_preview", load
    )
    monkeypatch.setattr(
        BeadStoreToFind,
        "find",
        lambda store: BeadStoreRef(
            store.project_key, store.project_label, Path("/beads"), Path("/work")
        ),
    )
    monkeypatch.setattr(
        "sase.project_display_names.project_display_name_for",
        lambda key, *_args, **_kwargs: key.removeprefix("gh_owner__"),
    )
    return made


async def _start(monkeypatch: pytest.MonkeyPatch, page: AcePage) -> Mock:
    """Show the members of every clan, and return what records the toasts."""
    await wait_for_startup(page)
    clans = [row for row in page.app._agents if row.is_clan_container]
    for clan in clans:
        page.app._fold_manager.expand(agent_fold_key(clan))
    if clans:
        page.app._refilter_agents()
    notify = Mock()
    monkeypatch.setattr(page.app, "notify", notify)
    return notify


async def _select(page: AcePage, name: str) -> None:
    app = page.app
    [app.current_idx] = [
        index
        for index, row in enumerate(app._agents)
        if (row.is_clan_container if name == "crew" else row.agent_name == name)
    ]
    await page.pause()


async def _card(page: AcePage) -> BeadPreviewModal:
    await page.expect_modal("BeadPreviewModal")
    modal = page.app.screen
    assert isinstance(modal, BeadPreviewModal)
    await page.wait_for(lambda _state: modal._preview is not None)
    return modal


def _footer(page: AcePage) -> list[tuple[str, str]]:
    layout = page.app.query_one("#keybinding-footer", KeybindingFooter)
    return (layout._last_layout_inputs or ([], None))[0]


def _in_palette(app: Any) -> bool:
    [spec] = [
        spec
        for spec in build_command_catalog(app._keymap_registry)
        if spec.id == _COMMAND
    ]
    assert spec.label == "View bead" and "show bead" in spec.aliases
    return is_command_available(spec, extract_command_context(app))


async def test_the_key_opens_the_bead_of_an_agent_a_member_and_a_clan(
    monkeypatch: pytest.MonkeyPatch, loads: list[tuple[str, str]]
) -> None:
    patch_startup_loaders(
        monkeypatch,
        agents=[
            _row("worker", 1, "alpha-1"),
            _member("plan", 2, "alpha-2"),
            _member("reader", 3),
        ],
    )
    async with AcePage(initial_tab="agents") as page:
        await _start(monkeypatch, page)
        for name, bead_id, why in (
            ("worker", "alpha-1", "worker works on this bead"),
            (
                "crew.reader",
                "alpha-2",
                "crew.reader is in clan crew, which works on this bead",
            ),
            ("crew", "alpha-2", "crew works on this bead"),
        ):
            await _select(page, name)
            selected = page.app._get_selected_agent()
            # The last one repeats the key.
            await page.press("comma", "comma" if name == "crew" else "v")
            card = await _card(page)
            assert (card._bead_id, card._why) == (bead_id, why)
            assert card._store.project_label == "alpha"
            assert loads[-1] == ("gh_owner__alpha", bead_id)
            await page.press("escape")
            await page.expect_modal(None)
            assert page.app._get_selected_agent() is selected


async def test_the_hint_the_palette_and_the_toast_follow_the_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_startup_loaders(
        monkeypatch,
        agents=[
            _member("plan", 1, "alpha-2"),
            _member("reader", 2),
            _row("idle", 3),
            _row("split", 5, agent_session="split", agent_session_role="root"),
            *(
                _row(
                    f"split--{turn}",
                    5 + turn,
                    f"alpha-{turn}",
                    agent_session="split",
                    agent_session_role="code",
                    role_suffix=f"--{turn}",
                    parent_timestamp="20261223120500",
                )
                for turn in (1, 2)
            ),
        ],
    )
    async with AcePage(initial_tab="agents") as page:
        notify = await _start(monkeypatch, page)
        # No note can reach this row's bead, but the bead can be read.
        await _select(page, "crew.reader")
        assert _HINT not in _footer(page)
        await page.press("comma")
        assert _HINT in _footer(page)
        assert ("n", "bead note") not in _footer(page)
        # A background refresh redraws the footer while the key is awaited.
        page.app._refresh_agent_footer_bindings_only()
        assert _HINT in _footer(page)
        await page.press("escape")
        assert _in_palette(page.app)

        for name, reason in (
            ("idle", "idle follows no bead."),
            (
                "split",
                "The turns of split follow different beads. Select one turn.",
            ),
        ):
            await _select(page, name)
            await page.press("comma")
            assert _HINT not in _footer(page)
            await page.press("v")
            assert notify.call_args.args == (reason,)
            assert notify.call_args.kwargs == {"severity": "warning", "markup": False}
            assert not _in_palette(page.app)

        await _select(page, "crew.reader")
        monkeypatch.setattr(page.app, "_current_group_key", ("alpha",))
        assert not _in_palette(page.app)
        await page.press("comma", "v")
        assert notify.call_args.args == ("Select an agent first.",)
        assert len(page.app.screen_stack) == 1


async def test_a_row_on_another_machine_names_the_command_to_run_there(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    away = _row("away", 4, "alpha-1", fleet_origin_alias="apollo")
    patch_startup_loaders(monkeypatch, agents=[away])
    async with AcePage(initial_tab="agents") as page:
        notify = await _start(monkeypatch, page)
        await _select(page, "away")
        assert not _in_palette(page.app)
        await page.press("comma")
        assert _HINT not in _footer(page)
        await page.press("v")
        assert notify.call_args.args == (
            "away is on apollo. Run `sase bead show <bead>` there.",
        )
        assert len(page.app.screen_stack) == 1


@pytest.mark.parametrize("tab", ["artifacts", "services"])
def test_the_key_does_nothing_on_other_tabs(tab: str) -> None:
    app = FakeApp(current_tab=tab)
    app.current_artifacts_pane_key = "beads"

    assert app._handle_leader_key("v") is True

    assert app.pushed_modals == [] and app.notifications == []
    assert app.refresh_count == 1


def _archive(run: Agent | None, **runtime: Any) -> Any:
    """Return an app with the Archive open over an Inbox row with another bead."""
    parked = _row("parked", 9, "alpha-9")
    owner = make_owner(inbox_agent=parked)
    owner._agents_with_children = [parked]
    owner.toasts = []
    owner.notify = lambda message, **_kwargs: owner.toasts.append(message)
    owner.pushed = []
    owner.push_screen = owner.pushed.append
    open_archive(owner)
    owner._archive_reader_runtime = ArchiveReaderRuntime(
        archive_key="u.m@r1", hydrated_agent=run, **runtime
    )
    return owner


def test_an_archived_row_opens_its_own_bead() -> None:
    from sase.ace.tui.actions.agents._view_bead import (
        can_view_bead,
        view_selected_bead,
    )

    owner = _archive(_row("old", 1, "alpha-1"))
    assert can_view_bead(owner)
    view_selected_bead(owner)

    [card] = owner.pushed
    assert (card._bead_id, card._why) == ("alpha-1", "old works on this bead")

    # The parked row neither lends its bead nor refreshes its detail.
    owner = _archive(_row("idle", 1))
    assert not can_view_bead(owner)
    view_selected_bead(owner)
    assert (owner.pushed, owner.toasts) == ([], ["idle follows no bead."])


@pytest.mark.parametrize(
    ("key", "runtime", "reason"),
    [
        ("u.m@r1", {}, "old is still loading. Try again in a moment."),
        (
            "u.m@r1",
            {"unreadable": True},
            "SASE cannot read the record of old, so its bead is unknown.",
        ),
        ("container:crew", {}, "Select an agent first."),
        ("banner:day:2026-10-10", {}, "Select an agent first."),
    ],
    ids=["loading", "unreadable", "container", "banner"],
)
def test_an_archive_row_without_a_loaded_run_says_why(
    monkeypatch: pytest.MonkeyPatch, key: str, runtime: dict[str, bool], reason: str
) -> None:
    from sase.ace.tui.actions.agents._view_bead import (
        can_view_bead,
        view_selected_bead,
    )

    monkeypatch.setattr(
        "sase.ace.tui.actions.agents._archive_column.archive_light_row",
        lambda _owner, _key: {"agent_name": "old"},
    )
    owner = _archive(None, **runtime)
    owner._agents_archive_view.archive.selected_key = key

    assert not can_view_bead(owner)
    view_selected_bead(owner)
    assert (owner.pushed, owner.toasts) == ([], [reason])
