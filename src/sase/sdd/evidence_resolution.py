"""Read-only, batch resolution of evidence strings to hosted GitHub URLs."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import re
import subprocess
import time
from pathlib import Path
from typing import Any

from sase.agents_sync.git import run_git
from sase.artifact_ref_operations import parse_artifact_ref, scan_artifact_refs
from sase.core.paths import sase_projects_dir
from sase.core.project_lifecycle_facade import list_project_records
from sase.core.project_lifecycle_wire import (
    ProjectRecordWire,
    effective_project_name,
)
from sase.project_display_names import ProjectRefDisplaySnapshot
from sase._git_remote import github_commit_url
from sase.repo_inventory import RepoRecord, collect_repo_inventory
from sase.sdd.evidence_resolution_commits import CommitCheck, check_project_commit
from sase.sdd.evidence_resolution_documents import (
    DocumentCheck,
    check_document,
    document_store_for_kind,
)
from sase.sdd.evidence_resolution_git import (
    EvidenceGitRunner,
    UncertainGitProbe,
    run_checked_git,
)
from sase.sdd.hosted_links import HostedLinkResolver
from sase.sdd.store import SddStore, resolve_sdd_store
from sase.workspace_provider.store import PRIMARY_WORKSPACE_NUM

EVIDENCE_RESOLVE_SCHEMA_VERSION = 1
DEFAULT_EVIDENCE_RESOLVE_TIMEOUT = 8.0
_BARE_COMMIT = re.compile(r"(?<![A-Za-z0-9_])[0-9a-f]{7,40}(?![A-Za-z0-9_])")
_HTTPS_URL = re.compile(r"https://\S+", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class _Project:
    key: str
    label: str
    workspace: Path | None
    enabled: bool


class _EvidenceResolver:
    """Resolve one batch against existing project records and repository clones."""

    def __init__(
        self,
        projects: Mapping[str, _Project],
        display: ProjectRefDisplaySnapshot,
        *,
        timeout: float,
        git_runner: EvidenceGitRunner = run_git,
        store_loader: Callable[[Path, int], SddStore] = resolve_sdd_store,
        inventory_loader: Callable[..., Any] = collect_repo_inventory,
    ) -> None:
        self.projects = dict(projects)
        self.display = display
        self.deadline = time.monotonic() + timeout
        self.git_runner = git_runner
        self.store_loader = store_loader
        self.inventory_loader = inventory_loader
        self._fetched_documents: set[Path] = set()
        self._failed_document_fetches: set[Path] = set()
        self._fetched_commits: set[Path] = set()
        self._failed_commit_fetches: set[Path] = set()
        self._stores: dict[str, SddStore | None] = {}
        self._hosted_links: dict[str, HostedLinkResolver | None] = {}
        self._inventories: dict[str, tuple[RepoRecord, ...] | None] = {}

    def resolve(self, project_key: str, items: Iterable[str]) -> dict[str, object]:
        project = self.projects[project_key]
        inputs = list(items)
        defer: list[tuple[str, Path, tuple[str, ...], str | None]] = []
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
            self._fetch_deferred(project, defer)
            rounds += 1
        return {
            "schema_version": EVIDENCE_RESOLVE_SCHEMA_VERSION,
            "project": project.key,
            "project_label": project.label,
            "items": output,
        }

    def _fetch_deferred(
        self,
        project: _Project,
        defer: list[tuple[str, Path, tuple[str, ...], str | None]],
    ) -> None:
        """Fetch deferred clones in parallel, run project first, at most 8 at once."""
        by_path: dict[Path, tuple[tuple[str, ...], set[str], set[str | None]]] = {}
        for kind, path, args, owner in defer:
            key = Path(path)
            if key in by_path:
                prev_args, kinds, owners = by_path[key]
                kinds.add(kind)
                owners.add(owner)
                if len(args) < len(prev_args):
                    by_path[key] = (args, kinds, owners)
            else:
                by_path[key] = (args, {kind}, {owner})
        ordered = sorted(
            by_path.items(),
            key=lambda kv: (
                0 if project.key in kv[1][2] else 1,
                sorted(k or "" for k in kv[1][2])[0] if kv[1][2] else "",
                str(kv[0]),
            ),
        )
        if self._remaining() <= 0:
            for path, (_args, kinds, _owners) in ordered:
                if "doc" in kinds:
                    self._failed_document_fetches.add(path)
                if "commit" in kinds:
                    self._failed_commit_fetches.add(path)
            return
        already = (
            set(self._fetched_documents)
            | set(self._fetched_commits)
            | set(self._failed_document_fetches)
            | set(self._failed_commit_fetches)
        )
        todo = [
            (path, args, kinds)
            for path, (args, kinds, _o) in ordered
            if path not in already
        ]
        if not todo:
            return

        def op_for(args: tuple[str, ...]) -> str:
            return (
                "artifact.resolve.document_fetch"
                if len(args) == 4
                else "artifact.resolve.commit_fetch"
            )

        successes: set[Path] = set()
        failures: set[Path] = set()

        def _one(job: tuple[Path, tuple[str, ...], set[str]]) -> tuple[Path, bool]:
            path, args, _kinds = job
            try:
                result = self.git_runner(
                    path,
                    list(args),
                    network=True,
                    op=op_for(args),
                    remaining_timeout=self._remaining,
                )
            except Exception:
                return path, False
            if result.returncode != 0:
                return path, False
            stderr = str(result.stderr or "").lower()
            if result.returncode == 128 and "budget exhausted" in stderr:
                return path, False
            return path, result.returncode == 0

        with ThreadPoolExecutor(max_workers=8) as pool:
            for path, ok in pool.map(_one, todo):
                if ok:
                    successes.add(path)
                else:
                    failures.add(path)
        for path, (_args, kinds, _owners) in ordered:
            if path in successes:
                if "doc" in kinds:
                    self._fetched_documents.add(path)
                if "commit" in kinds:
                    self._fetched_commits.add(path)
            elif path in failures:
                if "doc" in kinds:
                    self._failed_document_fetches.add(path)
                if "commit" in kinds:
                    self._failed_commit_fetches.add(path)

    def _resolve_item(
        self,
        project: _Project,
        item: str,
        index: int,
        defer: list | None = None,
    ) -> dict[str, object]:
        try:
            return self._resolve_item_inner(project, item, index, defer=defer)
        except UncertainGitProbe:
            return self._item(
                index, item, status="unverified", reason="remote_unavailable"
            )
        except Exception as exc:  # noqa: BLE001 - one bad item cannot fail the batch.
            try:
                from sase.sdd._git_config import SddGitCommandTimeout

                if isinstance(exc, SddGitCommandTimeout):
                    return self._item(
                        index, item, status="unverified", reason="remote_unavailable"
                    )
            except Exception:
                pass
            return self._item(
                index,
                item,
                status="text",
                reason=f"internal_error:{type(exc).__name__}",
            )

    def _resolve_item_inner(
        self,
        project: _Project,
        item: str,
        index: int,
        defer: list | None = None,
    ) -> dict[str, object]:
        if _HTTPS_URL.search(item):
            return self._item(index, item, status="text")

        candidates = scan_artifact_refs(item)
        if candidates:
            candidate = candidates[0]
            candidate_span = _byte_span_to_characters(
                item,
                candidate.candidate_span.start,
                candidate.candidate_span.end,
            )
            reference_start = candidate.candidate_span.start
            encoded = item.encode("utf-8")
            if encoded[candidate.sigil_span.start : candidate.sigil_span.end] == b"@":
                reference_start = candidate.sigil_span.end
            span = _byte_span_to_characters(
                item,
                reference_start,
                candidate.candidate_span.end,
            )
            if not candidate.well_formed:
                return self._item(
                    index,
                    item,
                    span=span,
                    status="text",
                    reason="invalid_reference",
                )
            try:
                parsed = parse_artifact_ref(candidate.reference)
            except Exception:
                return self._item(
                    index, item, span=span, status="text", reason="invalid_reference"
                )
            selected = self._prefixed_project(item, candidate_span, project)
            return self._resolve_reference(
                selected, item, index, span, parsed, defer=defer
            )

        plain = self._plain_reference(item)
        if plain is not None:
            parsed, span = plain
            selected = self._prefixed_project(item, span, project)
            return self._resolve_reference(
                selected, item, index, span, parsed, defer=defer
            )

        bare = _BARE_COMMIT.search(item)
        if bare is not None:
            short_sha = bare.group(0)
            span = [bare.start(), bare.end()]
            result = self._resolve_commit(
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
                return self._item(index, item, span=span, status="text")
            return result
        return self._item(index, item, status="text")

    def _prefixed_project(
        self,
        item: str,
        span: list[int] | None,
        default: _Project,
    ) -> _Project:
        if span is None:
            return default
        prefix = item[: span[0]].rstrip()
        if not prefix:
            return default
        matches: list[tuple[int, _Project]] = []
        for candidate in self.projects.values():
            if not candidate.enabled:
                continue
            aliases = tuple(
                alias
                for alias, key in self.display.aliases.items()
                if key == candidate.key
            )
            for label_or_alias in (candidate.label, *aliases):
                ref = label_or_alias.strip()
                if ref and prefix.casefold().endswith(ref.casefold()):
                    start = len(prefix) - len(ref)
                    if start == 0 or prefix[start - 1].isspace():
                        matches.append((len(ref), candidate))
        if not matches:
            return default
        longest = max(length for length, _candidate in matches)
        winners = {
            candidate.key: candidate
            for length, candidate in matches
            if length == longest
        }
        return next(iter(winners.values())) if len(winners) == 1 else default

    def _plain_reference(self, item: str) -> tuple[Any, list[int]] | None:
        """Parse a whole raw ref or a project-prefixed raw ref through Rust."""
        start = len(item) - len(item.lstrip())
        end = len(item.rstrip())
        if end <= start:
            return None
        raw = item[start:end]
        try:
            return parse_artifact_ref(raw), [start, end]
        except Exception:
            pass

        content = item[start:]
        prefix_matches: list[tuple[int, _Project, str]] = []
        for candidate in self.projects.values():
            if not candidate.enabled:
                continue
            aliases = tuple(
                alias
                for alias, key in self.display.aliases.items()
                if key == candidate.key
            )
            for label_or_alias in (candidate.label, *aliases):
                prefix = label_or_alias.strip()
                if not prefix:
                    continue
                folded_prefix = prefix.casefold() + " "
                if content[: len(folded_prefix)].casefold() != folded_prefix:
                    continue
                prefix_matches.append((len(prefix), candidate, prefix))
        if not prefix_matches:
            return None
        longest = max(length for length, _candidate, _prefix in prefix_matches)
        winners = [
            (candidate, prefix)
            for length, candidate, prefix in prefix_matches
            if length == longest
        ]
        if len({candidate.key for candidate, _prefix in winners}) != 1:
            return None
        selected, prefix = winners[0]
        ref_start = start + len(prefix) + 1
        ref_end = len(item.rstrip())
        try:
            return parse_artifact_ref(item[ref_start:ref_end]), [ref_start, ref_end]
        except Exception:
            return None

    def _resolve_reference(
        self,
        project: _Project,
        item: str,
        index: int,
        span: list[int] | None,
        parsed: Any,
        defer: list | None = None,
    ) -> dict[str, object]:
        reference = parsed.rendered
        kind = parsed.kind
        if parsed.kind_type == "document":
            return self._resolve_document(
                project, item, index, span, reference, parsed, defer=defer
            )
        if parsed.kind_type in {"stitch", "commit"}:
            return self._resolve_commit(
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
            url = self._hosted_link(project, reference)
            return self._item(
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
        return self._item(
            index,
            item,
            span=span,
            ref=reference,
            kind=kind,
            target="none",
            project=project,
            status="local_only",
        )

    def _resolve_document(
        self,
        project: _Project,
        item: str,
        index: int,
        span: list[int] | None,
        reference: str,
        parsed: Any,
        defer: list | None = None,
    ) -> dict[str, object]:
        path = parsed.payload.path or ""
        kind = parsed.kind
        check = self._check_document(project, kind, path, reference, defer=defer)
        target_project = project
        status = "linked" if check.status == "found" else check.status
        if status == "absent":
            hits: list[tuple[_Project, DocumentCheck]] = []
            unresolved = False
            for other in self.projects.values():
                if other.key == project.key or not other.enabled:
                    continue
                other_store = self._store(other)
                if (
                    other_store is None
                    or document_store_for_kind(other_store, kind) is None
                ):
                    continue
                other_check = self._check_document(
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
                url=self._hosted_link(project, reference),
                reason=check.reason,
            )
        return self._item(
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

    def _check_document(
        self,
        project: _Project,
        kind: str,
        path: str,
        reference: str,
        defer: list | None = None,
    ) -> DocumentCheck:
        return check_document(
            self._store(project),
            kind,
            path,
            current_url=self._hosted_link(project, reference),
            git_runner=self.git_runner,
            remaining_timeout=self._remaining,
            fetched_clones=self._fetched_documents,
            failed_clones=self._failed_document_fetches,
            defer=defer,
            project_key=project.key,
        )

    def _resolve_commit(
        self,
        project: _Project,
        item: str,
        index: int,
        span: list[int] | None,
        sha: str,
        *,
        repo_name: str | None,
        explicit_ref: str | None,
        defer: list | None = None,
    ) -> dict[str, object]:
        primary = self._check_project_commit(project, sha, repo_name, defer=defer)
        selected = project
        result = primary
        status = primary.status
        if status == "missing" and project.workspace is not None:
            hits: list[tuple[_Project, CommitCheck]] = []
            unresolved = False
            for other in self.projects.values():
                if other.key == project.key or not other.enabled:
                    continue
                check = self._check_project_commit(other, sha, repo_name, defer=defer)
                if check.status in {"linked", "unverified"}:
                    if check.status == "linked":
                        hits.append((other, check))
                    else:
                        unresolved = True
                elif check.status == "ambiguous":
                    return self._item(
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
                tuple[str | None, str | None], list[tuple[_Project, CommitCheck]]
            ] = {}
            for hit_project, hit in hits:
                groups.setdefault((hit.url, hit.revision), []).append(
                    (hit_project, hit)
                )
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
                    owner = self._commit_hit_owner(project, members, revision)
                    selected = owner if owner is not None else members[0][0]
                    result = members[0][1]
                    status = "linked_other"
            elif unresolved:
                status = "unverified"
                result = CommitCheck("unverified", reason="remote_unavailable")
            else:
                status = "missing"
                result = CommitCheck("missing", reason="absent")
        return self._item(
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

    def _check_project_commit(
        self,
        project: _Project,
        sha: str,
        repo_name: str | None,
        defer: list | None = None,
    ) -> CommitCheck:
        inventory_error = False
        if project.key not in self._inventories:
            try:
                inventory = self.inventory_loader(project=project.key)
                self._inventories[project.key] = tuple(inventory.records)
            except Exception:
                self._inventories[project.key] = None
                inventory_error = True
        records = self._inventories[project.key]
        return check_project_commit(
            project.key,
            sha,
            repo_name,
            records=records,
            inventory_error=inventory_error or records is None,
            git_runner=self.git_runner,
            remaining_timeout=self._remaining,
            fetched_repos=self._fetched_commits,
            failed_fetches=self._failed_commit_fetches,
            defer=defer,
        )

    def _commit_hit_owner(
        self,
        project: _Project,
        members: list[tuple[_Project, CommitCheck]],
        revision: str | None,
    ) -> _Project | None:
        """Choose the labelled project for one collapsed commit hit group."""
        keys = {member.key for member, _hit in members}
        if project.key in keys:
            return project
        primaries: list[_Project] = []
        for member, _hit in members:
            records = self._inventories.get(member.key)
            if not records:
                try:
                    inventory = self.inventory_loader(project=member.key)
                    records = tuple(inventory.records)
                except Exception:
                    records = ()
                self._inventories[member.key] = records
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

    def _store(self, project: _Project) -> SddStore | None:
        if project.key not in self._stores:
            if project.workspace is None:
                self._stores[project.key] = None
            else:
                try:
                    self._stores[project.key] = self.store_loader(
                        project.workspace,
                        PRIMARY_WORKSPACE_NUM,
                    )
                except Exception:
                    self._stores[project.key] = None
        return self._stores[project.key]

    def _hosted_link(self, project: _Project, reference: str) -> str | None:
        if project.key not in self._hosted_links:
            store = self._store(project)
            if store is None:
                self._hosted_links[project.key] = None
            else:
                try:
                    self._hosted_links[project.key] = HostedLinkResolver(
                        store,
                        project=project.key,
                        primary_root=project.workspace,
                        git_runner=self._run_hosted_link_git,
                    )
                except Exception:
                    self._hosted_links[project.key] = None
        links = self._hosted_links[project.key]
        if links is None:
            return None
        try:
            return links.artifact_url(reference)
        except Exception:
            return None

    def _run_hosted_link_git(
        self,
        cwd: Path,
        args: list[str],
        *,
        network: bool = False,
        op: str = "agents_sync.git",
    ) -> subprocess.CompletedProcess[str]:
        return run_checked_git(
            self.git_runner,
            cwd,
            args,
            network=network,
            op=op,
            remaining_timeout=self._remaining,
        )

    def _item(
        self,
        index: int,
        item: str,
        *,
        status: str,
        span: list[int] | None = None,
        ref: str | None = None,
        kind: str | None = None,
        target: str = "none",
        project: _Project | None = None,
        url: str | None = None,
        pinned: bool = False,
        revision: str | None = None,
        reason: str | None = None,
    ) -> dict[str, object]:
        return {
            "index": index,
            "input": item,
            "span": span,
            "ref": ref,
            "kind": kind,
            "target": target,
            "project": None if project is None else project.key,
            "project_label": None if project is None else project.label,
            "url": url,
            "pinned": pinned,
            "revision": revision,
            "status": status,
            "reason": reason,
        }

    def _remaining(self) -> float:
        return max(0.0, self.deadline - time.monotonic())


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
        record.project_name: _Project(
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


def _byte_span_to_characters(text: str, start: int, end: int) -> list[int] | None:
    encoded = text.encode("utf-8")
    if start < 0 or end < start or end > len(encoded):
        return None
    try:
        return [
            len(encoded[:start].decode("utf-8")),
            len(encoded[:end].decode("utf-8")),
        ]
    except UnicodeDecodeError:
        return None


__all__ = [
    "DEFAULT_EVIDENCE_RESOLVE_TIMEOUT",
    "EVIDENCE_RESOLVE_SCHEMA_VERSION",
    "resolve_evidence_items",
]
