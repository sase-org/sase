"""Dataclasses for prefix-key modes."""

from dataclasses import dataclass, field


@dataclass
class ModeKeymaps:
    """Generic container for a prefix-key mode."""

    prefix: str = ""
    keys: dict[str, str | dict[str, str]] = field(default_factory=dict)


@dataclass
class FoldModeKeymaps(ModeKeymaps):
    """Typed fields for the built-in fold mode."""

    prefix: str = "z"
    keys: dict[str, str | dict[str, str]] = field(
        default_factory=lambda: {
            "cycle_stitches": "c",
            "cycle_hooks": "h",
            "cycle_mentors": "m",
            "cycle_timestamps": "t",
            "cycle_deltas": "d",
            "toggle_stitches": "C",
            "toggle_hooks": "H",
            "toggle_mentors": "M",
            "toggle_timestamps": "T",
            "toggle_deltas": "D",
            "cycle_all": "z",
            "toggle_all": "Z",
            "expand_all_groups": "L",
            "set_level_1": "1",
            "set_level_2": "2",
            "set_level_3": "3",
            "agents": {
                "cycle_level": "z",
                "toggle_all": "Z",
                "cycle_section": "a",
                "toggle_section": "A",
                "set_level_1": "1",
                "set_level_2": "2",
                "set_level_3": "3",
                "set_level_4": "4",
            },
        }
    )


@dataclass
class CopyModeKeymaps(ModeKeymaps):
    """Typed fields for the built-in copy mode (nested per-tab keys)."""

    prefix: str = "percent_sign"
    keys: dict[str, str | dict[str, str]] = field(
        default_factory=lambda: {
            "patches": {
                "raw": "percent_sign",
                "with_snapshot": "exclamation_mark",
                "bug": "b",
                "pr_number": "c",
                "name": "n",
                "link": "l",
                "spec": "p",
                "reference": "at",
                "snapshot": "s",
            },
            "artifacts_stitches": {
                "sha": "percent_sign",
                "reference": "at",
                "handoff": "exclamation_mark",
                "message": "m",
                "repo_sha": "r",
                "plan": "p",
                "link": "l",
                "json": "J",
                "snapshot": "s",
            },
            "artifacts_plans": {
                "bead_id": "percent_sign",
                "reference": "at",
                "handoff": "exclamation_mark",
                "design": "d",
                "path": "p",
                "title": "t",
                "body": "b",
                "link": "l",
                "json": "J",
                "snapshot": "s",
            },
            "artifacts_documents": {
                "reference": "at",
                "handoff": "exclamation_mark",
                "path": "p",
                "title": "t",
                "body": "b",
                "link": "l",
                "json": "J",
                "snapshot": "s",
            },
            "artifacts_beads": {
                "id": "percent_sign",
                "reference": "at",
                "handoff": "exclamation_mark",
                "title": "t",
                "body": "b",
                "design": "d",
                "link": "l",
                "json": "J",
                "snapshot": "s",
                "bug": "u",
            },
            "artifacts_other": {
                "contents": "percent_sign",
                "reference": "at",
                "link": "L",
                "handoff": "exclamation_mark",
                "path": "p",
                "source": "o",
                "label": "l",
                "json": "j",
                "snapshot": "s",
            },
            "agents": {
                "chat": "c",
                "file_path": "E",
                "name": "n",
                "prompt": "p",
                "reference": "at",
                "handoff": "exclamation_mark",
                "link": "l",
                "json": "j",
                "artifacts_dir": "d",
                "tool_run_id": "r",
                "snapshot": "s",
            },
            "artifacts_agents": {
                "reference": "at",
                "handoff": "exclamation_mark",
                "name": "n",
                "link": "l",
                "path": "p",
                "chat": "c",
                "prompt": "P",
                "json": "j",
                "snapshot": "s",
            },
            "axe": {
                "visible": "o",
                "full": "O",
                "snapshot": "s",
            },
        }
    )


@dataclass
class LeaderModeKeymaps(ModeKeymaps):
    """Typed fields for the built-in leader mode."""

    prefix: str = "comma"
    keys: dict[str, str | dict[str, str]] = field(
        default_factory=lambda: {
            "repeat_last": "comma",
            "search_forward": "slash",
            "run_cmd": "exclamation_mark",
            "runners": "R",
            "capacity_inspector": "l",
            "reboot_details": "b",
            "revert_agent": "r",
            "kill_mentors": "M",
            "review_mentors": "C",
            "agent_home": "h",
            "agent_from_cl": "space",
            "collapse_fold_by_hint": "H",
            "jump_to_next_unread_done_agent": "j",
            "jump_to_next_stopped_agent": "J",
            "hijack_agent": "k",
            "add_bead_note": "n",
            "view_bead": "v",
            "full_history_refresh": "y",
            "mark_all_unread_done_agents_read": "u",
            "kill_and_edit": "x",
            "kill_and_edit_last": "X",
            "clear_comments": "c",
            "open_prompt_stash": "at",
            "prompt_history": "full_stop",
            "prompt_history_edit_first": "ctrl+g",
            "prompt_history_cancelled": "greater_than_sign",
            "agent_run_log": "A",
            "models_panel": "m",
            "update_sase": "U",
            "update_everything": "E",
            "capture_agents_repro": "B",
            "toggle_agents_repro_checks": "T",
            "jump_to_last_error": "L",
            "toggle_agents_archive": "a",
        }
    )


@dataclass
class BangModeKeymaps(ModeKeymaps):
    """Typed fields for the built-in bang mode."""

    prefix: str = "exclamation_mark"
    keys: dict[str, str | dict[str, str]] = field(
        default_factory=lambda: {
            "run_cmd": "exclamation_mark",
            "toggle_axe": "x",
            "toggle_service_enablement": "e",
            "mark_pr_origin": "o",
            "start_rewind": "R",
        }
    )


@dataclass
class BeadIssueModeKeymaps(ModeKeymaps):
    """Typed fields for the Beads external-issue mode."""

    prefix: str = "b"
    keys: dict[str, str | dict[str, str]] = field(
        default_factory=lambda: {
            "view": "v",
            "edit": "e",
            "toggle_state": "s",
            "copy_url": "u",
            "attach": "a",
            "create": "c",
        }
    )


# Map of built-in mode names to their typed dataclass constructors.
_BUILTIN_MODE_CLASSES: dict[str, type[ModeKeymaps]] = {
    "fold_mode": FoldModeKeymaps,
    "copy_mode": CopyModeKeymaps,
    "leader_mode": LeaderModeKeymaps,
    "bang_mode": BangModeKeymaps,
    "bead_issue_mode": BeadIssueModeKeymaps,
}

BUILTIN_MODE_NAMES: frozenset[str] = frozenset(_BUILTIN_MODE_CLASSES)
