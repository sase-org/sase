"""Noninteractive bead status runner."""

from __future__ import annotations

import argparse
from collections.abc import Mapping

from sase.ops.cli import add_operation_io_flags
from sase.ops.commands.common import OperationCommandResult, run_and_finish
from sase.ops.names import BEAD_STATUS


def add_bead_operation_parsers(subparsers: argparse._SubParsersAction) -> None:
    """Register the focused bead status command."""
    parser = subparsers.add_parser(
        "apply-status",
        help="Set one bead's status through the bead store mutation path",
        description=(
            "Apply a status update to one bead. The bead id and status are "
            "positional. When run as a durable proc, the typed result is "
            "written to the configured result sidecar."
        ),
    )
    parser.add_argument("bead_id", help="Full or shorthand bead id")
    parser.add_argument("status", help="New bead status")
    add_operation_io_flags(parser)


def handle_bead_operation(args: argparse.Namespace) -> int:
    """Dispatch the bead apply-status command."""
    if getattr(args, "bead_subcommand", None) != "apply-status":
        return 2
    return run_and_finish(
        operation=BEAD_STATUS,
        body=lambda: _run_apply_status(args),
        args=args,
    )


def _run_apply_status(
    args: argparse.Namespace,
) -> tuple[bool, str, Mapping[str, object]] | OperationCommandResult:
    from sase.bead.cli_common import (
        auto_commit_bead_store,
        bead_store_mutation,
        resolve_bead_operation_context,
    )
    from sase.core.bead_mutation_facade import DoneCloseRefusedError

    bead_context = None
    bead_id = args.bead_id
    try:
        bead_context = resolve_bead_operation_context(
            [args.bead_id],
            for_write=True,
            exit_on_error=False,
        )
    except RuntimeError as exc:
        return (
            False,
            str(exc),
            {"bead_id": bead_id, "status": args.status},
        )
    else:
        bead_id = bead_context.resolved_ids[0]

    from sase.bead.model import Status

    if args.status == Status.CLOSED.value:
        from sase.bead.swarm_owner import swarm_owner_refusal

        refusal = swarm_owner_refusal(bead_id)
        if refusal is not None:
            return OperationCommandResult(
                success=False,
                message=refusal,
                payload={"bead_id": bead_id, "status": args.status},
                exit_code=1,
            )

    if bead_context is not None:
        mutation_context = bead_store_mutation(
            auto_commit_bead_store,
            bead_context=bead_context,
        )
    else:
        mutation_context = bead_store_mutation(auto_commit_bead_store)
    with mutation_context as mutation:
        if args.status == Status.CLOSED.value:
            from sase.bead.swarm_owner import swarm_owner_refusal

            resolve_id = getattr(mutation.project, "resolve_id", None)
            try:
                canonical_id = (
                    str(resolve_id(bead_id)) if callable(resolve_id) else bead_id
                )
            except KeyError:
                canonical_id = bead_id
            refusal = swarm_owner_refusal(canonical_id)
            if refusal is not None:
                return OperationCommandResult(
                    success=False,
                    message=refusal,
                    payload={"bead_id": canonical_id, "status": args.status},
                    exit_code=1,
                )
        try:
            updated = mutation.project.update(bead_id, status=args.status)
        except DoneCloseRefusedError as exc:
            # apply-status runs through the same locked mutation as
            # `sase bead update`; surface the shared refusal with exit 2.
            return OperationCommandResult(
                success=False,
                message=str(exc),
                payload={"bead_id": bead_id, "status": args.status},
                exit_code=2,
            )
        mutation.commit(f"Update {updated.id} status to {args.status}")
    return (
        True,
        f"Updated {updated.id} status to {args.status}",
        {"bead_id": updated.id, "status": args.status},
    )


__all__ = ["add_bead_operation_parsers", "handle_bead_operation"]
