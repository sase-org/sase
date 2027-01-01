"""Context serialization for chop scripts.

Provides dataclasses and helpers for passing context to external chop
scripts via JSON files.  The lumberjack writes a context file before
launching a script and the script reads it to discover its environment.
"""

import json
import os
import tempfile
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any

from sase.ace.patch import (
    Patch,
    CommentEntry,
    CommitEntry,
    HookEntry,
    HookStatusLine,
    MentorEntry,
    MentorStatusLine,
)
from sase.core.axe_chop_facade import supports_undecided_result
from sase.core.state_write_guard import best_effort_test_state_write_allowed


@dataclass
class ChopScriptContext:
    """JSON-serializable context passed to an external chop script."""

    max_hook_runners: int
    max_agent_runners: int
    zombie_timeout_seconds: int
    query: str
    lumberjack_name: str
    state_dir: str
    all_patches_file: str
    filtered_patches_file: str
    routine_name: str = ""
    verbose_lumberjack_diagnostics: bool = False
    verbose_routine_diagnostics: bool | None = None
    source: str = "scheduled"
    dry_run: bool = False
    result_file: str = ""
    target: dict[str, Any] | None = None
    vars: dict[str, Any] | None = None
    #: Findings of a standing job that no run may work on for now.
    set_aside: list[str] = field(default_factory=list)
    #: The runner understands an ``undecided`` result. An older one does not say so.
    accepts_undecided: bool = False

    def __post_init__(self) -> None:
        if self.routine_name and self.routine_name != self.lumberjack_name:
            raise ValueError(
                "conflicting job context aliases: lumberjack_name and "
                "routine_name differ"
            )
        if not self.routine_name:
            self.routine_name = self.lumberjack_name
        if self.verbose_routine_diagnostics is None:
            self.verbose_routine_diagnostics = self.verbose_lumberjack_diagnostics
        elif self.verbose_routine_diagnostics != self.verbose_lumberjack_diagnostics:
            raise ValueError(
                "conflicting job context aliases: verbose_lumberjack_diagnostics "
                "and verbose_routine_diagnostics differ"
            )


def _atomic_json_write(data: object, path: str) -> None:
    """Write JSON data atomically using write-to-temp-then-rename.

    Prevents readers from seeing partial/corrupted JSON when multiple
    processes access the same file concurrently.
    """
    target = Path(path)
    if not best_effort_test_state_write_allowed(target, category="axe-chop-state"):
        return
    parent = target.parent
    parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=str(parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp_path, path)
    except BaseException:
        os.unlink(tmp_path)
        raise


def write_chop_context(ctx: ChopScriptContext, path: str) -> None:
    """Write a ChopScriptContext to a JSON file.

    Creates parent directories if they don't exist.

    Args:
        ctx: The context to serialize.
        path: Destination file path.
    """
    _atomic_json_write(asdict(ctx), path)


def read_chop_context(path: str) -> ChopScriptContext:
    """Read a ChopScriptContext from a JSON file.

    Args:
        path: Source file path.

    Returns:
        Deserialized ChopScriptContext.
    """
    with open(path) as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError(f"job context must be a JSON object: {path}")
    _normalize_context_aliases(data)
    known_fields = {item.name for item in fields(ChopScriptContext)}
    filtered = {key: value for key, value in data.items() if key in known_fields}
    return ChopScriptContext(**filtered)


def prepare_chop_run_context(
    context_file: str,
    *,
    result_file: str,
    destination: str,
    source: str = "scheduled",
    dry_run: bool = False,
    target: dict[str, Any] | None = None,
    vars: dict[str, Any] | None = None,
    set_aside: list[str] | None = None,
) -> str:
    """Copy a shared tick context and add this run's result-file path.

    Scheduled chops share one read-only tick context. Each invocation gets a
    private copy so concurrent scripts cannot race while the runner mirrors
    ``SASE_CHOP_RESULT_FILE`` into the context document.
    """
    source_path = Path(context_file)
    if not source_path.is_file():
        return context_file
    with source_path.open(encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError(f"job context must be a JSON object: {context_file}")
    _normalize_context_aliases(data)
    data["result_file"] = result_file
    data["source"] = source
    data["dry_run"] = dry_run
    data["target"] = dict(target or {})
    data["vars"] = dict(vars or {})
    data["accepts_undecided"] = supports_undecided_result()
    if set_aside is not None:
        data["set_aside"] = list(set_aside)
    _atomic_json_write(data, destination)
    return destination


def _normalize_context_aliases(data: dict[str, Any]) -> None:
    lumberjack_name = data.get("lumberjack_name")
    routine_name = data.get("routine_name")
    if lumberjack_name and routine_name and lumberjack_name != routine_name:
        raise ValueError(
            "conflicting job context aliases: lumberjack_name and routine_name differ"
        )
    if not lumberjack_name and routine_name:
        data["lumberjack_name"] = routine_name
    elif lumberjack_name and not routine_name:
        data["routine_name"] = lumberjack_name

    legacy_verbose = data.get("verbose_lumberjack_diagnostics")
    public_verbose = data.get("verbose_routine_diagnostics")
    if (
        legacy_verbose is not None
        and public_verbose is not None
        and bool(legacy_verbose) != bool(public_verbose)
    ):
        raise ValueError(
            "conflicting job context aliases: verbose_lumberjack_diagnostics and "
            "verbose_routine_diagnostics differ"
        )
    if legacy_verbose is None and public_verbose is not None:
        data["verbose_lumberjack_diagnostics"] = bool(public_verbose)
    elif legacy_verbose is not None and public_verbose is None:
        data["verbose_routine_diagnostics"] = bool(legacy_verbose)


def serialize_patches(patches: list[Patch], path: str) -> None:
    """Serialize a list of Patches to a JSON file.

    Creates parent directories if they don't exist.

    Args:
        patches: The patches to serialize.
        path: Destination file path.
    """
    _atomic_json_write([asdict(cs) for cs in patches], path)


def load_patches_from_file(path: str) -> list[Patch]:
    """Load a list of Patches from a JSON file.

    Handles reconstruction of nested dataclasses (CommitEntry,
    HookEntry with HookStatusLine, CommentEntry, MentorEntry with
    MentorStatusLine).

    Args:
        path: Source file path.

    Returns:
        List of deserialized Patches.
    """
    with open(path) as f:
        content = f.read()
    if not content.strip():
        return []
    raw_list = json.loads(content)
    return [_reconstruct_patch(d) for d in raw_list]


def _reconstruct_patch(d: dict) -> Patch:
    """Reconstruct a Patch from a plain dict."""
    commits = d.pop("commits", None)
    hooks = d.pop("hooks", None)
    comments = d.pop("comments", None)
    mentors = d.pop("mentors", None)

    return Patch(
        **d,
        commits=[_reconstruct_commit_entry(c) for c in commits]
        if commits is not None
        else None,
        hooks=[_reconstruct_hook_entry(h) for h in hooks]
        if hooks is not None
        else None,
        comments=[CommentEntry(**c) for c in comments]
        if comments is not None
        else None,
        mentors=[_reconstruct_mentor_entry(m) for m in mentors]
        if mentors is not None
        else None,
    )


def _reconstruct_commit_entry(d: dict) -> CommitEntry:
    """Reconstruct a CommitEntry from a plain dict."""
    return CommitEntry(**d)


def _reconstruct_hook_entry(d: dict) -> HookEntry:
    """Reconstruct a HookEntry, including nested HookStatusLine list."""
    status_lines = d.pop("status_lines", None)
    return HookEntry(
        **d,
        status_lines=[HookStatusLine(**sl) for sl in status_lines]
        if status_lines is not None
        else None,
    )


def _reconstruct_mentor_entry(d: dict) -> MentorEntry:
    """Reconstruct a MentorEntry, including nested MentorStatusLine list."""
    status_lines = d.pop("status_lines", None)
    return MentorEntry(
        **d,
        status_lines=[MentorStatusLine(**sl) for sl in status_lines]
        if status_lines is not None
        else None,
    )
