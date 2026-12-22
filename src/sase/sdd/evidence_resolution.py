"""Read-only, batch resolution of evidence strings to hosted GitHub URLs."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
import re
import time
from pathlib import Path
from typing import Any

from sase.agents_sync.git import run_git
from sase.artifact_ref_operations import parse_artifact_ref, scan_artifact_refs
from sase.core.paths import sase_projects_dir
from sase.core.project_lifecycle_facade import list_project_records
from sase.core.project_lifecycle_wire import effective_project_name
from sase.project_display_names import ProjectRefDisplaySnapshot
from sase.repo_inventory import collect_repo_inventory
from sase.sdd._evidence_resolution_batch import EvidenceBatch
from sase.sdd._evidence_resolution_fetches import DeferredFetch
from sase.sdd._evidence_resolution_mentions import (
    byte_span_to_characters,
    plain_reference,
    prefixed_project,
)
from sase.sdd._evidence_resolution_targets import resolve_commit, resolve_document
from sase.sdd._evidence_resolution_types import EvidenceProject, evidence_item
from sase.sdd.evidence_resolution_git import EvidenceGitRunner, UncertainGitProbe
from sase.sdd.store import SddStore, resolve_sdd_store

EVIDENCE_RESOLVE_SCHEMA_VERSION = 1
DEFAULT_EVIDENCE_RESOLVE_TIMEOUT = 8.0
_BARE_COMMIT = re.compile(r"(?<![A-Za-z0-9_])[0-9a-f]{7,40}(?![A-Za-z0-9_])")
_HTTPS_URL = re.compile(r"https://\S+", re.IGNORECASE)


class _EvidenceResolver:
    """Resolve one batch against existing project records and repository clones."""

    def __init__(
        self,
        projects: Mapping[str, EvidenceProject],
        display: ProjectRefDisplaySnapshot,
        *,
        timeout: float,
        git_runner: EvidenceGitRunner = run_git,
        store_loader: Callable[[Path, int], SddStore] = resolve_sdd_store,
        inventory_loader: Callable[..., Any] = collect_repo_inventory,
    ) -> None:
        self._batch = EvidenceBatch(
            projects,
            display,
            timeout=timeout,
            git_runner=git_runner,
            store_loader=store_loader,
            inventory_loader=inventory_loader,
        )

    def resolve(self, project_key: str, items: Iterable[str]) -> dict[str, object]:
        project = self._batch.projects[project_key]
        inputs = list(items)
        defer: list[DeferredFetch] = []
        # A deferred fetch can unlock a new resolution round (for example, the
        # run project's fetch settles its items to missing, which opens the
        # cross-project search that collects the next round of fetches).
        # Re-resolve until a round collects no new fetches; each clone is
        # fetched at most once per batch, so this always terminates, and the
        # last round's output is final.
        rounds = 0
        while True:
            defer.clear()
            output = [
                self._resolve_item(project, item, index, defer=defer)
                for index, item in enumerate(inputs)
            ]
            if not defer or rounds >= 4:
                break
            self._batch.fetch_deferred(project, defer)
            rounds += 1
        return {
            "schema_version": EVIDENCE_RESOLVE_SCHEMA_VERSION,
            "project": project.key,
            "project_label": project.label,
            "items": output,
        }

    def _resolve_item(
        self,
        project: EvidenceProject,
        item: str,
        index: int,
        defer: list[DeferredFetch] | None = None,
    ) -> dict[str, object]:
        try:
            return self._resolve_item_inner(project, item, index, defer=defer)
        except UncertainGitProbe:
            return evidence_item(
                index, item, status="unverified", reason="remote_unavailable"
            )
        except Exception as exc:  # noqa: BLE001 - one bad item cannot fail the batch.
            try:
                from sase.sdd._git_config import SddGitCommandTimeout

                if isinstance(exc, SddGitCommandTimeout):
                    return evidence_item(
                        index, item, status="unverified", reason="remote_unavailable"
                    )
            except Exception:
                pass
            return evidence_item(
                index,
                item,
                status="text",
                reason=f"internal_error:{type(exc).__name__}",
            )

    def _resolve_item_inner(
        self,
        project: EvidenceProject,
        item: str,
        index: int,
        defer: list[DeferredFetch] | None = None,
    ) -> dict[str, object]:
        if _HTTPS_URL.search(item):
            return evidence_item(index, item, status="text")

        candidates = scan_artifact_refs(item)
        if candidates:
            candidate = candidates[0]
            candidate_span = byte_span_to_characters(
                item,
                candidate.candidate_span.start,
                candidate.candidate_span.end,
            )
            reference_start = candidate.candidate_span.start
            encoded = item.encode("utf-8")
            if encoded[candidate.sigil_span.start : candidate.sigil_span.end] == b"@":
                reference_start = candidate.sigil_span.end
            span = byte_span_to_characters(
                item,
                reference_start,
                candidate.candidate_span.end,
            )
            if not candidate.well_formed:
                return evidence_item(
                    index,
                    item,
                    span=span,
                    status="text",
                    reason="invalid_reference",
                )
            try:
                parsed = parse_artifact_ref(candidate.reference)
            except Exception:
                return evidence_item(
                    index, item, span=span, status="text", reason="invalid_reference"
                )
            selected = prefixed_project(
                self._batch.projects, self._batch.display, item, candidate_span, project
            )
            return self._resolve_reference(
                selected, item, index, span, parsed, defer=defer
            )

        plain = plain_reference(self._batch.projects, self._batch.display, item)
        if plain is not None:
            parsed, span = plain
            selected = prefixed_project(
                self._batch.projects, self._batch.display, item, span, project
            )
            return self._resolve_reference(
                selected, item, index, span, parsed, defer=defer
            )

        bare = _BARE_COMMIT.search(item)
        if bare is not None:
            short_sha = bare.group(0)
            span = [bare.start(), bare.end()]
            result = resolve_commit(
                self._batch,
                project,
                item,
                index,
                span,
                short_sha,
                repo_name=None,
                explicit_ref=None,
                defer=defer,
            )
            if result["status"] == "missing" and len(short_sha) < 40:
                return evidence_item(index, item, span=span, status="text")
            return result
        return evidence_item(index, item, status="text")

    def _resolve_reference(
        self,
        project: EvidenceProject,
        item: str,
        index: int,
        span: list[int] | None,
        parsed: Any,
        defer: list[DeferredFetch] | None = None,
    ) -> dict[str, object]:
        reference = parsed.rendered
        kind = parsed.kind
        if parsed.kind_type == "document":
            return resolve_document(
                self._batch, project, item, index, span, reference, parsed, defer=defer
            )
        if parsed.kind_type in {"stitch", "commit"}:
            return resolve_commit(
                self._batch,
                project,
                item,
                index,
                span,
                parsed.payload.sha or "",
                repo_name=parsed.payload.repo,
                explicit_ref=reference,
                defer=defer,
            )
        if parsed.kind_type in {"agent", "bead"}:
            url = self._batch.hosted_link(project, reference)
            return evidence_item(
                index,
                item,
                span=span,
                ref=reference,
                kind=kind,
                target="none",
                project=project,
                url=url,
                pinned=False,
                status="linked" if url else "unverified",
                reason=None if url else "no_hosted_url",
            )
        return evidence_item(
            index,
            item,
            span=span,
            ref=reference,
            kind=kind,
            target="none",
            project=project,
            status="local_only",
        )


def resolve_evidence_items(
    project_ref: str,
    items: Iterable[str],
    *,
    timeout: float = DEFAULT_EVIDENCE_RESOLVE_TIMEOUT,
    projects_root: Path | str | None = None,
    git_runner: EvidenceGitRunner = run_git,
    store_loader: Callable[[Path, int], SddStore] = resolve_sdd_store,
    inventory_loader: Callable[..., Any] = collect_repo_inventory,
) -> dict[str, object]:
    """Resolve evidence items, raising ``ValueError`` only for an unknown project."""
    started = time.monotonic()
    root = Path(projects_root) if projects_root is not None else sase_projects_dir()
    records = list_project_records(root, "all", include_home=True)
    display = ProjectRefDisplaySnapshot.from_records(records)
    project_key = display.project_key_for_ref(project_ref)
    if project_key is None:
        raise ValueError(f"unknown project reference: {project_ref}")
    projects = {
        record.project_name: EvidenceProject(
            key=record.project_name,
            label=effective_project_name(record),
            workspace=(
                Path(record.workspace_dir).expanduser()
                if record.workspace_dir
                else None
            ),
            enabled=record.state == "enabled" and record.is_project,
        )
        for record in records
    }
    if project_key not in projects:
        raise ValueError(f"unknown project reference: {project_ref}")
    resolver = _EvidenceResolver(
        projects,
        display,
        timeout=max(0.0, timeout - (time.monotonic() - started)),
        git_runner=git_runner,
        store_loader=store_loader,
        inventory_loader=inventory_loader,
    )
    return resolver.resolve(project_key, items)


__all__ = [
    "DEFAULT_EVIDENCE_RESOLVE_TIMEOUT",
    "EVIDENCE_RESOLVE_SCHEMA_VERSION",
    "resolve_evidence_items",
]
