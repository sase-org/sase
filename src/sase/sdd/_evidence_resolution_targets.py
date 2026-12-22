"""Resolve one parsed document or commit across every known project."""

from __future__ import annotations

from typing import Any

from sase._git_remote import github_commit_url
from sase.sdd._evidence_resolution_batch import EvidenceBatch
from sase.sdd._evidence_resolution_fetches import DeferredFetch
from sase.sdd._evidence_resolution_types import EvidenceProject, evidence_item
from sase.sdd.evidence_resolution_commits import CommitCheck
from sase.sdd.evidence_resolution_documents import (
    DocumentCheck,
    document_store_for_kind,
)


def resolve_document(
    batch: EvidenceBatch,
    project: EvidenceProject,
    item: str,
    index: int,
    span: list[int] | None,
    reference: str,
    parsed: Any,
    defer: list[DeferredFetch] | None = None,
) -> dict[str, object]:
    """Resolve a document in its own project, then in one unique other project."""
    path = parsed.payload.path or ""
    kind = parsed.kind
    check = batch.check_document(project, kind, path, reference, defer=defer)
    target_project = project
    status = "linked" if check.status == "found" else check.status
    if status == "absent":
        hits: list[tuple[EvidenceProject, DocumentCheck]] = []
        unresolved = False
        for other in batch.projects.values():
            if other.key == project.key or not other.enabled:
                continue
            other_store = batch.store(other)
            if (
                other_store is None
                or document_store_for_kind(other_store, kind) is None
            ):
                continue
            other_check = batch.check_document(
                other, kind, path, reference, defer=defer
            )
            if other_check.status == "found":
                hits.append((other, other_check))
            elif other_check.status == "unverified":
                unresolved = True
        if len(hits) > 1:
            check = DocumentCheck("missing", reason="ambiguous")
            status = "missing"
        elif len(hits) == 1 and not unresolved:
            target_project, check = hits[0]
            status = "linked_other"
        elif unresolved:
            status = "unverified"
            check = DocumentCheck("unverified", reason="remote_unavailable")
        else:
            check = DocumentCheck("missing", reason="absent")
            status = "missing"
    elif status == "unverified":
        pass
    if status == "unverified" and check.url is None:
        check = DocumentCheck(
            "unverified",
            url=batch.hosted_link(project, reference),
            reason=check.reason,
        )
    return evidence_item(
        index,
        item,
        span=span,
        ref=reference,
        kind=kind,
        target="document",
        project=target_project,
        url=check.url,
        pinned=status in {"linked", "linked_other"},
        revision=check.revision,
        status=status,
        reason=check.reason,
    )


def resolve_commit(
    batch: EvidenceBatch,
    project: EvidenceProject,
    item: str,
    index: int,
    span: list[int] | None,
    sha: str,
    *,
    repo_name: str | None,
    explicit_ref: str | None,
    defer: list[DeferredFetch] | None = None,
) -> dict[str, object]:
    """Resolve a commit in its own project, then in one unique other project."""
    primary = batch.check_commit(project, sha, repo_name, defer=defer)
    selected = project
    result = primary
    status = primary.status
    if status == "missing" and project.workspace is not None:
        hits: list[tuple[EvidenceProject, CommitCheck]] = []
        unresolved = False
        for other in batch.projects.values():
            if other.key == project.key or not other.enabled:
                continue
            check = batch.check_commit(other, sha, repo_name, defer=defer)
            if check.status in {"linked", "unverified"}:
                if check.status == "linked":
                    hits.append((other, check))
                else:
                    unresolved = True
            elif check.status == "ambiguous":
                return evidence_item(
                    index,
                    item,
                    span=span,
                    ref=explicit_ref or sha,
                    kind="commit",
                    target="commit",
                    project=project,
                    status="missing",
                    reason="ambiguous",
                )
        groups: dict[
            tuple[str | None, str | None], list[tuple[EvidenceProject, CommitCheck]]
        ] = {}
        for hit_project, hit in hits:
            groups.setdefault((hit.url, hit.revision), []).append((hit_project, hit))
        if len(groups) > 1:
            status = "missing"
            result = CommitCheck("missing", reason="ambiguous")
        elif len(groups) == 1:
            _key, members = next(iter(groups.items()))
            if unresolved:
                status = "unverified"
                result = CommitCheck("unverified", reason="remote_unavailable")
            else:
                _url, revision = _key
                owner = _commit_hit_owner(batch, project, members, revision)
                selected = owner if owner is not None else members[0][0]
                result = members[0][1]
                status = "linked_other"
        elif unresolved:
            status = "unverified"
            result = CommitCheck("unverified", reason="remote_unavailable")
        else:
            status = "missing"
            result = CommitCheck("missing", reason="absent")
    return evidence_item(
        index,
        item,
        span=span,
        ref=explicit_ref or sha,
        kind="commit",
        target="commit",
        project=selected,
        url=result.url,
        pinned=status in {"linked", "linked_other"},
        revision=result.revision,
        status=status,
        reason=result.reason,
    )


def _commit_hit_owner(
    batch: EvidenceBatch,
    project: EvidenceProject,
    members: list[tuple[EvidenceProject, CommitCheck]],
    revision: str | None,
) -> EvidenceProject | None:
    """Choose the labelled project for one collapsed commit hit group."""
    keys = {member.key for member, _hit in members}
    if project.key in keys:
        return project
    primaries: list[EvidenceProject] = []
    for member, _hit in members:
        records = batch.commit_owner_records(member)
        for record in records:
            if record.kind != "primary":
                continue
            try:
                url = github_commit_url(
                    record.remote_url or "", provider=None, sha=revision or ""
                )
            except Exception:
                url = None
            if url is not None and url == members[0][1].url:
                primaries.append(member)
                break
    if primaries:
        primaries.sort(key=lambda m: m.key)
        return primaries[0]
    ordered = sorted({m.key: m for m, _h in members}.values(), key=lambda m: m.key)
    return ordered[0] if ordered else None


__all__ = ["resolve_commit", "resolve_document"]
