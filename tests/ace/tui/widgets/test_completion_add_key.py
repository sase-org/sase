"""The composer's add key: one more project or model instead of another one.

Ctrl+F replaces the current project or model and is covered by the per-menu
tests. These drive the second accept, ``ace.keymaps.prompt_completion.add``,
plus the marks and border hints that explain both keys.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest
from textual.pilot import Pilot
from textual.widgets import Static

from sase.ace.tui.keymaps import load_keymap_registry
from sase.ace.tui.widgets.prompt_input_bar import PromptInputBar
from sase.ace.tui.widgets.prompt_text_area import PromptTextArea
from sase.macro.model_completion import ModelCompletionEntry
from sase.macro.vcs_project_completion import VcsProjectEntry

from tests.ace.tui._terminal_input_helpers import press_terminal_sequence
from tests.ace.tui.visual._ace_prompt_png_snapshot_project_tag_fixtures import (
    patch_visual_project_tag_catalog,
)

from ._completion_helpers import CompletionTestApp

_BOTH_KEYS = "[Ctrl+F] replace  [Alt+F] add"


def _project(name: str) -> VcsProjectEntry:
    return VcsProjectEntry(
        name=name,
        vcs_prefix="gh",
        display_tag=f"#gh:{name}",
        provider_display="GitHub",
        key=name,
        tag=f"+{name}",
        accent_index=0,
        current=False,
    )


_PROJECTS = [
    _project("sase"),
    _project("bob-cli"),
    VcsProjectEntry(
        name="my_pr",
        vcs_prefix="gh",
        display_tag="#gh:my_pr",
        provider_display="GitHub",
        kind="patch",
        project="sase",
        status="WIP",
    ),
]


def _model(value: str) -> ModelCompletionEntry:
    return ModelCompletionEntry(
        value=value,
        display=value,
        description=f"Claude ({value})",
        kind="model",
        provider="claude",
        provider_display="Claude",
    )


def _alias(name: str) -> ModelCompletionEntry:
    return ModelCompletionEntry(
        value=f"@{name}",
        display=f"@{name}",
        description=f"{name} alias",
        kind="user_alias",
        alias_kind="user",
        aliases=(name,),
        target_provider="claude",
        target_model="opus",
        provenance="configured",
    )


_MODELS = (
    _alias("small"),
    _alias("large"),
    _model("opus"),
    _model("sonnet"),
    _model("haiku"),
    ModelCompletionEntry(
        value="claude/",
        display="claude/",
        description="Claude",
        kind="provider",
        provider="claude",
        provider_display="Claude",
        provider_model_count=3,
    ),
)


class _AddKeyApp(CompletionTestApp):
    """A composer with fixed catalogs and a keymap registry."""

    def __init__(self, add: str = "alt+f") -> None:
        super().__init__()
        self._keymap_registry = load_keymap_registry(
            {"keymaps": {"prompt_completion": {"add": add}}}
        )
        self.catalog_reads = 0
        self.notices: list[str] = []
        self.footprint: list[str] = []

    def model_completion_catalog(
        self,
    ) -> tuple[tuple[ModelCompletionEntry, ...] | None, bool]:
        self.catalog_reads += 1
        return _MODELS, True

    def notify(self, message: str, **_kwargs: object) -> None:  # type: ignore[override]
        self.notices.append(message)

    def _footprint_record_scoped_key(self, node: object, action: str) -> None:
        scope = getattr(type(node), "FOOTPRINT_SCOPE", None)
        self.footprint.append(f"{scope}.{action}")


@pytest.fixture(autouse=True)
def _catalogs(monkeypatch: pytest.MonkeyPatch) -> None:
    patch_visual_project_tag_catalog(monkeypatch)
    monkeypatch.setattr(
        "sase.ace.tui.widgets.vcs_project_completion."
        "build_vcs_project_completion_entries",
        lambda: list(_PROJECTS),
    )
    monkeypatch.setattr(
        "sase.workspace_provider.get_workflow_names", lambda: {"gh", "git"}
    )


async def _open(
    pilot: Pilot[None], text: str, select: str | None = None
) -> PromptTextArea:
    """Load *text*, open the menu at ``^`` or the end, and highlight *select*."""
    ta = pilot.app.query_one(PromptTextArea)
    cursor = text.index("^") if "^" in text else len(text)
    ta.load_text(text.replace("^", ""))
    ta.cursor_location = ta._location_from_absolute(cursor)
    await pilot.press("ctrl+t")
    assert ta._file_completion_active, "the menu did not open"
    while select is not None and _selected(ta) != select:
        await pilot.press("ctrl+n")
    return ta


def _selected(ta: PromptTextArea) -> str:
    return ta._file_completion_candidates[ta._file_completion_index].name


def _panel(app: CompletionTestApp) -> Static:
    return app.query_one("#prompt-completion", Static)


def _rows(app: CompletionTestApp) -> list[str]:
    return str(_panel(app).render()).splitlines()


def _hint(app: CompletionTestApp) -> str:
    return _panel(app).border_subtitle or ""


# --- Adding -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "select", "expected"),
    [
        ("+sase +bo", "bob-cli", "+sase +bob-cli ^"),
        ("+sase fix it +bo", "bob-cli", "+sase +bob-cli ^fix it "),
        # Nothing to join, so adding is the same as Ctrl+F.
        ("fix it +bo", "bob-cli", "+bob-cli ^fix it "),
        # A directive's value is never split to make room for the tag.
        (
            "%m:%{opus | sonnet} +sase do x +bo",
            "bob-cli",
            "%m:%{opus | sonnet} +sase +bob-cli ^do x ",
        ),
        # Each segment has its own projects.
        ("+sase a\n---\nb +bo", "bob-cli", "+sase a\n---\n+bob-cli ^b "),
        ("%m:opus do ==ha", "haiku", "%m:%{opus | haiku} ^do "),
        (
            "%m:%{opus | sonnet} do ==ha",
            "haiku",
            "%m:%{opus | sonnet | haiku} ^do ",
        ),
        (
            "%{%m:opus | %m:sonnet} do ==ha",
            "haiku",
            "%{%m:opus | %m:sonnet | %m:haiku} ^do ",
        ),
        ("%m:opus@high do =sm", "@small", "%m:%{opus@high | @small} ^do "),
        ("do ==ha", "haiku", "do %m:haiku ^"),
    ],
)
async def test_add_joins_the_current_picks_in_one_undo_step(
    text: str, select: str, expected: str
) -> None:
    app = _AddKeyApp()
    async with app.run_test() as pilot:
        ta = await _open(pilot, text, select)
        await pilot.press("alt+f")

        cursor = ta._absolute_offset(ta.cursor_location)
        assert f"{ta.text[:cursor]}^{ta.text[cursor:]}" == expected
        assert not ta._file_completion_active
        assert app.notices == []
        assert app.footprint == ["prompt_completion.add"]

        await pilot.press("escape", "u")
        assert ta.text == text


async def test_typed_tags_chain_without_leaving_the_keyboard() -> None:
    """Accept one project, then add the next: the caret is always ready."""
    app = _AddKeyApp()
    async with app.run_test() as pilot:
        ta = app.query_one(PromptTextArea)
        await pilot.press("plus", "b", "ctrl+f")
        assert ta.text == "+bob-cli "
        await pilot.press("plus", "s", "alt+f", "x")
        assert ta.text == "+bob-cli +sase x"


@pytest.mark.parametrize(
    "sequence",
    [
        pytest.param("ƒ", id="mac-option-symbol"),
        pytest.param("\x1bf", id="esc-prefix"),
        pytest.param("\x1b[102;3u", id="csi-u"),
    ],
)
@pytest.mark.parametrize(
    ("text", "select", "expected"),
    [
        ("+bob-cli +sa", "sase", "+bob-cli +sase "),
        ("%m:opus do ==ha", "haiku", "%m:%{opus | haiku} do "),
    ],
)
async def test_every_terminal_encoding_of_alt_f_adds(
    sequence: str, text: str, select: str, expected: str
) -> None:
    app = _AddKeyApp()
    async with app.run_test() as pilot:
        ta = await _open(pilot, text, select)
        await press_terminal_sequence(pilot, sequence)

        assert ta.text == expected
        assert not ta._file_completion_active
        assert app.footprint == ["prompt_completion.add"]

        await pilot.press("escape", "u")
        assert ta.text == text


async def test_real_ctrl_right_adds_nothing() -> None:
    """Textual gives Ctrl+Right and ``ESC f`` the same key name."""
    app = _AddKeyApp()
    async with app.run_test() as pilot:
        ta = await _open(pilot, "+bob-cli +sa", "sase")
        await press_terminal_sequence(pilot, "\x1b[1;5C")
        assert ta.text == "+bob-cli +sa"
        assert app.footprint == []


async def test_replace_still_leaves_one_project_or_model() -> None:
    app = _AddKeyApp()
    async with app.run_test() as pilot:
        ta = await _open(pilot, "+sase +bob-cli do x +bo", "bob-cli")
        await pilot.press("ctrl+f")
        assert ta.text == "+bob-cli do x "

        ta = await _open(pilot, "%m:%{opus | sonnet} do ==ha", "haiku")
        await pilot.press("ctrl+f")
        assert ta.text == "%m:haiku do "


# --- Nothing to add -----------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "select", "expected", "notice"),
    [
        ("+bob-cli +sase +sa", "sase", "+bob-cli +sase ", "+sase is already included"),
        (
            "%m:%{opus | haiku} do ==ha",
            "haiku",
            "%m:%{opus | haiku} do ",
            "haiku is already included",
        ),
        ("%m:@small do =sm", "@small", "%m:@small do ", "@small is already included"),
    ],
)
async def test_adding_a_present_row_only_drops_the_query(
    text: str, select: str, expected: str, notice: str
) -> None:
    app = _AddKeyApp()
    async with app.run_test() as pilot:
        ta = await _open(pilot, text, select)
        await pilot.press("alt+f")

        assert ta.text == expected
        assert not ta._file_completion_active
        assert app.notices == [notice]

        await pilot.press("escape", "u")
        assert ta.text == text


@pytest.mark.parametrize(
    ("text", "select", "reason"),
    [
        # Tags and `#` refs cannot sit side by side.
        ("#gh:my_pr do x +bo", "bob-cli", "%{"),
        ("+sase do x +my", "my_pr", "not a project tag"),
        ("%{+sase | +home} do x +bo", "bob-cli", "%{"),
        ("%m(opus, small=haiku) do ==so", "sonnet", "%m(opus, small=haiku)"),
    ],
)
async def test_a_refused_add_changes_nothing_and_keeps_the_menu(
    text: str, select: str, reason: str
) -> None:
    app = _AddKeyApp()
    async with app.run_test() as pilot:
        ta = await _open(pilot, text, select)
        cursor = ta.cursor_location
        await pilot.press("alt+f")

        assert ta.text == text
        assert ta.cursor_location == cursor
        assert ta._file_completion_active
        assert _selected(ta) == select
        assert len(app.notices) == 1
        assert reason in app.notices[0]


# --- Marks and border hints ---------------------------------------------------


async def test_menu_marks_picked_projects_and_names_both_keys() -> None:
    app = _AddKeyApp()
    async with app.run_test(size=(120, 30)) as pilot:
        await _open(pilot, "+sase do x +", "sase")
        sase, bob, pr = _rows(app)
        assert sase.startswith("▸ ✓ +sase ")
        assert bob.startswith("    +bob-cli ")
        assert pr.startswith("    [PR] my_pr")
        assert _hint(app) == _BOTH_KEYS

        await pilot.press("ctrl+n")
        assert _rows(app)[1].startswith("▸   +bob-cli ")
        assert _hint(app) == _BOTH_KEYS

        # A PR can replace the project, but it cannot join it.
        await pilot.press("ctrl+n")
        assert _hint(app) == "[Ctrl+F] replace"


async def test_menu_marks_every_member_of_a_cluster() -> None:
    app = _AddKeyApp()
    async with app.run_test(size=(120, 30)) as pilot:
        await _open(pilot, "+sase +bob-cli do x +")
        assert ["✓" in row for row in _rows(app)] == [True, True, False]


@pytest.mark.parametrize(
    "text",
    [
        "do x +",
        "+",
        "`+sase` is code, not a project +",
        # A tag in another segment is not this prompt's project.
        "+sase a\n---\nb +",
        # A branch completes in place, so it replaces and joins nothing.
        "%{+sase | +^} do x",
    ],
)
async def test_project_menu_is_unchanged_with_nothing_to_replace(text: str) -> None:
    app = _AddKeyApp()
    async with app.run_test(size=(120, 30)) as pilot:
        await _open(pilot, text, "sase")
        assert _rows(app)[0].startswith("▸ +sase ")
        assert not any("✓" in row for row in _rows(app))
        assert _hint(app) == ""


async def test_model_menu_marks_wrapped_values_and_names_both_keys() -> None:
    app = _AddKeyApp()
    async with app.run_test(size=(120, 30)) as pilot:
        await _open(pilot, "%m:%{opus | haiku} do ==", "opus")
        marked = [row[2:].split()[1] for row in _rows(app) if "✓" in row]
        assert marked == ["opus", "haiku"]
        assert _hint(app).startswith(f"{_BOTH_KEYS} · ")


async def test_provider_scoped_model_menu_still_marks_and_hints() -> None:
    """A scope rewrites each row's value, which must still find its entry."""
    app = _AddKeyApp()
    async with app.run_test(size=(120, 30)) as pilot:
        ta = await _open(pilot, "%m:opus do ==claude/", "claude/opus")
        assert [row[2:].split()[1] for row in _rows(app) if "✓" in row] == [
            "claude/opus"
        ]
        assert _hint(app).startswith(f"{_BOTH_KEYS} · ")

        await pilot.press("ctrl+n", "alt+f")
        assert ta.text == "%m:%{opus | claude/sonnet} do "


async def test_model_menu_keeps_its_preview_with_no_model_yet() -> None:
    app = _AddKeyApp()
    async with app.run_test(size=(120, 30)) as pilot:
        await _open(pilot, "do ==", "opus")
        assert not any("✓" in row for row in _rows(app))
        assert _hint(app).startswith("Ctrl+F → %m:opus")

        # Ctrl+F leaves a group of directives alone, so only add is offered.
        await _open(pilot, "%{%m:opus | %m:sonnet} do ==", "haiku")
        assert _hint(app).startswith("[Alt+F] add · ")


async def test_moving_through_the_model_menu_reads_no_catalog() -> None:
    """Reading the model catalog costs a frame, so hints reuse the menu's own."""
    app = _AddKeyApp()
    async with app.run_test(size=(120, 30)) as pilot:
        await _open(pilot, "%m:%{opus | haiku} do ==", "opus")
        reads = app.catalog_reads
        await pilot.press("ctrl+n", "ctrl+n", "ctrl+p")
        assert app.catalog_reads == reads
        assert _hint(app).startswith(f"{_BOTH_KEYS} · ")


async def test_cold_project_catalog_shows_no_hints(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Rendering never builds the catalog, so a cold one only drops the hints."""
    app = _AddKeyApp()
    async with app.run_test(size=(120, 30)) as pilot:
        monkeypatch.setattr("sase.project_tags.catalog._CATALOG_CACHE", None)
        with patch("sase.project_tags.catalog.load_project_tag_catalog") as load:
            await _open(pilot, "+sase do x +", "sase")
            load.assert_not_called()
        assert _hint(app) == ""


# --- The configured key -------------------------------------------------------


async def test_rebound_key_adds_and_is_named_in_the_border() -> None:
    app = _AddKeyApp(add="ctrl+a")
    async with app.run_test(size=(120, 30)) as pilot:
        ta = await _open(pilot, "+sase +bo", "bob-cli")
        assert _hint(app) == "[Ctrl+F] replace  [Ctrl+A] add"
        await pilot.press("ctrl+a")
        assert ta.text == "+sase +bob-cli "


async def test_unbound_key_is_neither_shown_nor_handled() -> None:
    app = _AddKeyApp(add="unbound")
    async with app.run_test(size=(120, 30)) as pilot:
        ta = await _open(pilot, "+sase +bo", "bob-cli")
        assert _hint(app) == "[Ctrl+F] replace"
        await pilot.press("alt+f")
        assert ta.text == "+sase +bo"


async def test_rebound_alt_key_accepts_its_own_mac_symbol_only() -> None:
    app = _AddKeyApp(add="alt+g")
    async with app.run_test() as pilot:
        ta = await _open(pilot, "+sase +bo", "bob-cli")
        await press_terminal_sequence(pilot, "©")
        assert ta.text == "+sase +bob-cli "

        ta = await _open(pilot, "+sase +bo", "bob-cli")
        await press_terminal_sequence(pilot, "ƒ")
        assert ta.text == "+sase +boƒ"


async def test_mac_symbol_is_text_when_the_key_is_unbound() -> None:
    app = _AddKeyApp(add="unbound")
    async with app.run_test() as pilot:
        ta = await _open(pilot, "+sase +bo", "bob-cli")
        await press_terminal_sequence(pilot, "ƒ")
        assert ta.text == "+sase +boƒ"


async def test_key_keeps_word_motion_outside_these_menus() -> None:
    app = _AddKeyApp()
    async with app.run_test() as pilot:
        ta = app.query_one(PromptTextArea)
        ta.load_text("one two")
        ta.cursor_location = (0, 0)
        await pilot.press("alt+f")
        assert ta.cursor_location == (0, 3)

        # Another menu leaves the key alone too.
        ta._file_completion_active = True
        ta._completion_kind = "file"
        ta._file_completion_candidates = [SimpleNamespace(insertion="x", name="x")]  # type: ignore[list-item]
        with patch.object(ta, "_add_file_completion") as add:
            await pilot.press("alt+f")
        add.assert_not_called()
        assert app.footprint == []


async def test_bar_without_a_registry_uses_the_bundled_key() -> None:
    app = CompletionTestApp()
    async with app.run_test() as pilot:
        ta = app.query_one(PromptInputBar).active_text_area()
        ta.load_text("+sase +bo")
        ta.cursor_location = (0, len(ta.text))
        await pilot.press("ctrl+t", "alt+f")
        assert ta.text == "+sase +bob-cli "
