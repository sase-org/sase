"""``sase bead contribute``: one sentence from an agent that follows a bead."""

from __future__ import annotations

import argparse
import os
import sys
from typing import NoReturn

from rich.console import Console
from rich.markup import escape

from sase.bead.cli_common import resolve_bead_operation_context

#: sase-core checks this again when the contribution is saved. By then the agent
#: has ended and could no longer shorten its sentence.
_MAX_SUMMARY_CHARS = 160


def handle_bead_contribute(args: argparse.Namespace) -> None:
    """Keep the calling agent's sentence until its run ends."""
    from sase.bead.changes.render import printable
    from sase.bead.changes.session import current_change_session
    from sase.bead.contribution_draft import write_contribution_draft
    from sase.bead.followers import bead_owner_name
    from sase.core.bead_read_facade import show

    context = resolve_bead_operation_context([args.id])
    bead_id = context.resolved_ids[0]
    session = current_change_session()
    artifacts_dir = os.environ.get("SASE_ARTIFACTS_DIR", "").strip()
    if session is None or session.bead_id != bead_id or not artifacts_dir:
        _refuse(f"only an agent that follows {bead_id} can contribute to it.")
    if session.is_owner:
        _refuse(
            f"you own {bead_id}. Record what you did with `sase bead return {bead_id}`."
        )
    summary = args.summary.strip()
    if not summary:
        _refuse("the summary is empty.")
    if len(summary.splitlines()) > 1:
        _refuse("the summary must be one line.")
    if len(summary) > _MAX_SUMMARY_CHARS:
        _refuse(
            f"the summary has {len(summary)} characters; "
            f"the limit is {_MAX_SUMMARY_CHARS}."
        )
    write_contribution_draft(artifacts_dir, bead_id, summary)
    owner = printable(bead_owner_name(show(context.beads_dir, bead_id)))
    returns = f" {owner} returns the task." if owner else ""
    Console(soft_wrap=True, highlight=False).print(
        f"[green]Saved.[/green] It goes on [bold]{escape(bead_id)}[/bold] "
        f"when you finish.{escape(returns)}"
    )


def _refuse(message: str) -> NoReturn:
    print(f"Error: {message}", file=sys.stderr)
    sys.exit(1)


__all__ = ["handle_bead_contribute"]
