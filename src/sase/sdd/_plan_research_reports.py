"""Look up the reports a plan names and who may see them."""

from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from sase.sdd._store_types import SddStore

#: Resolution statuses that prove a reference points at a real document.
READABLE_STATUSES = frozenset({"exact", "drifted", "vcs_backed"})


@dataclass(frozen=True)
class FoundReport:
    """Where one entry of a tale or epic points."""

    status: Literal["found", "missing", "unchecked"]
    is_ref: bool = False
    path: Path | None = None
    canonical: str | None = None
    role: str | None = None
    detail: str | None = None


def find_report(entry: str, workspace_root: Path) -> FoundReport:
    """Look up one entry the way ``sase artifact read`` does."""
    if ":" not in entry:
        file = (workspace_root / entry).resolve(strict=False)
        inside = file.is_relative_to(workspace_root.resolve(strict=False))
        return FoundReport("found" if inside and file.is_file() else "missing")

    from sase.artifact_cli.references import resolve_cli_document
    from sase.sdd.artifact_link_store import resolve_artifact_link_project_key

    kind = entry.split(":", 1)[0]
    try:
        result = resolve_cli_document(entry)
    except Exception as exc:  # noqa: BLE001 - one lookup must not hide the others.
        return FoundReport("unchecked", is_ref=True, role=kind, detail=str(exc))
    context = getattr(result, "context", None)
    policy = None if context is None else context.document_expansion_for(kind)
    resolved_path = result.resolution.resolved_path
    path = None if resolved_path is None else Path(resolved_path)
    status: Literal["found", "missing", "unchecked"] = "missing"
    detail = None
    if result.resolution.status in READABLE_STATUSES:
        status = "found" if path is None or path.is_file() else "missing"
    elif fallback_error := getattr(result, "fallback_error", None):
        status, detail = "unchecked", fallback_error
    elif resolve_artifact_link_project_key() is None:
        status, detail = "unchecked", "this directory belongs to no SASE project"
    return FoundReport(
        status,
        is_ref=True,
        path=path,
        canonical=result.canonical_reference,
        role=kind if policy is None else policy.role,
        detail=detail,
    )


class ReportSources:
    """Answer whether the plans repository may name reports, per source."""

    def __init__(self, workspace_root: Path) -> None:
        self._workspace_root = workspace_root
        self._answers: dict[str | None, bool | None] = {}

    @cached_property
    def _store(self) -> SddStore | None:
        from sase.sdd.plan_refs import workspace_context_for_plan_resolution
        from sase.sdd.store import resolve_sdd_store

        try:
            return resolve_sdd_store(*workspace_context_for_plan_resolution(Path.cwd()))
        except Exception:  # noqa: BLE001 - an unreadable store proves nothing.
            return None

    def visible_in_plans(self, entry: str, role: str | None) -> bool | None:
        """Return ``False`` for a private report in a public plans repository."""
        from sase.sdd.repo_visibility import source_visible_in_role

        store = self._store
        if store is None:
            return None
        if ":" in entry:
            source_url = store.remote_url_for_kind(role) if role else None
        else:
            from sase.bead.attachments.provenance import checkout_origin_url

            source_url = checkout_origin_url(self._workspace_root)
        if source_url not in self._answers:
            self._answers[source_url] = source_visible_in_role(
                store, source_url, "plans"
            )
        return self._answers[source_url]
