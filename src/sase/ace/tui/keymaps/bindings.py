"""Construct Textual bindings from configured keymaps."""

from textual.binding import Binding

from sase.ace.tui.artifact_tabs import (
    ArtifactsDescriptorSnapshot,
    resolve_artifacts_subtabs,
)
from sase.ace.tui.keymaps.display import key_display_name
from sase.ace.tui.keymaps.app_keymaps import (
    AppKeymaps,
    BeadNoteKeymaps,
    CommandLineKeymaps,
    ConfigHubKeymaps,
    GateModalKeymaps,
    MachinesPaneKeymaps,
    MemoryPanelKeymaps,
    ProjectsPaneKeymaps,
    SnippetPanelKeymaps,
    StatisticsPaneKeymaps,
    ToolRunsPaneKeymaps,
)
from sase.ace.tui.keymaps.key_validation import is_unbound_key
from sase.ace.tui.keymaps.metadata import (
    _BEAD_NOTE_BINDING_META,
    _BINDING_META,
    _COMMAND_LINE_BINDING_META,
    _CONFIG_HUB_BINDING_META,
    _GATE_BINDING_META,
    _GATE_INPUT_PANEL_BINDING_META,
    _MACHINES_BINDING_META,
    _MEMORY_BINDING_META,
    _PROJECTS_BINDING_META,
    _PROJECTS_INVENTORY_BINDING_META,
    _SNIPPET_BINDING_META,
    _STATISTICS_BINDING_META,
    _TOOL_RUNS_BINDING_META,
)


_GATE_NUMBERED_BRANCH_KEYS = tuple(str(index) for index in range(1, 10))


def _artifact_subtab_bindings(
    snapshot: ArtifactsDescriptorSnapshot | None = None,
) -> list[Binding]:
    """Return non-configurable numbered Artifacts sub-tab bindings."""

    descriptors = (
        snapshot.descriptors if snapshot is not None else resolve_artifacts_subtabs()
    )
    return [
        Binding(
            descriptor.digit_shortcut,
            f"show_artifacts_digit({descriptor.digit_shortcut})",
            f"Show {descriptor.label}",
            show=False,
        )
        for descriptor in descriptors
        if descriptor.digit_shortcut is not None
    ]


def build_app_bindings(
    app_km: AppKeymaps,
    snapshot: ArtifactsDescriptorSnapshot | None = None,
) -> list[Binding]:
    """Generate the Textual ``Binding`` list from an ``AppKeymaps`` instance.

    Preserves the original binding order, descriptions, and priority flags and
    appends the non-configurable numbered Artifacts sub-tab bindings.
    """
    bindings: list[Binding] = []
    for action, desc, priority in _BINDING_META:
        key = getattr(app_km, action)
        if is_unbound_key(key):
            continue
        bindings.append(Binding(key, action, desc, show=False, priority=priority))
    bindings.extend(_artifact_subtab_bindings(snapshot))
    return bindings


def build_statistics_bindings(keymaps: StatisticsPaneKeymaps) -> list[Binding]:
    """Build instance-local bindings for the focused Statistics pane."""

    bindings: list[Binding] = []
    for action, description in _STATISTICS_BINDING_META:
        key = getattr(keymaps, action)
        if is_unbound_key(key):
            continue
        priority = action in {"select_view", "jump_to_entry", "custom_range"}
        bindings.append(
            Binding(
                key,
                action,
                description,
                show=False,
                priority=priority,
            )
        )
    return bindings


def build_config_hub_bindings(keymaps: ConfigHubKeymaps) -> list[Binding]:
    """Build instance-local bindings for the focused Config hub."""

    bindings = [
        Binding(
            "right_square_bracket",
            "cycle_subtab",
            "Next Sub-tab",
            show=False,
        ),
        Binding(
            "left_square_bracket",
            "cycle_subtab_reverse",
            "Previous Sub-tab",
            show=False,
        ),
    ]
    bindings.extend(
        Binding(
            getattr(keymaps, action),
            action,
            description,
            show=False,
        )
        for action, description in _CONFIG_HUB_BINDING_META
    )
    return bindings


def build_command_line_bindings(keymaps: CommandLineKeymaps) -> list[Binding]:
    """Build instance-local bindings for the ``:`` Command Line panel.

    Mirrors :func:`build_app_bindings`: an ``unbound`` action emits no
    binding and stays inactive. The ``hop_to_palette`` and ``history_*``
    scope members are intentionally absent — the input widget routes them
    with INSERT/NORMAL context instead of screen bindings.
    """

    return [
        Binding(
            getattr(keymaps, action),
            action,
            description,
            show=False,
        )
        for action, description in _COMMAND_LINE_BINDING_META
        if not is_unbound_key(getattr(keymaps, action))
    ]


def build_bead_note_bindings(keymaps: BeadNoteKeymaps) -> list[Binding]:
    """Build instance-local bindings for the Add note dialog."""

    return [
        Binding(getattr(keymaps, action), action, description, show=False)
        for action, description in _BEAD_NOTE_BINDING_META
        if not is_unbound_key(getattr(keymaps, action))
    ]


def build_gate_modal_bindings(keymaps: GateModalKeymaps) -> list[Binding]:
    """Build instance-local bindings for a branch-driven gate modal."""

    return [
        Binding(
            getattr(keymaps, action),
            action,
            description,
            show=False,
            priority=True,
        )
        for action, description in _GATE_BINDING_META
    ]


def build_gate_input_panel_bindings(keymaps: GateModalKeymaps) -> list[Binding]:
    """Build instance-local bindings for the gate input panel focus ring."""

    return [
        Binding(
            getattr(keymaps, action),
            action,
            description,
            show=False,
            priority=True,
        )
        for action, description in _GATE_INPUT_PANEL_BINDING_META
    ]


def build_memory_bindings(keymaps: MemoryPanelKeymaps) -> list[Binding]:
    """Build instance-local bindings for the Memory panel."""

    return [
        Binding(
            getattr(keymaps, action),
            action,
            description,
            show=False,
        )
        for action, description in _MEMORY_BINDING_META
    ]


def memory_help_bindings(
    keymaps: MemoryPanelKeymaps,
) -> list[tuple[str, str]]:
    """Return effective Memory panel keys and descriptions for help surfaces."""

    bindings: list[tuple[str, str]] = []
    for action, description in _MEMORY_BINDING_META:
        bindings.append((key_display_name(getattr(keymaps, action)), description))
        if action == "follow_link":
            bindings.append((".1-9", "Follow numbered chip"))
    return bindings


def build_snippet_bindings(keymaps: SnippetPanelKeymaps) -> list[Binding]:
    """Build instance-local bindings for the Snippets panel."""

    return [
        Binding(
            getattr(keymaps, action),
            action,
            description,
            show=False,
        )
        for action, description in _SNIPPET_BINDING_META
    ]


def snippet_help_bindings(
    keymaps: SnippetPanelKeymaps,
) -> list[tuple[str, str]]:
    """Return effective Snippets panel keys and descriptions for help surfaces."""

    return [
        (key_display_name(getattr(keymaps, action)), description)
        for action, description in _SNIPPET_BINDING_META
    ]


def build_projects_bindings(keymaps: ProjectsPaneKeymaps) -> list[Binding]:
    """Build instance-local bindings for the Projects sub-tab's own list."""

    return [
        Binding(
            getattr(keymaps, field),
            action,
            description,
            show=False,
        )
        for field, action, description in _PROJECTS_BINDING_META
    ]


def projects_help_bindings(
    keymaps: ProjectsPaneKeymaps,
) -> list[tuple[str, str]]:
    """Return effective Projects keys and descriptions for help surfaces."""

    seen: set[str] = set()
    rows: list[tuple[str, str]] = []
    for field, _action, description in (
        *_PROJECTS_BINDING_META,
        *_PROJECTS_INVENTORY_BINDING_META,
    ):
        if field in seen:
            continue
        seen.add(field)
        rows.append((key_display_name(getattr(keymaps, field)), description))
    return rows


def build_projects_inventory_bindings(keymaps: ProjectsPaneKeymaps) -> list[Binding]:
    """Build instance-local bindings shared by the Repos/Workspaces sub-tabs."""

    return [
        Binding(
            getattr(keymaps, field),
            action,
            description,
            show=False,
        )
        for field, action, description in _PROJECTS_INVENTORY_BINDING_META
    ]


def build_machines_bindings(keymaps: MachinesPaneKeymaps) -> list[Binding]:
    """Build instance-local bindings for the Admin Center Machines pane."""

    return [
        Binding(
            getattr(keymaps, field),
            action,
            description,
            show=False,
        )
        for field, action, description in _MACHINES_BINDING_META
    ]


def build_tool_runs_bindings(keymaps: ToolRunsPaneKeymaps) -> list[Binding]:
    """Build instance-local bindings for the Admin Center Tools pane."""

    return [
        Binding(
            getattr(keymaps, field),
            action,
            description,
            show=False,
        )
        for field, action, description in _TOOL_RUNS_BINDING_META
    ]


def tool_runs_help_bindings(
    keymaps: ToolRunsPaneKeymaps,
) -> list[tuple[str, str]]:
    """Return effective Tools keys and descriptions for help surfaces."""

    return [
        (key_display_name(getattr(keymaps, field)), description)
        for field, _action, description in _TOOL_RUNS_BINDING_META
    ]


def build_gate_numbered_branch_bindings() -> list[Binding]:
    """Build fixed, modal-scoped digit selectors for gate branches."""

    return [
        Binding(
            key,
            f"submit_numbered_branch({branch_index})",
            f"Submit branch {key}",
            show=False,
        )
        for branch_index, key in enumerate(_GATE_NUMBERED_BRANCH_KEYS)
    ]


def statistics_help_bindings(
    keymaps: StatisticsPaneKeymaps,
) -> list[tuple[str, str]]:
    """Return effective Statistics keys and descriptions for help surfaces."""

    return [
        (key_display_name(getattr(keymaps, action)), description)
        for action, description in _STATISTICS_BINDING_META
    ]
