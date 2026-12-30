"""Decide whether one repository's text may name something in another."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sase.sdd._store_types import SddStore


def source_visible_from(
    source_url: str | None, destination_url: str | None
) -> bool | None:
    """Return whether readers of *destination_url* may learn about the source.

    ``False`` means a private source would be named in a public repository.
    ``None`` means the visibility could not be verified, so callers must not
    treat the source as public. Both repositories are probed afresh, because a
    stale "public" answer would leak a name.
    """
    from sase.bead.attachments.remote_visibility import resolve_remote_visibility

    if source_url and source_url == destination_url:
        return True
    source = resolve_remote_visibility(source_url, refresh=True)
    destination = resolve_remote_visibility(destination_url, refresh=True)
    if source == "public" or destination == "private":
        return True
    if source == "private" and destination == "public":
        return False
    return None


def source_visible_in_role(
    store: SddStore, source_url: str | None, role: str
) -> bool | None:
    """Answer :func:`source_visible_from` for one of *store*'s own repositories."""
    destination_url = store.remote_url_for_kind(role)
    if not destination_url:
        # A repository with no remote is published nowhere.
        return None if role in store.unresolved_sidecars else True
    return source_visible_from(source_url, destination_url)


__all__ = ["source_visible_from", "source_visible_in_role"]
