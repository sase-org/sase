"""Parity between catalogued ``tui:`` IDs and what the TUI recorder can record.

A catalogued key that no seam can record looks unused forever and becomes a
false deletion candidate. These tests drive the real recorder with every
binding, mode key, and picker command, then compare the result with the
catalog in both directions.
"""

from __future__ import annotations

import ast
from dataclasses import fields as dataclass_fields
from functools import cache
from pathlib import Path

from textual.actions import parse
from textual.binding import Binding

import sase
from sase.ace.tui._app_watchers_footprint import (
    _BUILTIN_MODES,
    note_copy_pick,
    note_picker_command,
)
from sase.ace.tui.app import AceApp
from sase.ace.tui.artifact_tabs import resolve_artifacts_subtabs
from sase.ace.tui.command_line.screen import CommandLineScreen
from sase.ace.tui.commands.catalog import build_command_catalog
from sase.ace.tui.commands.types import CommandSpec
from sase.ace.tui.keymaps import bindings as keymap_bindings
from sase.ace.tui.keymaps.key_validation import is_unbound_key
from sase.ace.tui.keymaps.types import KeymapRegistry
from sase.ace.tui.modals.bead_note_modal import BeadNoteModal
from sase.ace.tui.modals.config_hub_pane import ConfigHubPane
from sase.ace.tui.modals.custom_gate_modal import CustomGateModal
from sase.ace.tui.modals.gate_input_panel import GateInputPanel
from sase.ace.tui.modals.machines_pane import MachinesPane
from sase.ace.tui.modals.memory_pane import MemoryPane
from sase.ace.tui.modals.plan_approval_modal import PlanApprovalModal
from sase.ace.tui.modals.project_inventory_panes import (
    RepoInventoryPane,
    WorkspaceInventoryPane,
)
from sase.ace.tui.modals.projects_pane import ProjectsPane
from sase.ace.tui.modals.snippets_panel import SnippetsPane
from sase.ace.tui.modals.statistics_pane import StatisticsPane
from sase.ace.tui.modals.tool_runs_pane import ToolRunsPane
from sase.ace.tui.widgets._prompt_input_bar_completion_panel import (
    PromptCompletionPanel,
)
from sase.ace.tui.widgets.decks.model import DeckId
from sase.ace.tui.widgets.decks.picker import DeckPick
from sase.ace.tui.widgets.decks.spec import active_deck_cycle
from sase.footprint import ids
from sase.footprint.catalog import load_catalog
from tests.footprint._tui_recorder import (
    ResolvedSnapshot,
    TuiRecorder,
    bundled_registry,
)

#: Catalogued IDs that no seam can record, with the reason.
UNRECORDABLE_IDS: dict[str, str] = {}

#: Keys the scoped builders emit that are deliberately not catalogued.
UNCATALOGUED_BINDINGS: dict[str, str] = {
    "tui:config.cycle_subtab": "fixed bracket key, not a keymap field",
    "tui:config.cycle_subtab_reverse": "fixed bracket key, not a keymap field",
    "tui:gate.submit_numbered_branch": "fixed digit keys, not a keymap field",
}

#: Command-line keys the input routes itself, so no screen binding exists.
#: ``test_tui_key_seams.py`` presses each one on the live panel.
INPUT_ROUTED_COMMAND_LINE_KEYS = (
    "history_next",
    "history_prev",
    "history_search",
    "hop_to_palette",
)


@cache
def _catalogued() -> frozenset[str]:
    _, entries = load_catalog()
    return frozenset(entry.id for entry in entries if entry.id.startswith("tui:"))


@cache
def _palette() -> tuple[CommandSpec, ...]:
    return tuple(build_command_catalog(bundled_registry()))


@cache
def _owned_bindings() -> tuple[tuple[type, str, tuple[Binding, ...]], ...]:
    """Every keymap builder paired with each class that installs its bindings."""
    registry = bundled_registry()
    build = keymap_bindings
    gate = tuple(build.build_gate_modal_bindings(registry.gate))
    numbered = tuple(build.build_gate_numbered_branch_bindings())
    inventory = tuple(build.build_projects_inventory_bindings(registry.projects))
    return (
        (AceApp, "app", tuple(build.build_app_bindings(registry.app))),
        (
            BeadNoteModal,
            "bead_note",
            tuple(build.build_bead_note_bindings(registry.bead_note)),
        ),
        (
            CommandLineScreen,
            "command_line",
            tuple(build.build_command_line_bindings(registry.command_line)),
        ),
        (
            ConfigHubPane,
            "config",
            tuple(build.build_config_hub_bindings(registry.config)),
        ),
        (PlanApprovalModal, "gate", gate + numbered),
        (CustomGateModal, "gate", gate + numbered),
        (
            GateInputPanel,
            "gate",
            (
                *build.build_gate_input_panel_bindings(registry.gate),
                # The panel binds the ``submit_branch`` key to its own action.
                Binding(registry.gate.submit_branch, "submit"),
            ),
        ),
        (
            MachinesPane,
            "machines",
            tuple(build.build_machines_bindings(registry.machines)),
        ),
        (MemoryPane, "memory", tuple(build.build_memory_bindings(registry.memory))),
        (
            ProjectsPane,
            "projects",
            tuple(build.build_projects_bindings(registry.projects)),
        ),
        # The focused editor routes this scope, so no Textual binding exists.
        # ``test_completion_add_key.py`` presses the key on a live menu.
        (PromptCompletionPanel, "prompt_completion", ()),
        (RepoInventoryPane, "projects", inventory),
        (WorkspaceInventoryPane, "projects", inventory),
        (
            SnippetsPane,
            "snippets",
            tuple(build.build_snippet_bindings(registry.snippets)),
        ),
        (
            StatisticsPane,
            "statistics",
            tuple(build.build_statistics_bindings(registry.statistics)),
        ),
        (
            ToolRunsPane,
            "tool_runs",
            tuple(build.build_tool_runs_bindings(registry.tool_runs)),
        ),
    )


def _record_binding(recorder: TuiRecorder, owner: type, binding: Binding) -> list[str]:
    """Run one binding through the ``run_action`` seam for *owner*."""
    _, name, params = parse(binding.action)
    recorder._footprint_record_action(owner.__new__(owner), name, params)
    return recorder.take()


def _is_provider_digit(binding: Binding) -> bool:
    """Whether *binding* jumps to a provider pane, which is never catalogued."""
    _, name, params = parse(binding.action)
    if name != "show_artifacts_digit":
        return False
    return ResolvedSnapshot().lookup_digit(params[0]).provider_kind is not None


def _recordable_ids() -> set[str]:
    """Every ID the recorder produces for a key, picker, or keyless command."""
    recorder = TuiRecorder()
    recorded: set[str] = set()
    for owner, _, bindings in _owned_bindings():
        for binding in bindings:
            recorded.update(_record_binding(recorder, owner, binding))
    for field in INPUT_ROUTED_COMMAND_LINE_KEYS:
        recorder._footprint_record_scoped_key(
            CommandLineScreen.__new__(CommandLineScreen), field
        )
    recorder._footprint_record_scoped_key(
        PromptCompletionPanel.__new__(PromptCompletionPanel), "add"
    )
    for tab in ("agents", "artifacts"):
        recorder.current_tab = tab
        for mode in _BUILTIN_MODES:
            for key in recorder._footprint_mode_maps_current()[mode]:
                recorder._footprint_record_mode_key(mode, key)
    for digit in range(10):
        recorder._footprint_record_mode_key("saved_query", str(digit))
    for group, targets in bundled_registry().copy_mode.keys.items():
        assert isinstance(targets, dict)
        for target in targets:
            note_copy_pick(recorder, group, target)
    for deck in active_deck_cycle():
        for other_panel in (False, True):
            for back in (False, True):
                note_picker_command(
                    recorder, DeckPick(deck, other_panel, back=back).command_id
                )
    note_picker_command(recorder, "agents.toggle_panel_grouping")
    for spec in _palette():
        # The palette can run every command, so it only counts as evidence of a
        # working seam for commands that have no key at all.
        if not any(not is_unbound_key(key) for key in spec.key_sequence):
            recorder._footprint_record_palette(spec.id)
    return recorded | set(recorder.take())


def test_every_catalogued_tui_id_can_be_recorded() -> None:
    unrecordable = _catalogued() - _recordable_ids()
    assert unrecordable == set(UNRECORDABLE_IDS)


def test_every_keymap_binding_records_one_catalogued_id() -> None:
    recorder = TuiRecorder()
    problems: list[str] = []
    excused: set[str] = set()
    for owner, scope, bindings in _owned_bindings():
        for binding in bindings:
            _, name, _ = parse(binding.action)
            label = f"{owner.__name__}.{binding.action}"
            if not (
                hasattr(owner, f"action_{name}") or hasattr(owner, f"_action_{name}")
            ):
                problems.append(f"{label}: no such action")
            recorded = _record_binding(recorder, owner, binding)
            if ids.tui_id(scope, name) in ids.NAVIGATION_ACTIONS or _is_provider_digit(
                binding
            ):
                if recorded:
                    problems.append(f"{label}: recorded {recorded}, expected nothing")
                continue
            if len(recorded) != 1:
                problems.append(f"{label}: recorded {recorded}")
            elif recorded[0] in UNCATALOGUED_BINDINGS:
                excused.add(recorded[0])
            elif recorded[0] not in _catalogued():
                problems.append(f"{label}: {recorded[0]} is not catalogued")
    assert problems == []
    assert excused == set(UNCATALOGUED_BINDINGS), "stale exception"


def test_every_keymap_scope_is_declared_by_its_owners() -> None:
    declared = {scope for _, scope, _ in _owned_bindings()}
    scopes = {
        field.name
        for field in dataclass_fields(KeymapRegistry)
        if field.name not in ("modes", "legacy_card_block_brackets")
    }
    assert declared == scopes
    for owner, scope, _ in _owned_bindings():
        assert getattr(owner, "FOOTPRINT_SCOPE", None) == scope, owner


def test_every_class_that_installs_scoped_bindings_declares_a_scope() -> None:
    """A new pane that reuses a scoped builder must declare ``FOOTPRINT_SCOPE``."""
    builders = {
        name
        for name in vars(keymap_bindings)
        if name.startswith("build_") and name.endswith("_bindings")
    } - {"build_app_bindings", "build_gate_numbered_branch_bindings"}
    covered = {
        base.__name__ for owner, _, _ in _owned_bindings() for base in owner.__mro__
    }
    tui_root = Path(sase.__file__).parent / "ace" / "tui"
    installers: set[str] = set()
    for path in tui_root.rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        if not any(builder in source for builder in builders):
            continue
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.ClassDef) and any(
                isinstance(call, ast.Call)
                and isinstance(call.func, ast.Name)
                and call.func.id in builders
                for call in ast.walk(node)
            ):
                installers.add(node.name)
    assert installers, "the scan found no scoped bindings"
    assert installers - covered == set()


def test_aliases_resolve_to_the_catalog_and_are_all_needed() -> None:
    catalogued = _catalogued()
    for source, target in ids.TUI_ACTION_ALIASES.items():
        assert target in catalogued, f"{target} is not catalogued"
        assert source not in catalogued, f"{source} is catalogued, so it needs no alias"


def test_every_app_action_with_a_palette_id_records_that_id() -> None:
    """Running the action must count toward the command the catalog lists."""
    recorder = TuiRecorder()
    for spec in _palette():
        executor = spec.executor
        if (
            executor.kind != "app_action"
            or spec.id == f"app.{executor.action}"
            or executor.digit is not None
            or executor.pane_id is not None
        ):
            # Parameterized actions such as ``show_deck_at(2)`` run only from
            # the palette, which records the command ID directly.
            continue
        assert executor.action is not None
        recorder._footprint_record_action(AceApp.__new__(AceApp), executor.action, ())
        assert recorder.take() == [f"tui:{ids.sanitize(spec.id)}"], spec.id


def test_numbered_artifacts_jumps_record_the_pane_command() -> None:
    recorder = TuiRecorder()
    built_in = 0
    for descriptor in resolve_artifacts_subtabs():
        if descriptor.digit_shortcut is None:
            continue
        recorder._footprint_record_action(
            AceApp.__new__(AceApp),
            "show_artifacts_digit",
            (int(descriptor.digit_shortcut),),
        )
        recorded = recorder.take()
        if descriptor.provider_kind is None:
            built_in += 1
            assert recorded == [f"tui:artifacts.{descriptor.id}"]
        else:
            assert recorded == []
    assert built_in


def test_deck_pick_command_ids_match_the_palette() -> None:
    palette = {spec.id for spec in _palette()}
    for other_panel in (False, True):
        for back in (False, True):
            pick = DeckPick(DeckId.FILES, other_panel, back=back)
            assert pick.command_id in palette
