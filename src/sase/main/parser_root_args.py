"""Root parser type and argv normalization helpers."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Iterable, Sequence
from typing import Any, TypeVar, overload

from .bead_verb_hints import bead_verb_hint
from .global_options import (
    DISABLE_FEATURE_OPTION_STRINGS,
    ENABLE_FEATURE_OPTION_STRINGS,
    PRINT_COMMAND_OPTION_STRINGS,
)

_NamespaceT = TypeVar("_NamespaceT")

_OBSOLETE_DETACHED_PROC_MESSAGE = (
    "all procs are detached; remove --detached (use --session none for no attribution)."
)
_PROC_ALIASES = frozenset({"proc", "task"})
_PROC_SUBCOMMANDS_WITH_LEGACY_DETACHED = frozenset({"list", "run"})

_BEAD_NOTE_VALUE_OPTIONS = frozenset(
    {
        "-a",
        "--author",
        "-e",
        "--edit",
        "-x",
        "--remove",
    }
)
_BEAD_NOTE_FLAGS = frozenset({"-i", "--interrupt"})
_GLOBAL_VALUE_OPTIONS = frozenset(
    (*ENABLE_FEATURE_OPTION_STRINGS, *DISABLE_FEATURE_OPTION_STRINGS)
)
_GLOBAL_BOOLEAN_OPTIONS = frozenset(
    PRINT_COMMAND_OPTION_STRINGS,
)

_VALIDATION_FORMATTER: argparse.HelpFormatter | None = None


def shared_validation_formatter() -> argparse.HelpFormatter:
    """Return one colorless formatter for construction-time help checks."""
    global _VALIDATION_FORMATTER
    formatter = _VALIDATION_FORMATTER
    if formatter is None:
        formatter = argparse.HelpFormatter(prog="sase")
        set_color = getattr(formatter, "_set_color", None)
        if callable(set_color):
            set_color(False)
        _VALIDATION_FORMATTER = formatter
    return formatter


class SaseArgumentParser(argparse.ArgumentParser):
    """Root parser with cross-option validation that argparse cannot express."""

    def _get_validation_formatter(self) -> argparse.HelpFormatter:
        """Reuse one colorless formatter while constructing the command tree.

        Python 3.14 validates every help string through a per-parser formatter
        whose ``_set_color`` path dominates ``create_parser``. Validation only
        interpolates help templates, so a shared colorless formatter is enough.
        ``format_help`` still uses ``_get_formatter`` and keeps TTY color.
        """
        return shared_validation_formatter()

    @overload
    def parse_args(
        self,
        args: Iterable[str] | None = ...,
        namespace: None = ...,
    ) -> argparse.Namespace: ...

    @overload
    def parse_args(
        self,
        args: Iterable[str] | None,
        namespace: _NamespaceT,
    ) -> _NamespaceT: ...

    @overload
    def parse_args(self, *, namespace: _NamespaceT) -> _NamespaceT: ...

    def parse_args(
        self,
        args: Iterable[str] | None = None,
        namespace: Any = None,
    ) -> Any:
        raw_args = list(sys.argv[1:] if args is None else args)
        raw_args = normalize_bead_note_args(raw_args)
        if uses_obsolete_detached_proc_option(raw_args):
            self.exit(2, f"{_OBSOLETE_DETACHED_PROC_MESSAGE}\n")
        verb_hint = bead_verb_hint(raw_args, root_command_index(raw_args))
        if verb_hint is not None:
            self.exit(2, verb_hint)
        parsed, unknown = super().parse_known_args(raw_args, namespace)
        if unknown:
            if is_bead_note_args(parsed):
                parsed.text.extend(unknown)
            else:
                self.error(f"unrecognized arguments: {' '.join(unknown)}")
        if (
            getattr(parsed, "command", None) == "agent"
            and getattr(parsed, "agent_subcommand", None) == "sync"
            and getattr(parsed, "refresh", False)
            and not getattr(parsed, "check", False)
        ):
            self.error("sase agent sync --refresh requires --check")
        if (
            getattr(parsed, "command", None) == "agent"
            and getattr(parsed, "agent_subcommand", None) == "sync"
            and getattr(parsed, "check", False)
        ):
            for flag, attribute in (
                ("--apply", "apply"),
                ("--drop-retired", "drop_retired"),
                ("--repair-digests", "repair_digests"),
                ("--repair-manifest", "repair_manifest"),
                ("--repair-planner-scopes", "repair_planner_scopes"),
                ("--repair-revisions", "repair_revisions"),
                ("--repair-states", "repair_states"),
                ("--retry-key", "retry_key"),
                ("--retry-quarantined", "retry_quarantined"),
                ("--retry-retired", "retry_retired"),
            ):
                if getattr(parsed, attribute, False):
                    self.error(f"sase agent sync {flag} cannot be used with --check")
            if getattr(parsed, "state_after", None) is not None:
                self.error("sase agent sync --state-after cannot be used with --check")
            if getattr(parsed, "state_limit", None) is not None:
                self.error("sase agent sync --state-limit cannot be used with --check")
        if (
            getattr(parsed, "command", None) == "agent"
            and getattr(parsed, "agent_subcommand", None) == "sync"
            and getattr(parsed, "retry_retired", False)
        ):
            if not getattr(parsed, "project", None):
                self.error("sase agent sync --retry-retired requires --project")
            for flag, attribute in (
                ("--apply", "apply"),
                ("--drop-retired", "drop_retired"),
                ("--repair-digests", "repair_digests"),
                ("--repair-manifest", "repair_manifest"),
                ("--repair-planner-scopes", "repair_planner_scopes"),
                ("--repair-revisions", "repair_revisions"),
                ("--repair-states", "repair_states"),
            ):
                if getattr(parsed, attribute, False):
                    self.error(
                        f"sase agent sync --retry-retired cannot be used with {flag}"
                    )
            if getattr(parsed, "state_after", None) is not None:
                self.error(
                    "sase agent sync --retry-retired cannot be used with --state-after"
                )
            if getattr(parsed, "state_limit", None) is not None:
                self.error(
                    "sase agent sync --retry-retired cannot be used with --state-limit"
                )
        if (
            getattr(parsed, "command", None) == "agent"
            and getattr(parsed, "agent_subcommand", None) == "sync"
        ):
            retry_limit = getattr(parsed, "retry_limit", None)
            retry_error_classes = getattr(parsed, "retry_error_class", ())
            retry_requested = bool(
                getattr(parsed, "retry_quarantined", False)
                or getattr(parsed, "retry_retired", False)
            )
            if retry_error_classes and retry_limit is None:
                self.error("sase agent sync --retry-error-class requires --retry-limit")
            retry_key = getattr(parsed, "retry_key", None)
            if retry_key is not None:
                if retry_limit != 1:
                    self.error("sase agent sync --retry-key requires --retry-limit 1")
                if not retry_requested:
                    self.error(
                        "sase agent sync --retry-key requires "
                        "--retry-quarantined or --retry-retired"
                    )
                if len(getattr(parsed, "project", ())) != 1:
                    self.error(
                        "sase agent sync --retry-key requires exactly one --project"
                    )
            if retry_limit is not None:
                if not retry_requested:
                    self.error(
                        "sase agent sync --retry-limit requires "
                        "--retry-quarantined or --retry-retired"
                    )
                projects = getattr(parsed, "project", ())
                if len(projects) != 1:
                    self.error(
                        "sase agent sync --retry-limit requires exactly one --project"
                    )
                for flag, attribute in (
                    ("--apply", "apply"),
                    ("--check", "check"),
                    ("--refresh", "refresh"),
                    ("--drop-retired", "drop_retired"),
                    ("--repair-digests", "repair_digests"),
                    ("--repair-manifest", "repair_manifest"),
                    ("--repair-planner-scopes", "repair_planner_scopes"),
                    ("--repair-revisions", "repair_revisions"),
                    ("--repair-states", "repair_states"),
                ):
                    if getattr(parsed, attribute, False):
                        self.error(
                            f"sase agent sync --retry-limit cannot be used with {flag}"
                        )
                if getattr(parsed, "state_after", None) is not None:
                    self.error(
                        "sase agent sync --retry-limit cannot be used with "
                        "--state-after"
                    )
                if getattr(parsed, "state_limit", None) is not None:
                    self.error(
                        "sase agent sync --retry-limit cannot be used with "
                        "--state-limit"
                    )
            repair_revisions = getattr(parsed, "repair_revisions", False)
            repair_states = getattr(parsed, "repair_states", False)
            repair_planner_scopes = getattr(parsed, "repair_planner_scopes", False)
            if getattr(parsed, "apply", False) and not (
                repair_revisions or repair_states or repair_planner_scopes
            ):
                self.error(
                    "sase agent sync --apply requires --repair-revisions, "
                    "--repair-planner-scopes, or --repair-states"
                )
            if repair_revisions:
                projects = getattr(parsed, "project", ())
                if len(projects) != 1:
                    self.error(
                        "sase agent sync --repair-revisions requires exactly "
                        "one --project"
                    )
                for flag, attribute in (
                    ("--check", "check"),
                    ("--refresh", "refresh"),
                    ("--drop-retired", "drop_retired"),
                    ("--repair-digests", "repair_digests"),
                    ("--repair-manifest", "repair_manifest"),
                    ("--repair-planner-scopes", "repair_planner_scopes"),
                    ("--repair-states", "repair_states"),
                    ("--retry-error-class", "retry_error_class"),
                    ("--retry-key", "retry_key"),
                    ("--retry-limit", "retry_limit"),
                    ("--retry-quarantined", "retry_quarantined"),
                    ("--retry-retired", "retry_retired"),
                ):
                    if getattr(parsed, attribute, False):
                        self.error(
                            "sase agent sync --repair-revisions cannot be used "
                            f"with {flag}"
                        )
                if getattr(parsed, "state_after", None) is not None:
                    self.error(
                        "sase agent sync --repair-revisions cannot be used "
                        "with --state-after"
                    )
                if getattr(parsed, "state_limit", None) is not None:
                    self.error(
                        "sase agent sync --repair-revisions cannot be used "
                        "with --state-limit"
                    )
            if repair_states:
                projects = getattr(parsed, "project", ())
                if len(projects) != 1:
                    self.error(
                        "sase agent sync --repair-states requires exactly one --project"
                    )
                for flag, attribute in (
                    ("--check", "check"),
                    ("--refresh", "refresh"),
                    ("--drop-retired", "drop_retired"),
                    ("--repair-digests", "repair_digests"),
                    ("--repair-manifest", "repair_manifest"),
                    ("--repair-planner-scopes", "repair_planner_scopes"),
                    ("--repair-revisions", "repair_revisions"),
                    ("--retry-error-class", "retry_error_class"),
                    ("--retry-key", "retry_key"),
                    ("--retry-limit", "retry_limit"),
                    ("--retry-quarantined", "retry_quarantined"),
                    ("--retry-retired", "retry_retired"),
                ):
                    if getattr(parsed, attribute, False):
                        self.error(
                            "sase agent sync --repair-states cannot be used "
                            f"with {flag}"
                        )
            else:
                if getattr(parsed, "state_after", None) is not None:
                    self.error("sase agent sync --state-after requires --repair-states")
                if getattr(parsed, "state_limit", None) is not None:
                    self.error("sase agent sync --state-limit requires --repair-states")
            if repair_planner_scopes:
                projects = getattr(parsed, "project", ())
                if len(projects) != 1:
                    self.error(
                        "sase agent sync --repair-planner-scopes requires "
                        "exactly one --project"
                    )
                for flag, attribute in (
                    ("--check", "check"),
                    ("--refresh", "refresh"),
                    ("--drop-retired", "drop_retired"),
                    ("--repair-digests", "repair_digests"),
                    ("--repair-manifest", "repair_manifest"),
                    ("--repair-revisions", "repair_revisions"),
                    ("--repair-states", "repair_states"),
                    ("--retry-error-class", "retry_error_class"),
                    ("--retry-key", "retry_key"),
                    ("--retry-limit", "retry_limit"),
                    ("--retry-quarantined", "retry_quarantined"),
                    ("--retry-retired", "retry_retired"),
                ):
                    if getattr(parsed, attribute, False):
                        self.error(
                            "sase agent sync --repair-planner-scopes cannot be "
                            f"used with {flag}"
                        )
                if getattr(parsed, "state_after", None) is not None:
                    self.error(
                        "sase agent sync --repair-planner-scopes cannot be "
                        "used with --state-after"
                    )
                if getattr(parsed, "state_limit", None) is not None:
                    self.error(
                        "sase agent sync --repair-planner-scopes cannot be "
                        "used with --state-limit"
                    )
        if (
            getattr(parsed, "command", None) == "init"
            and getattr(parsed, "json", False)
            and not getattr(parsed, "check", False)
        ):
            self.error("sase init --json requires --check")
        return parsed


def is_bead_note_args(parsed: argparse.Namespace) -> bool:
    return (
        getattr(parsed, "command", None) == "bead"
        and getattr(parsed, "bead_subcommand", None) == "note"
        and isinstance(getattr(parsed, "text", None), list)
    )


def normalize_bead_note_args(argv: list[str]) -> list[str]:
    """Let ``sase bead note`` text appear after its option flags.

    ``argparse`` does not intermix a ``nargs="*"`` positional with options
    under subparsers, so collect the known note flags and move free-form text
    before them.  The parser still owns validation and help rendering.
    """

    command_index = root_command_index(argv)
    if command_index is None or argv[command_index : command_index + 2] != [
        "bead",
        "note",
    ]:
        return argv

    id_index = command_index + 2
    if len(argv) <= id_index:
        return argv

    prefix = argv[: id_index + 1]
    rest = argv[id_index + 1 :]
    text: list[str] = []
    options: list[str] = []
    force_text = False
    index = 0
    while index < len(rest):
        token = rest[index]
        if force_text:
            text.append(token)
            index += 1
            continue
        if token == "--":
            force_text = True
            index += 1
            continue
        if token in _BEAD_NOTE_FLAGS:
            options.append(token)
            index += 1
            continue
        option_name = token.split("=", 1)[0]
        if option_name in _BEAD_NOTE_VALUE_OPTIONS:
            options.append(token)
            if "=" not in token and index + 1 < len(rest):
                options.append(rest[index + 1])
                index += 2
            else:
                index += 1
            continue
        text.append(token)
        index += 1
    return [*prefix, *text, *options]


def root_command_index(argv: Sequence[str]) -> int | None:
    index = 0
    while index < len(argv):
        token = argv[index]
        if token == "--":
            return index
        next_index = _next_root_option_index(argv, index)
        if next_index is None:
            return index
        index = next_index
    return None


def _next_root_option_index(argv: Sequence[str], index: int) -> int | None:
    token = argv[index]
    if token in _GLOBAL_BOOLEAN_OPTIONS:
        return index + 1
    if token.startswith("--print-command="):
        return None
    if token in _GLOBAL_VALUE_OPTIONS:
        value_index = index + 1
        if value_index >= len(argv) or argv[value_index] == "--":
            return None
        return value_index + 1
    if token.startswith("--enable-feature=") or token.startswith("--disable-feature="):
        return index + 1 if token.split("=", 1)[1] else None
    if not token.startswith("-") or token.startswith("--") or len(token) < 2:
        return None
    if token[1] in {"f", "F"}:
        return index + 1
    if token[1] != "p":
        return None

    cursor = 1
    while cursor < len(token):
        flag = token[cursor]
        if flag == "p":
            cursor += 1
            if cursor < len(token) and token[cursor] in {"=", "-"}:
                return None
            continue
        if flag in {"f", "F"}:
            if cursor + 1 < len(token):
                return index + 1
            value_index = index + 1
            if value_index >= len(argv) or argv[value_index] == "--":
                return None
            return value_index + 1
        return None
    return index + 1


def uses_obsolete_detached_proc_option(argv: Sequence[str]) -> bool:
    """Return whether proc/task argv uses the retired detached selector."""
    if not argv or argv[0] not in _PROC_ALIASES:
        return False

    subcommand = "list"
    option_start = 1
    if len(argv) > 1 and not argv[1].startswith("-"):
        subcommand = argv[1]
        option_start = 2
    if subcommand not in _PROC_SUBCOMMANDS_WITH_LEGACY_DETACHED:
        return False

    try:
        option_end = argv.index("--", option_start)
    except ValueError:
        option_end = len(argv)
    return any(token in {"-d", "--detached"} for token in argv[option_start:option_end])
