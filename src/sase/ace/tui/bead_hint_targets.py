"""Canonical bead and bead-attachment hint targets for the Agents tab.

Bead hints are artifact refs (``bead:<id>``), not file paths. The generated
bead page path (``pages/<root>/<id>.md``) is sidecar-repo-relative and may not
be published yet, so handing it to the view pipeline fails its existence check
against the TUI process's CWD. The ``bead:`` scheme prefix is itself the
discriminator: real hint targets are absolute (or ``~``) filesystem paths, so
they never parse as ``bead:`` refs.

A file attached to a bead travels the same way, as
``attachment:<bead-id>/<name>``. Its bytes may not be on this machine yet, so
there is no path to hand over until the file is picked.
"""

from __future__ import annotations

from sase.ace.tui.bead_touches import BEAD_READ_REF_PREFIX
from sase.artifact_ref_operations import parse_artifact_ref

__all__ = [
    "attachment_from_hint_target",
    "attachment_hint_target",
    "bead_hint_target",
    "bead_id_from_hint_target",
    "is_attachment_hint_target",
]

_ATTACHMENT_REF_PREFIX = "attachment:"


def attachment_hint_target(bead_id: str, name: str) -> str | None:
    """Return ``attachment:<bead-id>/<name>``, or ``None`` if it cannot round-trip."""
    try:
        ref = parse_artifact_ref(
            f"{_ATTACHMENT_REF_PREFIX}{bead_id.strip()}/{name}"
        ).rendered
    except ValueError:
        return None
    return ref if attachment_from_hint_target(ref) == (bead_id.strip(), name) else None


def is_attachment_hint_target(target: str) -> bool:
    """Return whether *target* names a bead attachment rather than a path."""
    return target.startswith(_ATTACHMENT_REF_PREFIX)


def attachment_from_hint_target(target: str) -> tuple[str, str] | None:
    """Return the ``(bead ID, name)`` of an ``attachment:`` hint target, if any."""
    if not is_attachment_hint_target(target):
        return None
    from sase.bead.attachment_resolve import split_attachment_ref

    return split_attachment_ref(target)


def bead_hint_target(bead_id: str) -> str | None:
    """Return the canonical ``bead:<id>`` ref, or ``None`` when unparseable."""
    try:
        return parse_artifact_ref(f"bead:{bead_id.strip()}").rendered
    except ValueError:
        return None


def bead_id_from_hint_target(target: str) -> str | None:
    """Return the bead ID carried by a ``bead:`` hint target, if any."""
    if not target.startswith(BEAD_READ_REF_PREFIX):
        return None
    try:
        parsed = parse_artifact_ref(target)
    except ValueError:
        return None
    if parsed.kind_type != "bead":
        return None
    bead_id = parsed.payload.id
    if bead_id is None or not bead_id.strip():
        return None
    return bead_id
