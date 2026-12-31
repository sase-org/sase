"""Record a bead return through the SASE CLI."""

from __future__ import annotations

import argparse
import sys

from rich.console import Console
from rich.markup import escape

from sase.bead.cli_common import (
    auto_commit_bead_store,
    bead_store_mutation,
    resolve_bead_operation_context,
)
from sase.bead.mutation_commit import require_mutation_commit_message


def handle_bead_return(args: argparse.Namespace) -> None:
    """Record (or replace) a return on an open bead without changing status."""
    evidence = list(getattr(args, "evidence", None) or [])
    no_evidence = getattr(args, "no_evidence", None)
    bead_context = resolve_bead_operation_context([args.id], for_write=True)
    from sase.bead.swarm_owner import swarm_owner_refusal

    refusal = swarm_owner_refusal(bead_context.resolved_ids[0])
    if refusal is not None:
        print(f"Error: {refusal}", file=sys.stderr)
        sys.exit(1)
    with bead_store_mutation(
        auto_commit_bead_store,
        bead_context=bead_context,
    ) as mutation:
        proj = mutation.project
        try:
            issue = proj.show(bead_context.resolved_ids[0])
        except KeyError:
            print(f"Error: issue not found: {args.id}", file=sys.stderr)
            sys.exit(1)
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            sys.exit(1)
        refusal = swarm_owner_refusal(issue.id)
        if refusal is not None:
            print(f"Error: {refusal}", file=sys.stderr)
            sys.exit(1)
        try:
            recorded = proj.record_return(
                issue.id,
                outcome=args.outcome,
                summary=args.summary,
                verify=args.verify,
                evidence=evidence,
                no_evidence=no_evidence,
                answer_digest=getattr(args, "answer_digest", None),
            )
        except KeyError:
            print(f"Error: issue not found: {issue.id}", file=sys.stderr)
            sys.exit(1)
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            sys.exit(1)
        mutation.commit(require_mutation_commit_message("return", [recorded.id]))
    record = recorded.return_record
    outcome = record.outcome.value if record is not None else args.outcome
    console = Console(soft_wrap=True)
    console.print(
        f"[green]✓[/green] Return recorded: [bold]{escape(recorded.id)}[/bold] "
        f"— {escape(str(outcome))}"
    )
