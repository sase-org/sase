"""CLI handler for ``sase memory show``."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys
from typing import Literal, cast

from rich.console import Console

from sase.memory.commands import MemoryCommands
from sase.memory.read_log import MemoryReadError
from sase.memory.read_target import MemoryReadTarget, resolve_memory_read_target
from sase.memory.render import MemoryShowFormat
from sase.memory.selector import (
    ResolvedMemorySelectorBatch,
    resolve_memory_selector_batch,
)
from sase.memory.selector_models import memory_selector_error
from sase.memory.selector_render import render_memory_selector_batch


def resolve_memory_view(args: argparse.Namespace) -> ResolvedMemorySelectorBatch:
    """Resolve the selector batch shared by ``show`` and ``read``.

    A bare web selector naming a web whose roster loads on demand is refused
    here with an ``on_demand_web`` error unless ``-a/--all-strands`` was
    passed. ``read`` argument namespaces carry ``reason``; ``show`` ones do
    not, which selects the guard's hint wording.
    """
    command: Literal["read", "show"] = "read" if hasattr(args, "reason") else "show"
    all_strands = bool(getattr(args, "all_strands", False))
    target = resolve_memory_read_target(getattr(args, "project", None))
    if command == "read" and target is not None:
        _refuse_unrecordable_target(target, list(args.selectors), all_strands)
    return resolve_memory_selector_batch(
        list(args.selectors),
        depth=getattr(args, "depth", None),
        home_root=Path.home(),
        refuse_on_demand_bare_webs=False if all_strands else command,
        target=target,
    )


def _refuse_unrecordable_target(
    target: MemoryReadTarget, selectors: list[str], all_strands: bool
) -> None:
    """Refuse an audited read whose row would create a stray project log.

    A row is still filed under the project that owns the memory, and a repo
    that is not a registered project has no log to hold it.
    """
    if target.own or not target.named or target.kind == "project":
        return
    commands = MemoryCommands(
        foreign=True,
        project_ref=target.command_ref,
        checkout=None if target.command_ref is not None else target.checkout,
        verb="show",
    )
    command = commands.command(*selectors, flags=("-a",) if all_strands else ())
    raise memory_selector_error(
        f"{target.display_name} is not a registered SASE project, so its memory "
        f"reads cannot be recorded yet; print it with `{command}`",
        "unrecordable_target",
    )


def emit_memory_view(
    view: ResolvedMemorySelectorBatch,
    args: argparse.Namespace,
    *,
    console: Console | None = None,
) -> None:
    """Print a resolved selector batch using the same renderer as ``show``."""
    output_format = cast(MemoryShowFormat, getattr(args, "format", "markdown"))
    render_memory_selector_batch(view, output_format=output_format, console=console)


def handle_memory_show_command(
    args: argparse.Namespace, *, console: Console | None = None
) -> None:
    """Print one or more reference memory selectors without an audited read."""
    try:
        view = resolve_memory_view(args)
    except (MemoryReadError, OSError, UnicodeError) as exc:
        print(f"sase memory show: {exc}", file=sys.stderr)
        sys.exit(1)

    emit_memory_view(view, args, console=console)


__all__ = [
    "emit_memory_view",
    "handle_memory_show_command",
    "resolve_memory_view",
]
