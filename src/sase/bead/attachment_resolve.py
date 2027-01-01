"""Resolve ``attachment:<bead-id>/<name>`` refs to local views and pager targets."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sase.bead.model import BeadNoteAttachment, Issue
    from sase.bead.operation_context import BeadOperationContext


def split_attachment_ref(ref: str) -> tuple[str, str] | None:
    """Split ``attachment:<bead-id>/<name>`` into ``(bead_id, name)``."""
    try:
        from sase.artifact_ref_operations import parse_artifact_ref
    except Exception:
        return None
    try:
        parsed = parse_artifact_ref(ref.strip())
    except Exception:
        return None
    if parsed.kind != "attachment":
        return None
    payload_path = getattr(parsed.payload, "path", None)
    if not payload_path or "/" not in payload_path:
        return None
    bead_id, name = payload_path.split("/", 1)
    bead_id, name = bead_id.strip(), name.strip()
    if not bead_id or not name or "/" in name:
        return None
    return bead_id, name


def roster_for_bead_id(
    bead_id: str, *, bead_context: BeadOperationContext | None = None
) -> tuple[Issue, dict[str, BeadNoteAttachment]]:
    """Return ``(issue, roster)`` for *bead_id* or raise ``KeyError``/``ValueError``."""
    from sase.bead.attachments.lifecycle import roster_for_issue
    from sase.bead.cli_common import get_read_view, resolve_bead_operation_context

    if bead_context is None:
        bead_context = resolve_bead_operation_context([bead_id], exit_on_error=False)
    resolved_id = bead_context.resolved_ids[0] if bead_context.resolved_ids else bead_id
    with get_read_view(bead_context=bead_context) as view:
        issue = view.show(resolved_id)
    roster = roster_for_issue(issue)
    return issue, roster


def attachment_roster(
    bead_id: str, *, project_key: str | None = None
) -> tuple[BeadOperationContext, dict[str, BeadNoteAttachment]]:
    """Read *bead_id* once and return its routing context and attachment roster.

    Raises ``KeyError`` when the bead is unknown and ``RuntimeError`` when no
    bead store can be routed to.
    """
    from sase.bead.cli_common import resolve_bead_operation_context
    from sase.bead.operation_context import resolve_operation_context_for_project

    bead_context = (
        resolve_operation_context_for_project(project_key)
        if project_key is not None
        else resolve_bead_operation_context([bead_id], exit_on_error=False)
    )
    _issue, roster = roster_for_bead_id(bead_id, bead_context=bead_context)
    return bead_context, roster


def open_attachment(
    bead_id: str, name: str, roster: Mapping[str, BeadNoteAttachment]
) -> Path:
    """Return the view path of one attachment in an already read *roster*.

    Call it inside a ``fetch_context``: that supplies the shared stores, and the
    error names the origin machine or the store that denied the fetch.
    Raises ``KeyError`` for an unknown name and ``FileNotFoundError`` when no
    usable copy can be reached.
    """
    attachment = roster.get(name)
    if attachment is None:
        raise KeyError(f"attachment not found: {name} on {bead_id}")
    from sase.bead.attachment_presentation import (
        LOCAL_BYTES_STATES,
        attachment_availability,
        attachment_view_path,
    )
    from sase.bead.attachments.fetch import local_object_verified

    state = attachment_availability(
        attachment.sha256,
        size_bytes=attachment.size_bytes,
        origin=attachment.origin,
        name=attachment.name,
        visibility=attachment.visibility,
    )
    if state == "cached" or (
        state in LOCAL_BYTES_STATES and local_object_verified(attachment.sha256)
    ):
        view = attachment_view_path(attachment.sha256, attachment.name)
        if view is not None:
            return Path(view)
    raise FileNotFoundError(_unavailable_message(bead_id, attachment, state))


def _unavailable_message(
    bead_id: str, attachment: BeadNoteAttachment, state: str
) -> str:
    """Say why *attachment* cannot be opened, with the badge ``show`` uses."""
    from sase.bead.attachment_presentation import dispatch_fetch_hint
    from sase.bead.attachments.fetch import (
        attachment_badge,
        resolve_badge_origin,
        resolve_badge_repo,
    )

    origin = resolve_badge_origin(attachment.sha256, attachment.origin)
    badge = attachment_badge(
        state,
        size_bytes=attachment.size_bytes,
        bead_id=bead_id,
        name=attachment.name,
        origin=origin,
        repo=resolve_badge_repo(attachment.sha256),
    ) or attachment_badge("unavailable")
    message = f"attachment {attachment.name} is {badge} on {bead_id}"
    hint = dispatch_fetch_hint(origin) if state == "origin_only" else None
    return message if hint is None else f"{message}. {hint}"


def materialize_attachment_view(
    bead_id: str, name: str, *, project_key: str | None = None
) -> Path:
    """Materialize the extension-preserving view path, fetching if needed.

    Explicit user actions (``artifact path|open|read attachment:…`` and pager
    link activation) always fetch from the shared store when needed.
    Raises ``KeyError`` when the bead/attachment is unknown and ``FileNotFoundError``
    when no local or shared copy exists.
    """
    from sase.bead.attachments.fetch import fetch_context

    bead_context, roster = attachment_roster(bead_id, project_key=project_key)
    with fetch_context(mode="force", bead_context=bead_context):
        return open_attachment(bead_id, name, roster)


def viewable_media_specs(issue: object, current_name: str) -> tuple[object, ...]:
    """Return ordered viewer specs for all cached media attachments, current first."""
    try:
        from sase.ace.tui.graphics import ArtifactFileViewSpec, artifact_file_view_mode
        from sase.bead.attachment_presentation import (
            attachment_availability,
            attachment_view_path,
        )
    except Exception:
        return ()
    ordered: list[tuple[str, Path, str]] = []
    for note in getattr(issue, "notes", ()):
        for attachment in getattr(note, "attachments", ()):
            name = str(getattr(attachment, "name", ""))
            sha256 = str(getattr(attachment, "sha256", ""))
            if not name or not sha256:
                continue
            if attachment_availability(sha256) != "cached":
                continue
            try:
                view = attachment_view_path(sha256, name)
            except Exception:
                continue
            if view is None:
                continue
            try:
                mode = artifact_file_view_mode(Path(view))
            except Exception:
                continue
            if mode != "image" and mode != "video" and mode != "pdf":
                continue
            ordered.append((name, Path(view), mode))
    for evidence in getattr(issue, "plus_one_evidence", ()):
        for attachment in getattr(evidence, "attachments", ()):
            name = str(getattr(attachment, "name", ""))
            sha256 = str(getattr(attachment, "sha256", ""))
            if not name or not sha256:
                continue
            if attachment_availability(sha256) != "cached":
                continue
            try:
                view = attachment_view_path(sha256, name)
            except Exception:
                continue
            if view is None:
                continue
            try:
                mode = artifact_file_view_mode(Path(view))
            except Exception:
                continue
            if mode != "image" and mode != "video" and mode != "pdf":
                continue
            ordered.append((name, Path(view), mode))
    seen: dict[str, tuple[Path, str]] = {}
    for seen_name, seen_path, seen_mode in ordered:
        seen.setdefault(seen_name, (seen_path, seen_mode))
    if current_name not in seen:
        return ()
    from sase.ace.tui.graphics import ArtifactFileViewSpec as _Spec

    current_path, current_mode = seen[current_name]
    specs: list[object] = [_Spec(current_path, kind=current_mode)]
    for other_name, (other_path, other_mode) in seen.items():
        if other_name == current_name:
            continue
        specs.append(_Spec(other_path, kind=other_mode))
    return tuple(specs)


__all__ = [
    "attachment_roster",
    "materialize_attachment_view",
    "open_attachment",
    "roster_for_bead_id",
    "split_attachment_ref",
    "viewable_media_specs",
]
