"""Argument parser definitions for ``sase bead approved-launch``."""

from __future__ import annotations

import argparse

__all__ = ["register_bead_approved_launch_parser"]


def _add_json(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "-j",
        "--json",
        action="store_true",
        help="Emit machine-readable JSON",
    )


def _add_project(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "-P",
        "--project",
        metavar="PROJECT",
        default=None,
        help=(
            "Project the grant belongs to, by key, name, or alias "
            "(default: current project)"
        ),
    )


def register_bead_approved_launch_parser(
    subparsers: argparse._SubParsersAction,
) -> None:
    """Register ``sase bead approved-launch`` and its subcommands."""
    parser = subparsers.add_parser(
        "approved-launch",
        help="Inspect and control approved-launch admission",
        description=(
            "Inspect and control host-local approved-launch admission: the "
            "grants a bridge job records, the source reports it files, and "
            "the TaskTriage tick that admits granted task beads under core "
            "caps. Grant, revoke, pause, resume, and resolve are human verbs "
            "and refuse inside an agent run; status and dry-run only read."
        ),
        epilog=(
            "Examples:\n"
            "  sase bead approved-launch status\n"
            "  sase bead approved-launch dry-run --json\n"
            "  sase bead approved-launch grant sase-1a.2 --request-id r-7 "
            "--generation 2 --via bob-tag\n"
            "  sase bead approved-launch resolve sase-1a.2 --launched"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    nested = parser.add_subparsers(
        dest="approved_launch_subcommand",
        help="Approved-launch subcommands",
    )

    status_parser = nested.add_parser(
        "status",
        help="Show the journal: pause state, grants, reports, counts",
        description=(
            "Show the host-local journal snapshot: whether admission is "
            "paused, every grant and source report, open reservations, and "
            "per-day admitted counts."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_json(status_parser)

    dry_run_parser = nested.add_parser(
        "dry-run",
        help="Evaluate admission without submitting",
        description=(
            "Print the admission decision for every granted bead without "
            "mutating the journal and without submitting any launch. "
            "Rollout-3's live check uses this command."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_json(dry_run_parser)

    grant_parser = nested.add_parser(
        "grant",
        help="Grant one bead an approved launch (human only)",
        description=(
            "Record one approved-launch grant for a task bead. An exact "
            "retry returns the prior row; a second grant for the same "
            "project and request with a different bead or generation is "
            "refused as a collision. Refuses inside an agent run."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    grant_parser.add_argument(
        "bead_id",
        metavar="BEAD-ID",
        help="Task bead the grant admits",
    )
    grant_parser.add_argument(
        "-r",
        "--request-id",
        required=True,
        metavar="REQUEST-ID",
        help="Bridge request this grant answers (for example a claim id)",
    )
    grant_parser.add_argument(
        "-g",
        "--generation",
        required=True,
        type=int,
        metavar="N",
        help="Generation the granted launch carries",
    )
    grant_parser.add_argument(
        "-v",
        "--via",
        required=True,
        metavar="SOURCE",
        help="Source tag filing this grant (for example bob-tag)",
    )
    grant_parser.add_argument(
        "-b",
        "--by",
        default=None,
        metavar="IDENTITY",
        help=(
            "Grant provenance (default: human:<local username>; "
            "the bridge passes its own identity)"
        ),
    )
    _add_project(grant_parser)
    _add_json(grant_parser)

    revoke_parser = nested.add_parser(
        "revoke",
        help="Revoke one grant before it launches (human only)",
        description=(
            "Revoke the grant for one project and request before it "
            "launches. Refuses inside an agent run."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    revoke_parser.add_argument(
        "-r",
        "--request-id",
        required=True,
        metavar="REQUEST-ID",
        help="Bridge request whose grant is revoked",
    )
    _add_project(revoke_parser)
    _add_json(revoke_parser)

    pause_parser = nested.add_parser(
        "pause",
        help="Pause admission (human only)",
        description=(
            "Pause approved-launch admission durably. Granted beads hold "
            "with `paused` until a human resumes. Refuses inside an agent run."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    pause_parser.add_argument(
        "reason",
        metavar="REASON",
        help="Why admission is pausing",
    )
    _add_json(pause_parser)

    resume_parser = nested.add_parser(
        "resume",
        help="Resume admission (human only)",
        description=(
            "Resume approved-launch admission after a pause. "
            "Refuses inside an agent run."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_json(resume_parser)

    resolve_parser = nested.add_parser(
        "resolve",
        help="Resolve one stuck reservation by hand (human only)",
        description=(
            "Resolve one reservation whose submit acknowledgement is "
            "unknown. With --launched the reservation is marked launched "
            "from its proven launch; otherwise it is released so the next "
            "pass re-evaluates the grant. Refuses inside an agent run."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    resolve_parser.add_argument(
        "bead_id",
        metavar="BEAD-ID",
        help="Bead whose reservation is resolved",
    )
    resolve_parser.add_argument(
        "-l",
        "--launched",
        action="store_true",
        help="Mark the reservation launched instead of releasing it",
    )
    _add_json(resolve_parser)
