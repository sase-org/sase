"""Creation confirmations for ``sase repo init`` sidecar repositories."""

from __future__ import annotations

import argparse
import sys
from typing import TYPE_CHECKING, TextIO

from sase._linked_repo_config import (
    AGENTS_SIDECAR_ROLE,
    ATTACHMENTS_PRIVATE_SIDECAR_ROLE,
    ATTACHMENTS_SIDECAR_ROLE,
)

if TYPE_CHECKING:
    from sase.workspace_provider import SddSidecarPreflight


def confirm_sidecar_creation(
    args: argparse.Namespace,
    role: str,
    preflight: SddSidecarPreflight,
) -> bool:
    if role == AGENTS_SIDECAR_ROLE:
        return _confirm_agents_sidecar_creation(args, preflight)
    if role == ATTACHMENTS_SIDECAR_ROLE:
        return _confirm_attachments_sidecar_creation(args, preflight)
    if role == ATTACHMENTS_PRIVATE_SIDECAR_ROLE:
        return _confirm_attachments_private_sidecar_creation(args, preflight)

    stdin: TextIO = getattr(args, "_init_stdin", None) or sys.stdin
    resource = f"{preflight.provider} sidecar repository"
    if not stdin.isatty():
        print(
            f"error: {resource} creation cancelled: interactive y/yes confirmation is required",
            file=sys.stderr,
        )
        return False

    input_func = getattr(args, "_init_input_func", None) or input
    prompt = (
        f"Create {preflight.visibility} {preflight.provider} sidecar repository "
        f"{preflight.repo} on {preflight.host}? [y/N] "
    )
    try:
        answer = input_func(prompt)
    except EOFError:
        print(
            f"error: {resource} creation cancelled: no confirmation was received",
            file=sys.stderr,
        )
        return False
    except KeyboardInterrupt:
        print(f"\nerror: {resource} creation cancelled", file=sys.stderr)
        return False
    if answer.strip().lower() in {"y", "yes"}:
        return True
    print(
        f"{resource} creation cancelled; repository initialization is incomplete",
        file=sys.stderr,
    )
    return False


def _confirm_agents_sidecar_creation(
    args: argparse.Namespace,
    preflight: SddSidecarPreflight,
) -> bool:
    stdin: TextIO = getattr(args, "_init_stdin", None) or sys.stdin
    resource = f"{preflight.provider} agents sidecar repository"
    if not stdin.isatty():
        print(
            f"warning: {resource} creation refused: interactive y/yes "
            "confirmation is required; run `sase repo init` interactively "
            "to create it; continuing without the agents sidecar",
            file=sys.stderr,
        )
        return False

    input_func = getattr(args, "_init_input_func", None) or input
    visibility = preflight.visibility.strip() or "public"
    prompt = (
        "The agents sidecar will PUBLISH SASE agent data for this project "
        "across machines. One publication includes the committing agent's "
        "complete project-scoped top-level hood: active prompts, waiting, "
        "failed, terminal, and dismissed runs, allowlisted metadata, commit "
        "associations, and readable chat transcripts. Later syncs can refresh "
        "the same runs with newly available transcripts.\n"
        f"Repository visibility: {visibility.upper()}.\n"
        "Set repos.sidecar.builtin.agents.visibility: private in sase/sase.yml "
        "for a private repository, or disabled: true to opt out.\n\n"
        f"Create {visibility} {preflight.provider} agents sidecar repository "
        f"{preflight.repo} on {preflight.host}? [y/N] "
    )
    try:
        answer = input_func(prompt)
    except EOFError:
        print(
            f"warning: {resource} creation refused: no confirmation was "
            "received; rerun `sase repo init` interactively to create it; "
            "continuing without the agents sidecar",
            file=sys.stderr,
        )
        return False
    except KeyboardInterrupt:
        print(
            f"\nwarning: {resource} creation refused; rerun `sase repo init` "
            "interactively to create it; continuing without the agents sidecar",
            file=sys.stderr,
        )
        return False
    if answer.strip().lower() in {"y", "yes"}:
        return True
    print(
        f"warning: {resource} creation declined; continuing without the agents sidecar",
        file=sys.stderr,
    )
    return False


def _confirm_attachments_sidecar_creation(
    args: argparse.Namespace,
    preflight: SddSidecarPreflight,
) -> bool:
    stdin: TextIO = getattr(args, "_init_stdin", None) or sys.stdin
    resource = f"{preflight.provider} attachments sidecar repository"
    if not stdin.isatty():
        print(
            f"warning: {resource} creation refused: interactive confirmation "
            "is required; run `sase repo init` interactively to create it; "
            "continuing without the attachments sidecar",
            file=sys.stderr,
        )
        return False
    print(
        "warning: attachments sidecar creation skipped: public visibility is "
        "required; continuing without the attachments sidecar",
        file=sys.stderr,
    )
    return False


def _confirm_attachments_private_sidecar_creation(
    args: argparse.Namespace,
    preflight: SddSidecarPreflight,
) -> bool:
    stdin: TextIO = getattr(args, "_init_stdin", None) or sys.stdin
    resource = f"{preflight.provider} attachments-private sidecar repository"
    if not stdin.isatty():
        print(
            f"warning: {resource} creation refused: interactive y/yes "
            "confirmation is required; run `sase repo init` interactively "
            "to create it; continuing without the attachments-private sidecar",
            file=sys.stderr,
        )
        return False

    input_func = getattr(args, "_init_input_func", None) or input
    visibility = preflight.visibility.strip() or "private"
    prompt = (
        "The attachments-private sidecar will hold private bead attachment "
        "bytes for this project.\n"
        f"Repository visibility: {visibility.upper()}.\n"
        "Set repos.sidecar.builtin.attachments-private.disabled: true in "
        "sase/sase.yml to opt out.\n\n"
        f"Create {visibility} {preflight.provider} attachments-private "
        f"sidecar repository {preflight.repo} on {preflight.host}? [y/N] "
    )
    try:
        answer = input_func(prompt)
    except EOFError:
        print(
            f"warning: {resource} creation refused: no confirmation was "
            "received; rerun `sase repo init` interactively to create it; "
            "continuing without the attachments-private sidecar",
            file=sys.stderr,
        )
        return False
    except KeyboardInterrupt:
        print(
            f"\nwarning: {resource} creation refused; rerun `sase repo init` "
            "interactively to create it; continuing without the "
            "attachments-private sidecar",
            file=sys.stderr,
        )
        return False
    if answer.strip().lower() in {"y", "yes"}:
        return True
    print(
        f"warning: {resource} creation declined; continuing without the "
        "attachments-private sidecar",
        file=sys.stderr,
    )
    return False


def prompt_public_attachments_creation(
    args: argparse.Namespace,
    preflight: SddSidecarPreflight,
) -> bool:
    """Ask the user for consent to create the public attachments sidecar."""

    resource = f"{preflight.provider} attachments sidecar repository"
    input_func = getattr(args, "_init_input_func", None) or input
    prompt = (
        "The attachments sidecar will hold public bead attachment bytes for "
        "this project. Anyone who can read the beads sidecar can read it.\n"
        "Repository visibility: PUBLIC.\n"
        "Set repos.sidecar.builtin.attachments.disabled: true in sase/sase.yml "
        "to opt out.\n\n"
        f"Create public {preflight.provider} attachments sidecar repository "
        f"{preflight.repo} on {preflight.host}? [Y/n] "
    )
    try:
        answer = input_func(prompt)
    except EOFError:
        print(
            f"warning: {resource} creation refused: no confirmation was "
            "received; rerun `sase repo init` interactively to create it; "
            "continuing without the attachments sidecar",
            file=sys.stderr,
        )
        return False
    except KeyboardInterrupt:
        print(
            f"\nwarning: {resource} creation refused; rerun `sase repo init` "
            "interactively to create it; continuing without the attachments "
            "sidecar",
            file=sys.stderr,
        )
        return False
    if answer.strip() == "" or answer.strip().lower() in {"y", "yes"}:
        return True
    print(
        "warning: attachments sidecar creation declined; continuing without "
        "the attachments sidecar",
        file=sys.stderr,
    )
    return False
