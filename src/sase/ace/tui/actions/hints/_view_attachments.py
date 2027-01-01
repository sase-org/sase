"""Off-thread opening of bead attachments picked through file hints."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sase.pager.document import PagerDocument, PagerSection
from sase.pager.link_context import LinkResolutionContext

from ...bead_hint_targets import attachment_from_hint_target
from ...models.agent import project_file_parent_name
from ._link_context_capture import CapturedLinkContext

if TYPE_CHECKING:
    from sase.bead.model import BeadNoteAttachment
    from sase.bead.operation_context import BeadOperationContext

_MEDIA_MODES = frozenset({"image", "video", "pdf"})
_SLOW_FETCH_SECONDS = 1.5


@dataclass(frozen=True)
class OpenedAttachment:
    """One picked attachment whose bytes are on this machine.

    ``media_mode`` and ``sections`` are filled for a view request only.
    """

    ref: str
    path: str
    mime_type: str
    media_mode: str | None = None
    sections: tuple[PagerSection, ...] = ()
    is_text: bool = False


@contextlib.contextmanager
def slow_fetch_notice(app: Any) -> Iterator[None]:
    """Say that a pick is being fetched once the wait becomes noticeable."""

    def notify_fetching() -> None:
        if bool(getattr(app, "is_running", True)):
            app.notify("Fetching attachment…")

    timer = asyncio.get_running_loop().call_later(_SLOW_FETCH_SECONDS, notify_fetching)
    try:
        yield
    finally:
        timer.cancel()


@dataclass(frozen=True)
class _MediaSelection:
    """What the media viewer gets: ``(path, view mode)`` pairs in picked order."""

    files: tuple[tuple[str, str], ...]
    left_out: tuple[str, ...]


def media_selection(
    files: Sequence[str], attachments: Sequence[OpenedAttachment]
) -> _MediaSelection | None:
    """Return what to hand the media viewer, or ``None`` when nothing needs it.

    Binary attachments are left out by name: the viewer would print their bytes.
    """
    from ...graphics import artifact_file_view_mode

    opened = {item.path: item for item in attachments}
    shown: list[tuple[str, str]] = []
    left_out: list[str] = []
    for path in files:
        item = opened.get(path)
        mode = item.media_mode if item is not None else None
        if item is not None and mode is None and not item.is_text:
            left_out.append(Path(path).name)
        else:
            shown.append((path, mode or artifact_file_view_mode(path) or "text"))
    if not any(mode in _MEDIA_MODES for _path, mode in shown):
        return None
    return _MediaSelection(tuple(shown), tuple(left_out))


def with_attachment_sections(
    document: PagerDocument,
    files: Sequence[str],
    prepared: Mapping[str, Sequence[PagerSection]],
) -> PagerDocument:
    """Put each attachment's prepared sections where it was picked among *files*."""
    plain = iter(document.sections)
    sections: list[PagerSection] = []
    for path in files:
        sections.extend(prepared[path] if path in prepared else (next(plain),))
    return PagerDocument(
        sections=tuple(sections),
        title=sections[0].title if len(files) == 1 else f"{len(files)} files",
        origin=document.origin,
        link_context=document.link_context,
    )


def open_picked_attachments(
    refs: Sequence[str],
    *,
    captured: CapturedLinkContext,
    link_context: LinkResolutionContext,
    for_view: bool,
) -> dict[str, OpenedAttachment | str]:
    """Open each ``attachment:`` ref, or say why it could not be opened.

    Reads each bead once and shares one fetch context across its picks.
    """
    project_key = (
        project_file_parent_name(captured.project_file) or None
        if captured.project_file is not None
        else None
    )
    refs_by_bead: dict[str, dict[str, str]] = {}
    for ref in refs:
        target = attachment_from_hint_target(ref)
        if target is not None:
            bead_id, name = target
            refs_by_bead.setdefault(bead_id, {})[name] = ref
    opened: dict[str, OpenedAttachment | str] = {}
    for bead_id, named_refs in refs_by_bead.items():
        results = _open_bead_attachments(bead_id, tuple(named_refs), project_key)
        for name, result in results.items():
            ref = named_refs[name]
            if isinstance(result, str):
                opened[ref] = result
                continue
            path, mime_type = result
            try:
                opened[ref] = (
                    _prepare_view(ref, path, mime_type, link_context)
                    if for_view
                    else OpenedAttachment(ref, str(path), mime_type)
                )
            except Exception as exc:  # noqa: BLE001 - one bad pick must not sink the rest
                opened[ref] = f"Could not open {name}: {exc}"
    return opened


def _open_bead_attachments(
    bead_id: str, names: Sequence[str], project_key: str | None
) -> dict[str, tuple[Path, str] | str]:
    from sase.bead.attachment_resolve import open_attachment
    from sase.bead.attachments.fetch import fetch_context

    try:
        bead_context, roster = _read_roster(bead_id, project_key)
    except Exception as exc:  # noqa: BLE001 - reported as this bead's failure
        message = f"Could not read {bead_id}: {_error_text(exc)}"
        return dict.fromkeys(names, message)
    results: dict[str, tuple[Path, str] | str] = {}
    with fetch_context(mode="force", bead_context=bead_context):
        for name in names:
            try:
                path = open_attachment(bead_id, name, roster)
            except Exception as exc:  # noqa: BLE001 - reported as this pick's failure
                results[name] = _error_text(exc)
            else:
                results[name] = (path, roster[name].mime_type)
    return results


def _read_roster(
    bead_id: str, project_key: str | None
) -> tuple[BeadOperationContext, dict[str, BeadNoteAttachment]]:
    """Read the bead in the agent's project, or wherever its ID routes to."""
    from sase.bead.attachment_resolve import attachment_roster

    if project_key is not None:
        try:
            return attachment_roster(bead_id, project_key=project_key)
        except (KeyError, RuntimeError):
            # The agent can work on another project's bead.
            pass
    return attachment_roster(bead_id)


def _prepare_view(
    ref: str, path: Path, mime_type: str, link_context: LinkResolutionContext
) -> OpenedAttachment:
    from sase.pager._attachment_document import attachment_document

    media_mode = _media_mode(path, mime_type)
    if media_mode is not None:
        return OpenedAttachment(ref, str(path), mime_type, media_mode)
    document, is_text = attachment_document(
        ref, path, link_context=link_context, mime_type=mime_type
    )
    return OpenedAttachment(
        ref, str(path), mime_type, sections=document.sections, is_text=is_text
    )


def _media_mode(path: Path, mime_type: str) -> str | None:
    """Return the viewer mode for a supported image, video, or PDF.

    The name decides first. A file saved without a telling extension falls back
    to the type recorded on the bead.
    """
    from sase.core.rust import require_rust_binding

    from ...graphics import artifact_file_view_mode

    mode = artifact_file_view_mode(path)
    if mode not in _MEDIA_MODES:
        extension = require_rust_binding("attachment_canonical_extension")(mime_type)
        mode = artifact_file_view_mode(f"attachment.{extension}") if extension else None
    return mode if mode in _MEDIA_MODES else None


def _error_text(exc: Exception) -> str:
    # ``str`` of a KeyError is the repr of its message.
    return str(exc.args[0]) if isinstance(exc, KeyError) and exc.args else str(exc)


__all__ = [
    "OpenedAttachment",
    "media_selection",
    "open_picked_attachments",
    "slow_fetch_notice",
    "with_attachment_sections",
]
