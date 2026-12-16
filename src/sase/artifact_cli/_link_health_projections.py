"""Rewrites existing Links tables in Markdown documents from durable rows."""

from __future__ import annotations

from typing import Any

from sase.artifact_cli._link_health_constants import (
    LINKS_END,
    LINKS_START,
    REFERENCED_BY_END,
    REFERENCED_BY_START,
)
from sase.artifact_cli._link_health_tables import markdown_path_for
from sase.core.rust import require_rust_binding
from sase.sdd._artifact_link_projection import links_table_for, safety_body
from sase.sdd.artifact_link_origins import ARTIFACT_LINK_AUTOMATIC_ORIGINS
from sase.sdd.artifact_link_store import ArtifactLinkStore
from sase.sdd.referenced_by_index import document_has_referenced_by_block


def rebuild_existing_projections(
    store: ArtifactLinkStore, rows: list[dict[str, Any]]
) -> None:
    """Rewrite existing Links tables from truth. Never parse Markdown for state.

    Tables get the same rows, order, cap, and hyperlinks as the live
    renderer. Only documents that already carry a Links block are touched,
    and a Referenced By block is never added.
    """

    by_ref: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        for key in ("source_ref", "target_ref"):
            ref = str(row.get(key) or "")
            if ref:
                by_ref.setdefault(ref, []).append(row)
    upsert = require_rust_binding("links_block_upsert")
    resolver: Any = None
    for artifact_ref, touching in by_ref.items():
        path = markdown_path_for(store, artifact_ref)
        if path is None or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        if LINKS_START not in text:
            continue
        # The pointer targets the document's own Referenced By block, so it
        # is only rendered where that block already exists.
        automatic_count = (
            sum(
                1
                for row in touching
                if str(row.get("origin") or "") in ARTIFACT_LINK_AUTOMATIC_ORIGINS
            )
            if document_has_referenced_by_block(text)
            else 0
        )
        if resolver is None:
            resolver = _link_resolver(store)
        try:
            table = links_table_for(
                artifact_ref,
                touching,
                resolver=resolver,
                automatic_count=automatic_count,
            )
            updated = str(upsert(text, table))
        except (TypeError, ValueError):
            continue
        if _has_unmatched_managed_marker(text):
            continue
        if safety_body(updated) != safety_body(text):
            continue
        if updated != text:
            path.write_text(updated, encoding="utf-8")


def _link_resolver(store: ArtifactLinkStore) -> Any:
    if store.sdd_store is None:
        return _NullLinkResolver()
    from sase.sdd.hosted_links import hosted_link_resolver

    return hosted_link_resolver(store.sdd_store)


class _NullLinkResolver:
    def artifact_url(self, _artifact_ref: str) -> None:
        return None


def _has_unmatched_managed_marker(text: str) -> bool:
    return text.count(LINKS_START) != text.count(LINKS_END) or text.count(
        REFERENCED_BY_START
    ) != text.count(REFERENCED_BY_END)


__all__ = [
    "rebuild_existing_projections",
]
