"""Command catalog construction for sase's TUI palette.

Builds a single source-of-truth list of :class:`CommandSpec` entries
from a :class:`KeymapRegistry`. Coverage:

- Every field in :class:`AppKeymaps` (one ``app.<field>`` command).
- The 10 saved-query slot sequences (configured saved-query slot prefix
  + a slot digit).
- Every key in each built-in mode (fold / copy nested per-tab /
  leader / bang).
- Every valid user-defined custom mode command.

The catalog is the input the palette filters and the applicability
module scopes; it must stay in sync with :class:`AppKeymaps`. A guard
raises :class:`RuntimeError` if an ``AppKeymaps`` field is missing
app-command metadata so this can never silently drift.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import TYPE_CHECKING

from sase.ace.tui.actions.refresh_panel import REFRESH_PANEL_COMMAND_LABEL
from sase.ace.tui.artifact_tabs import (
    ArtifactsDescriptorSnapshot,
    resolve_artifacts_subtabs,
)
from sase.ace.tui.keymaps.key_validation import is_unbound_key
from sase.ace.tui.commands._app_metadata import (
    APP_COMMAND_META as _APP_COMMAND_META,
    ensure_metadata_covers_app_keymaps,
)
from sase.ace.tui.commands._formatting import (
    format_key_sequence as _format_key_sequence,
)
from sase.ace.tui.commands._mode_commands import iter_mode_commands
from sase.ace.tui.commands._tabs import AGENTS_ONLY
from sase.ace.tui.commands._tabs import ALL_TABS
from sase.ace.tui.commands._tabs import CL_ONLY
from sase.ace.tui.commands._tabs import CL_AGENTS
from sase.ace.tui.commands.types import (
    CATEGORY_ORDER,
    CommandExecutor,
    CommandSpec,
)

from sase.reboot.preview_models import reboot_host

if TYPE_CHECKING:
    from sase.ace.tui.keymaps import KeymapRegistry


_ARTIFACTS_SUBTAB_ALIASES: dict[str, tuple[str, ...]] = {
    "stitches": ("stitch", "commits"),
    "patches": ("patch", "prs"),
    "beads": ("bead", "bugs", "issues"),
    "files": ("file",),
}


def _ensure_metadata_covers_app_keymaps() -> None:
    """Fail loudly if metadata drifts from :class:`AppKeymaps`.

    Kept in this module for compatibility with tests and downstream
    guard callers that patch ``catalog._APP_COMMAND_META`` directly.
    """
    ensure_metadata_covers_app_keymaps(_APP_COMMAND_META)


_ensure_metadata_covers_app_keymaps()


def iter_app_commands(registry: KeymapRegistry) -> Iterator[CommandSpec]:
    """Yield one :class:`CommandSpec` per :class:`AppKeymaps` field."""
    for action, label, category, tabs, aliases in _APP_COMMAND_META:
        if action in {"refresh", "agents_refresh"}:
            label = REFRESH_PANEL_COMMAND_LABEL
        key = getattr(registry.app, action)
        unbound = is_unbound_key(key)
        yield CommandSpec(
            id=f"app.{action}",
            label=label,
            key_sequence=(key,),
            key_display="" if unbound else _format_key_sequence((key,)),
            category=category,
            tabs=tabs,
            executor=CommandExecutor(kind="app_action", action=action),
            aliases=(action, *aliases),
        )


def iter_saved_query_commands(registry: KeymapRegistry) -> Iterator[CommandSpec]:
    """Yield the 10 saved-query commands behind the configured slot prefix."""
    prefix = registry.app.start_saved_query_mode
    for d in (1, 2, 3, 4, 5, 6, 7, 8, 9, 0):
        key = str(d)
        sequence = (prefix, key)
        yield CommandSpec(
            id=f"saved_query.{d}",
            label=f"Load saved query {d}",
            key_sequence=sequence,
            key_display=_format_key_sequence(sequence),
            category="Saved Queries",
            tabs=CL_AGENTS,
            executor=CommandExecutor(kind="saved_query", digit=d),
            aliases=(f"q{d}", f"query {d}"),
        )


def _iter_agents_panel_layout_command(
    registry: KeymapRegistry,
) -> Iterator[CommandSpec]:
    """Yield the direct command for the picker-local panel layout toggle."""
    opener = registry.app.choose_agent_grouping
    if is_unbound_key(opener):
        sequence: tuple[str, ...] = ()
        display = ""
    else:
        sequence = (opener, "o")
        display = _format_key_sequence(sequence)
    yield CommandSpec(
        id="agents.toggle_panel_grouping",
        label="Cycle agent panel layout (Split / Merged / All tabs)",
        key_sequence=sequence,
        key_display=display,
        category="Grouping",
        tabs=AGENTS_ONLY,
        executor=CommandExecutor(
            kind="app_action",
            action="toggle_agent_panel_grouping",
        ),
        aliases=(
            "panel",
            "tribe",
            "split",
            "merge",
            "toggle_agent_panel_grouping",
            "panel layout",
            "layout ladder",
            "all tabs",
            "split panels",
            "merge panels",
        ),
    )


def _iter_agents_archive_commands() -> Iterator[CommandSpec]:
    """Yield keyless Archive navigation actions for the command palette."""
    yield CommandSpec(
        id="agents.open_archive",
        label="Agents: Open Archive",
        key_sequence=(),
        key_display="",
        category="Navigation",
        tabs=ALL_TABS,
        executor=CommandExecutor(kind="app_action", action="open_agents_archive"),
        aliases=("archive", "agents archive", "open archive"),
    )
    yield CommandSpec(
        id="agents.back_to_inbox",
        label="Agents: Back to Inbox",
        key_sequence=(),
        key_display="",
        category="Navigation",
        tabs=ALL_TABS,
        executor=CommandExecutor(kind="app_action", action="back_to_agents_inbox"),
        aliases=("inbox", "agents inbox", "back to inbox"),
    )


def _iter_deck_picker_commands(
    registry: KeymapRegistry,
) -> Iterator[CommandSpec]:
    """Yield direct deck commands per deck in the active deck cycle.

    Each deck gets a focused-panel command and an other-panel command (the
    picker's lowercase and capital letter).
    """
    from sase.ace.tui.keymaps.loader import key_display_name
    from sase.ace.tui.widgets.decks.picker import pick_deck_capital
    from sase.ace.tui.widgets.decks.spec import active_deck_cycle
    from sase.ace.tui.widgets.decks.titles import DECK_PICKER_KEYS

    opener = registry.app.pick_deck
    if is_unbound_key(opener):
        last_sequence: tuple[str, ...] = ()
        last_display = ""
    else:
        last_sequence = (opener, opener)
        last_display = " ".join(key_display_name(k) for k in last_sequence)
    yield CommandSpec(
        id="agents.show_last_deck",
        label="Show last deck in focused panel",
        key_sequence=last_sequence,
        key_display=last_display,
        category="Navigation",
        tabs=AGENTS_ONLY,
        executor=CommandExecutor(
            kind="app_action",
            action="show_last_deck",
        ),
        aliases=(
            "deck",
            "last deck",
            "previous deck",
            "switch deck",
        ),
    )
    capital = None if is_unbound_key(opener) else pick_deck_capital(opener)
    if capital is not None:
        other_last_sequence = (opener, capital)
        other_last_display = " ".join(key_display_name(k) for k in other_last_sequence)
        yield CommandSpec(
            id="agents.show_last_deck_other",
            label="Show last deck in other panel",
            key_sequence=other_last_sequence,
            key_display=other_last_display,
            category="Navigation",
            tabs=AGENTS_ONLY,
            executor=CommandExecutor(
                kind="app_action",
                action="show_last_deck_other",
            ),
            aliases=(
                "deck",
                "last deck",
                "previous deck",
                "other panel",
                "split",
            ),
        )
    for index, deck in enumerate(active_deck_cycle()):
        letter = DECK_PICKER_KEYS[deck]
        if is_unbound_key(opener):
            sequence: tuple[str, ...] = ()
            display = ""
        else:
            sequence = (opener, letter)
            # Space-join so the chord reads `p f`, not `pf`.
            display = " ".join(key_display_name(k) for k in sequence)
        yield CommandSpec(
            id=f"agents.show_deck.{deck.value}",
            label=f"Show {deck.value.capitalize()} deck in focused panel",
            key_sequence=sequence,
            key_display=display,
            category="Navigation",
            tabs=AGENTS_ONLY,
            executor=CommandExecutor(
                kind="app_action",
                action="show_deck_at",
                digit=index,
            ),
            aliases=(
                "deck",
                deck.value,
                f"{deck.value} deck",
                "switch deck",
            ),
        )
        if is_unbound_key(opener):
            other_sequence: tuple[str, ...] = ()
            other_display = ""
        else:
            other_sequence = (opener, letter.upper())
            other_display = " ".join(key_display_name(k) for k in other_sequence)
        yield CommandSpec(
            id=f"agents.show_deck_other.{deck.value}",
            label=f"Show {deck.value.capitalize()} deck in other panel",
            key_sequence=other_sequence,
            key_display=other_display,
            category="Navigation",
            tabs=AGENTS_ONLY,
            executor=CommandExecutor(
                kind="app_action",
                action="show_deck_other_at",
                digit=index,
            ),
            aliases=(
                "deck",
                deck.value,
                f"{deck.value} deck",
                "other panel",
                "split",
            ),
        )


def _iter_deck_view_commands() -> Iterator[CommandSpec]:
    """Yield palette-only direct deck-view choices plus automatic.

    Each command dispatches through ``action_set_deck_view_at`` over
    ``DECK_VIEW_CHOICES`` order (AUTO, SPREAD, PAGE_CARDS, PAGE_BLOCKS).
    The four entries are fixed choices, not a per-deck iteration.
    """
    from sase.ace.tui.widgets.decks.model import DECK_VIEW_CHOICES

    labels = {
        "auto": "Deck view: automatic (unlock)",
        "spread": "Deck view: spread (locked)",
        "page_cards": "Deck view: page cards (locked)",
        "page_blocks": "Deck view: page blocks (locked)",
    }
    old_labels = {
        "auto": "Deck view: automatic",
        "spread": "Deck view: spread (fixed)",
        "page_cards": "Deck view: page cards (fixed)",
        "page_blocks": "Deck view: page blocks (fixed)",
    }
    for index, view in enumerate(DECK_VIEW_CHOICES):
        label = labels[view.value]
        layout_name = view.value.replace("_", " ")
        extra: tuple[str, ...]
        if view.value == "auto":
            extra = ("unlock", old_labels[view.value].lower())
        else:
            extra = (
                "locked",
                "fixed",
                old_labels[view.value],
                old_labels[view.value].lower(),
                f"{layout_name} (fixed)",
            )
        yield CommandSpec(
            id=f"agents.deck_view.{view.value}",
            label=label,
            key_sequence=(),
            key_display="",
            category="Navigation",
            tabs=AGENTS_ONLY,
            executor=CommandExecutor(
                kind="app_action",
                action="set_deck_view_at",
                digit=index,
            ),
            aliases=(
                "deck view",
                "deck layout",
                layout_name,
                label.lower(),
                *extra,
            ),
        )


def iter_digit_commands(
    registry: KeymapRegistry | None = None,
) -> Iterator[CommandSpec]:
    """Compatibility alias for saved-query command catalog callers."""
    if registry is None:
        from sase.ace.tui.keymaps import load_keymap_registry

        registry = load_keymap_registry({})
    yield from iter_saved_query_commands(registry)


def _iter_projects_command() -> Iterator[CommandSpec]:
    """Yield the keyless Projects-tab command.

    The standalone ``,p`` project-management panel was retired and re-homed
    as the Admin Center's Projects tab. This command preserves a fast,
    searchable path to that panel — it has no key binding (the ``,p`` leader
    key is gone) and opens the Admin Center pre-focused on Projects via the
    ``open_projects_panel`` app action.
    """
    yield CommandSpec(
        id="projects",
        label="Open project management panel",
        key_sequence=(),
        key_display="",
        category="Display",
        tabs=ALL_TABS,
        executor=CommandExecutor(kind="app_action", action="open_projects_panel"),
        aliases=("projects", "project management", "admin center"),
    )


def _iter_new_project_command() -> Iterator[CommandSpec]:
    """Yield the keyless command that opens the Projects wizard."""
    yield CommandSpec(
        id="projects.new",
        label="Projects: New project…",
        key_sequence=(),
        key_display="",
        category="Display",
        tabs=ALL_TABS,
        executor=CommandExecutor(kind="app_action", action="open_new_project"),
        aliases=("new project", "add project", "create project", "project wizard"),
    )


def _iter_artifacts_subtab_commands(
    snapshot: ArtifactsDescriptorSnapshot | None = None,
) -> Iterator[CommandSpec]:
    """Yield numbered direct jumps for every Artifacts sub-tab."""
    descriptors = (
        snapshot.descriptors if snapshot is not None else resolve_artifacts_subtabs()
    )
    for descriptor in descriptors:
        key = descriptor.digit_shortcut
        if key is None:
            continue
        subtab = descriptor.id
        label = descriptor.label
        item_noun = descriptor.item_noun
        aliases: tuple[str, ...] = (
            "artifacts",
            subtab,
            f"artifact {label}",
            f"artifact {item_noun}",
        )
        aliases = (*aliases, *_ARTIFACTS_SUBTAB_ALIASES.get(subtab, ()))
        if descriptor.provider_kind is not None:
            aliases = (*aliases, descriptor.provider_kind)
        yield CommandSpec(
            id=f"artifacts.{subtab}",
            label=f"Show Artifacts: {label}",
            key_sequence=(key,),
            key_display=key,
            category="Tabs",
            tabs=CL_ONLY,
            executor=CommandExecutor(
                kind="app_action",
                action="show_artifacts_pane",
                pane_id=subtab,
            ),
            aliases=aliases,
        )


def _iter_logs_command() -> Iterator[CommandSpec]:
    """Yield the keyless Logs-tab command.

    The standalone ``,L`` log panel was retired and re-homed as the Admin
    Center's Logs tab. This command preserves a fast, searchable path to that
    panel without keeping the old leader key alive.
    """
    yield CommandSpec(
        id="logs",
        label="Open logs panel",
        key_sequence=(),
        key_display="",
        category="Display",
        tabs=ALL_TABS,
        executor=CommandExecutor(kind="app_action", action="open_log_panel"),
        aliases=(
            "logs",
            "log panel",
            "launch failures",
            "diagnostics",
            "admin center",
        ),
    )


def _iter_machines_command() -> Iterator[CommandSpec]:
    """Yield the keyless Admin Center Machines-tab command."""

    yield CommandSpec(
        id="machines",
        label="Open machines",
        key_sequence=(),
        key_display="",
        category="Display",
        tabs=ALL_TABS,
        executor=CommandExecutor(kind="app_action", action="open_machines_panel"),
        aliases=(
            "machines",
            "machine status",
            "connect machine",
            "remote dispatch",
            "enrollment",
            "admin center",
        ),
    )


def _iter_tasks_command() -> Iterator[CommandSpec]:
    """Yield the keyless Tasks-tab command.

    The standalone ``,t`` task-queue modal was retired and re-homed as the
    Admin Center's Tasks tab. This command preserves a fast, searchable path
    to that live task monitor without keeping the old leader key alive.
    """
    yield CommandSpec(
        id="tasks",
        label="Open procs panel",
        key_sequence=(),
        key_display="",
        category="Display",
        tabs=ALL_TABS,
        executor=CommandExecutor(kind="app_action", action="open_tasks_panel"),
        aliases=(
            "procs",
            "proc queue",
            "background procs",
            "tasks",
            "task queue",
            "jobs",
            "queue",
        ),
    )


def _iter_statistics_command() -> Iterator[CommandSpec]:
    """Yield the keyless Admin Center Statistics-tab command."""

    yield CommandSpec(
        id="statistics",
        label="Open statistics",
        key_sequence=(),
        key_display="",
        category="Display",
        tabs=ALL_TABS,
        executor=CommandExecutor(kind="app_action", action="open_statistics_panel"),
        aliases=(
            "statistics",
            "stats",
            "metrics",
            "telemetry",
            "admin center",
        ),
    )


def _iter_provider_usage_command() -> Iterator[CommandSpec]:
    """Yield the keyless Providers · Usage command.

    No new global chord is required: the Providers home is discoverable
    through the persistent Launch Control ``u`` binding and this searchable
    palette entry, which opens the same read-only view directly.
    """
    yield CommandSpec(
        id="provider_usage",
        label="Open Providers · Usage",
        key_sequence=(),
        key_display="",
        category="Display",
        tabs=ALL_TABS,
        executor=CommandExecutor(kind="app_action", action="open_provider_usage"),
        aliases=(
            "usage",
            "quota",
            "limits",
            "capacity",
            "subscription",
            "providers",
        ),
    )


def _iter_tool_runs_commands() -> Iterator[CommandSpec]:
    """Yield the keyless ToolRun palette commands (epic sase-1bt).

    All four are context-sensitive with availability rules in
    ``_availability_agents`` (and the flag gate in ``availability``);
    with the flag off none of them appear.
    """
    yield CommandSpec(
        id="tool_runs.show",
        label="Show tool runs",
        key_sequence=(),
        key_display="",
        category="Agents",
        tabs=AGENTS_ONLY,
        executor=CommandExecutor(kind="app_action", action="show_tool_runs_card"),
        aliases=(
            "tool runs",
            "runs card",
            "show runs",
            "tool run history",
        ),
    )
    yield CommandSpec(
        id="tool_runs.stop",
        label="Stop live tool run",
        key_sequence=(),
        key_display="",
        category="Agents",
        tabs=AGENTS_ONLY,
        executor=CommandExecutor(kind="app_action", action="stop_live_tool_run"),
        aliases=(
            "stop tool run",
            "stop live run",
            "kill tool run",
            "stop check",
        ),
    )
    yield CommandSpec(
        id="tool_runs.open_pane",
        label="Open Tools pane",
        key_sequence=(),
        key_display="",
        category="Display",
        tabs=ALL_TABS,
        executor=CommandExecutor(kind="app_action", action="open_tool_runs_panel"),
        aliases=(
            "tools pane",
            "tool runs pane",
            "admin tools",
            "admin center tools",
        ),
    )
    yield CommandSpec(
        id="tool_runs.run_tool",
        label="Run project tool…",
        key_sequence=(),
        key_display="",
        category="Display",
        tabs=ALL_TABS,
        executor=CommandExecutor(kind="app_action", action="open_tool_runs_catalog"),
        aliases=(
            "run tool",
            "run project tool",
            "catalog",
            "tool catalog",
            "hand off tool",
        ),
    )


def build_command_catalog(
    registry: KeymapRegistry,
    snapshot: ArtifactsDescriptorSnapshot | None = None,
    *,
    machine: str | None = None,
) -> list[CommandSpec]:
    """Construct the full catalog from a :class:`KeymapRegistry`.

    Pass a stable machine label when generating the bundled footprint catalog.
    Order is deterministic: app commands (in ``_APP_COMMAND_META``
    order), then saved-query sequences, numbered Artifacts jumps, the keyless
    Tasks, Statistics, Logs, Projects, Provider Usage, and ToolRun commands,
    then mode commands (fold, copy, leader, bang, custom; each in registry
    insertion order).
    """
    catalog: list[CommandSpec] = []
    catalog.extend(iter_app_commands(registry))
    catalog.extend(_iter_agents_panel_layout_command(registry))
    catalog.extend(_iter_deck_picker_commands(registry))
    catalog.extend(_iter_deck_view_commands())
    catalog.extend(iter_saved_query_commands(registry))
    catalog.extend(_iter_agents_archive_commands())
    catalog.extend(_iter_artifacts_subtab_commands(snapshot))
    catalog.extend(_iter_tasks_command())
    catalog.extend(_iter_machines_command())
    catalog.append(
        CommandSpec(
            id="reboot",
            label=f"Reboot {machine or reboot_host()}…",
            key_sequence=(),
            key_display="",
            category="Services",
            tabs=ALL_TABS,
            executor=CommandExecutor(kind="app_action", action="reboot"),
            aliases=("reboot", "restart machine"),
        )
    )
    catalog.extend(_iter_statistics_command())
    catalog.extend(_iter_logs_command())
    catalog.extend(_iter_projects_command())
    catalog.extend(_iter_new_project_command())
    catalog.extend(_iter_provider_usage_command())
    catalog.extend(_iter_tool_runs_commands())
    catalog.extend(iter_mode_commands(registry))
    return catalog


def sort_specs_by_category(specs: list[CommandSpec]) -> list[CommandSpec]:
    """Return *specs* reordered to mirror the help modal sections.

    Uses :data:`CATEGORY_ORDER` as the primary key and the original
    list position as a stable tie-breaker so commands in the same
    category keep their catalog order. Categories not listed in
    :data:`CATEGORY_ORDER` sort to the end in their existing order.
    """
    order = {cat: i for i, cat in enumerate(CATEGORY_ORDER)}
    fallback = len(order)
    indexed = list(enumerate(specs))
    indexed.sort(key=lambda t: (order.get(t[1].category, fallback), t[0]))
    return [s for _, s in indexed]


def get_command_by_id(
    catalog: list[CommandSpec], command_id: str
) -> CommandSpec | None:
    """Return the :class:`CommandSpec` with the given id or ``None``.

    Lookup helper used by footer/help to source labels and key
    displays from the same catalog the palette renders, keeping the
    three surfaces in sync without each one re-deriving keys from the
    raw registry.
    """
    for spec in catalog:
        if spec.id == command_id:
            return spec
    return None
