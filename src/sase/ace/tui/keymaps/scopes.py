"""Load keymaps whose bindings are scoped to focused TUI widgets."""

import logging
from collections.abc import Callable
from dataclasses import fields
from typing import Any

from sase.ace.tui.keymaps.defaults import (
    load_builtin_bead_note_defaults,
    load_builtin_command_line_defaults,
    load_builtin_config_defaults,
    load_builtin_gate_defaults,
    load_builtin_machines_defaults,
    load_builtin_memory_defaults,
    load_builtin_projects_defaults,
    load_builtin_prompt_completion_defaults,
    load_builtin_snippets_defaults,
    load_builtin_statistics_defaults,
    load_builtin_tool_runs_defaults,
)
from sase.ace.tui.keymaps.app_keymaps import (
    BeadNoteKeymaps,
    CommandLineKeymaps,
    ConfigHubKeymaps,
    GateModalKeymaps,
    MachinesPaneKeymaps,
    MemoryPanelKeymaps,
    ProjectsPaneKeymaps,
    PromptCompletionKeymaps,
    SnippetPanelKeymaps,
    StatisticsPaneKeymaps,
    ToolRunsPaneKeymaps,
)
from sase.ace.tui.keymaps.key_validation import (
    canonicalize_key_binding,
    is_unbound_key,
    is_valid_key,
    normalize_key_binding,
    split_key_alternatives,
)

log = logging.getLogger(__name__)

# Memory keeps ``.`` (``full_stop``) as the fixed numbered-link prefix. An
# override that assigns it to a configurable action is reverted so it cannot
# shadow or be shadowed by that prefix. Snippets is not reserved.
_NUMBERED_LINK_RESERVED_KEYS = frozenset({"full_stop"})

# The composer gives these keys a fixed meaning while a completion menu is open,
# such as accept, move, submit, and dismiss, so the add key cannot take them.
_COMPLETION_MENU_RESERVED_KEYS = frozenset(
    {
        "ctrl+c",
        "ctrl+f",
        "ctrl+g",
        "ctrl+k",
        "ctrl+l",
        "ctrl+n",
        "ctrl+p",
        "ctrl+r",
        "ctrl+right_square_bracket",
        "ctrl+s",
        "down",
        "enter",
        "escape",
        "up",
    }
)

# The Add note dialog always saves and closes with these.
_BEAD_NOTE_RESERVED_KEYS = frozenset({"ctrl+s", "escape"})


def _load_scope_keymaps(
    keymaps_cfg: dict[str, Any],
    *,
    scope: str,
    dataclass_type: type[Any],
    defaults: dict[str, str],
    pre_step: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    reserved_keys: frozenset[str] = frozenset(),
) -> Any:
    """Load and validate one focused-pane binding scope.

    Shared by every scope with a dataclass, a bundled-defaults loader, and a
    ``ace.keymaps.<scope>`` config section: unknown-action warnings, per-field
    canonicalization, invalid-key revert, reserved-key revert, and
    duplicate-key revert all behave identically across scopes. ``pre_step``
    runs on the raw overrides mapping before extras are computed, for
    scope-specific migrations (e.g. the gate scope's ``activate_control``
    deprecation shim). ``reserved_keys`` names Textual keys a user override
    may not bind; those fields fall back to the bundled default.
    """

    field_names = {field.name for field in fields(dataclass_type)}
    missing = sorted(field_names - set(defaults))
    if missing:
        raise ValueError(
            f"default_config.yml missing {scope} keymaps: "
            f"{', '.join(missing)}. Add these under ace.keymaps.{scope}."
        )

    raw_overrides = keymaps_cfg.get(scope, {})
    overrides = raw_overrides if isinstance(raw_overrides, dict) else {}
    if overrides:
        from sase.legacy_xprompt_syntax import normalize_keymap_actions

        overrides = normalize_keymap_actions(
            overrides,
            source=f"ace.keymaps.{scope}",
        )
    if pre_step is not None:
        overrides = pre_step(overrides)
    extra = sorted(set(overrides) - field_names)
    if extra:
        log.warning(
            "Unknown %s keymap action(s) in config (ignored): %s",
            scope,
            ", ".join(extra),
        )

    values = {
        name: canonicalize_key_binding(overrides[name])
        if isinstance(overrides.get(name), str)
        else defaults[name]
        for name in field_names
    }
    user_overridden = {name for name in field_names if values[name] != defaults[name]}

    for name in sorted(user_overridden):
        key = values[name]
        if not is_valid_key(key):
            log.warning(
                "Invalid key %r for %s action %r; reverting to default %r",
                key,
                scope,
                name,
                defaults[name],
            )
            values[name] = defaults[name]
            user_overridden.discard(name)
            continue
        values[name] = normalize_key_binding(key)
        if reserved_keys and any(
            part in reserved_keys for part in split_key_alternatives(values[name])
        ):
            log.warning(
                "Reserved key %r for %s action %r; reverting to default %r",
                values[name],
                scope,
                name,
                defaults[name],
            )
            values[name] = defaults[name]
            user_overridden.discard(name)

    key_to_actions: dict[str, list[str]] = {}
    for name, key_value in values.items():
        if is_unbound_key(key_value):
            continue
        for key_part in split_key_alternatives(key_value):
            key_to_actions.setdefault(key_part, []).append(name)
    for key_value, actions in key_to_actions.items():
        if len(actions) <= 1:
            continue
        for name in [action for action in actions if action in user_overridden]:
            log.warning(
                "Duplicate %s key %r: action %r conflicts with %s; "
                "reverting to default %r",
                scope,
                key_value,
                name,
                [action for action in actions if action != name],
                defaults[name],
            )
            values[name] = defaults[name]

    return dataclass_type(**values)


def _migrate_gate_legacy_activate_control(
    overrides: dict[str, Any],
) -> dict[str, Any]:
    """Fold the retired ``activate_control`` gate override into ``submit_primary``."""

    legacy_activate = overrides.get("activate_control")
    if not isinstance(legacy_activate, str):
        return overrides

    migrated = dict(overrides)
    if "submit_primary" not in migrated:
        migrated["submit_primary"] = legacy_activate
        log.warning(
            "Gate keymap action 'activate_control' is deprecated; treating it "
            "as 'submit_primary'"
        )
    else:
        log.warning(
            "Gate keymap action 'activate_control' is deprecated and ignored "
            "because 'submit_primary' is configured"
        )
    migrated.pop("activate_control", None)
    return migrated


def load_statistics_keymaps(keymaps_cfg: dict[str, Any]) -> StatisticsPaneKeymaps:
    """Load and validate the focused Statistics-pane binding scope."""

    return _load_scope_keymaps(
        keymaps_cfg,
        scope="statistics",
        dataclass_type=StatisticsPaneKeymaps,
        defaults=load_builtin_statistics_defaults(),
    )


def load_config_keymaps(keymaps_cfg: dict[str, Any]) -> ConfigHubKeymaps:
    """Load and validate the focused Admin Center Config binding scope."""

    return _load_scope_keymaps(
        keymaps_cfg,
        scope="config",
        dataclass_type=ConfigHubKeymaps,
        defaults=load_builtin_config_defaults(),
    )


def load_command_line_keymaps(keymaps_cfg: dict[str, Any]) -> CommandLineKeymaps:
    """Load and validate the Command Line panel binding scope."""

    return _load_scope_keymaps(
        keymaps_cfg,
        scope="command_line",
        dataclass_type=CommandLineKeymaps,
        defaults=load_builtin_command_line_defaults(),
    )


def load_prompt_completion_keymaps(
    keymaps_cfg: dict[str, Any],
) -> PromptCompletionKeymaps:
    """Load and validate the composer's project/model completion-menu scope."""

    return _load_scope_keymaps(
        keymaps_cfg,
        scope="prompt_completion",
        dataclass_type=PromptCompletionKeymaps,
        defaults=load_builtin_prompt_completion_defaults(),
        reserved_keys=_COMPLETION_MENU_RESERVED_KEYS,
    )


def load_bead_note_keymaps(keymaps_cfg: dict[str, Any]) -> BeadNoteKeymaps:
    """Load and validate the Add note dialog binding scope."""

    return _load_scope_keymaps(
        keymaps_cfg,
        scope="bead_note",
        dataclass_type=BeadNoteKeymaps,
        defaults=load_builtin_bead_note_defaults(),
        reserved_keys=_BEAD_NOTE_RESERVED_KEYS,
    )


def load_gate_keymaps(keymaps_cfg: dict[str, Any]) -> GateModalKeymaps:
    """Load and validate the focused gate-modal binding scope."""

    return _load_scope_keymaps(
        keymaps_cfg,
        scope="gate",
        dataclass_type=GateModalKeymaps,
        defaults=load_builtin_gate_defaults(),
        pre_step=_migrate_gate_legacy_activate_control,
    )


def load_memory_keymaps(keymaps_cfg: dict[str, Any]) -> MemoryPanelKeymaps:
    """Load and validate the focused Memory-panel binding scope."""

    return _load_scope_keymaps(
        keymaps_cfg,
        scope="memory",
        dataclass_type=MemoryPanelKeymaps,
        defaults=load_builtin_memory_defaults(),
        reserved_keys=_NUMBERED_LINK_RESERVED_KEYS,
    )


def load_snippets_keymaps(keymaps_cfg: dict[str, Any]) -> SnippetPanelKeymaps:
    """Load and validate the focused Snippets-panel binding scope."""

    return _load_scope_keymaps(
        keymaps_cfg,
        scope="snippets",
        dataclass_type=SnippetPanelKeymaps,
        defaults=load_builtin_snippets_defaults(),
    )


def load_projects_keymaps(keymaps_cfg: dict[str, Any]) -> ProjectsPaneKeymaps:
    """Load and validate the focused Admin Center Projects binding scope."""

    return _load_scope_keymaps(
        keymaps_cfg,
        scope="projects",
        dataclass_type=ProjectsPaneKeymaps,
        defaults=load_builtin_projects_defaults(),
    )


def load_machines_keymaps(keymaps_cfg: dict[str, Any]) -> MachinesPaneKeymaps:
    """Load and validate the focused Admin Center Machines binding scope."""

    return _load_scope_keymaps(
        keymaps_cfg,
        scope="machines",
        dataclass_type=MachinesPaneKeymaps,
        defaults=load_builtin_machines_defaults(),
    )


def load_tool_runs_keymaps(keymaps_cfg: dict[str, Any]) -> ToolRunsPaneKeymaps:
    """Load and validate the focused Admin Center Tools binding scope."""

    return _load_scope_keymaps(
        keymaps_cfg,
        scope="tool_runs",
        dataclass_type=ToolRunsPaneKeymaps,
        defaults=load_builtin_tool_runs_defaults(),
    )
