"""Audit captures that an agents sidecar published before the capture gate.

The gate (:mod:`sase.agents_sync.prompt_archive.capture_gate`) protects new
publications only. This read-only audit finds the objects already on a sidecar's
remote-tracking branch whose bytes are not known to be public elsewhere.

It compares blob IDs, not paths, so it also covers files captured on other
machines. The count is an upper bound: a public repository this machine does not
know cannot vouch for its bytes. Names and digests of private files go only into
an owner-only report, and nothing is fetched, deleted, or rewritten.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
import os
from pathlib import Path
import subprocess

from sase._git_remote import git_remotes_match
from sase._repo_inventory_models import RepoRecord
from sase.agents_sync.models import ProjectTarget
from sase.agents_sync.prompt_archive.archive_objects import (
    ARCHIVE_OBJECT_ROOT,
    canonical_archive_object_digest,
)
from sase.agents_sync.prompt_archive.private_store import (
    private_store_directory,
    write_private_json,
)
from sase.agents_sync.prompt_archive.protection import publication_text_bytes
from sase.core.paths import validate_sase_project_name
from sase.core.prompt_artifact_staging import PROMPT_ARTIFACT_MANIFEST_NAME

PRIVATE_AUDIT_DIRECTORY = "agents-capture-audit"
_AUDIT_SCHEMA_VERSION = 1
_GIT_TIMEOUT_SECONDS = 120
_OBJECT_LINK_PATTERN = (
    f"{ARCHIVE_OBJECT_ROOT}/sha256/[0-9a-f]{{2}}/[0-9a-f]{{64}}"  # git grep -E
)


class CaptureAuditError(RuntimeError):
    """Raised when one sidecar could not be audited."""


@dataclass(frozen=True, slots=True)
class CaptureAudit:
    """One project's result, safe to print: it names no object and no file."""

    project: str
    unproven: int
    report_path: Path
    unscanned_repos: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _PublishedObject:
    digest: str
    path: str
    blob: str
    size_bytes: int


def audit_published_captures(
    target: ProjectTarget, repositories: Sequence[RepoRecord]
) -> CaptureAudit | None:
    """Audit *target*'s sidecar, or return ``None`` when it is verified private.

    *repositories* are the project's inventory rows. Raises
    :class:`CaptureAuditError` when the sidecar's published objects cannot be
    read, so a broken clone is never mistaken for a clean one.
    """

    from sase.bead.attachments.remote_visibility import resolve_remote_visibility

    visibility = resolve_remote_visibility(target.remote_url)
    if visibility == "private":
        return None
    validate_sase_project_name(target.project_key)
    revision, published = _published_objects(target.sidecar_path)
    public, unscanned = _public_blobs(
        target, repositories, wanted={item.blob for item in published}
    )
    unproven = [item for item in published if item.blob not in public]
    prompts = _linking_prompts(target.sidecar_path, revision) if unproven else {}
    sources = _local_sources(target) if unproven else {}
    report_path = (
        private_store_directory(PRIVATE_AUDIT_DIRECTORY) / f"{target.project_key}.json"
    )
    write_private_json(
        report_path,
        {
            "schema_version": _AUDIT_SCHEMA_VERSION,
            "audited_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "project": target.project,
            "sidecar_visibility": visibility,
            "sidecar_revision": revision,
            "published_objects": len(published),
            "unproven_objects": len(unproven),
            "unscanned_repositories": list(unscanned),
            "objects": [
                {
                    "sha256": item.digest,
                    "path": item.path,
                    "size_bytes": item.size_bytes,
                    "content": _content_kind(target.sidecar_path, item.blob),
                    "prompts": sorted(prompts.get(item.digest, ())),
                    "source_paths": sorted(sources.get(item.digest, ())),
                }
                for item in unproven
            ],
        },
    )
    return CaptureAudit(target.project, len(unproven), report_path, unscanned)


def _published_objects(sidecar: Path) -> tuple[str, tuple[_PublishedObject, ...]]:
    """Return the audited upstream commit and every object it tracks."""

    if not sidecar.is_dir():
        raise CaptureAuditError("no local clone of the agents sidecar")
    resolved = _git(sidecar, "rev-parse", "--verify", "@{upstream}^{commit}")
    if resolved is None:
        raise CaptureAuditError("the agents sidecar clone has no upstream branch")
    revision = resolved.decode().strip()
    listed = _git(
        sidecar, "ls-tree", "-r", "-l", "-z", revision, "--", ARCHIVE_OBJECT_ROOT
    )
    if listed is None:
        raise CaptureAuditError("could not list published objects")
    published: list[_PublishedObject] = []
    for row in os.fsdecode(listed).split("\0"):
        meta, separator, path = row.partition("\t")
        if not separator:
            continue
        _mode, kind, blob, size = meta.split()
        if kind != "blob":
            continue
        # A stray file is still published bytes, so it is audited by path.
        digest = canonical_archive_object_digest(path) or ""
        published.append(_PublishedObject(digest, path, blob, int(size)))
    return revision, tuple(published)


def _public_blobs(
    target: ProjectTarget, repositories: Iterable[RepoRecord], *, wanted: set[str]
) -> tuple[set[str], tuple[str, ...]]:
    """Return the *wanted* blobs public repositories hold, and who was unscanned."""

    from sase.bead.attachments.provenance import (
        checkout_origin_url,
        remote_tracking_default_commit,
    )
    from sase.bead.attachments.remote_visibility import resolve_remote_visibility

    public: set[str] = set()
    unscanned: list[str] = []
    if not wanted:
        return public, ()
    for record in repositories:
        if record.kind == "sidecar" and record.name == "agents":
            continue
        checkout = _existing_checkout(record)
        origin = None if checkout is None else checkout_origin_url(checkout)
        if checkout is None or origin is None:
            unscanned.append(record.name)
            continue
        if git_remotes_match(origin, target.remote_url):
            continue
        visibility = resolve_remote_visibility(origin)
        if visibility == "private":
            continue
        commit = remote_tracking_default_commit(checkout)
        reachable = (
            _reachable_objects(checkout, commit, wanted)
            if visibility == "public" and commit is not None
            else None
        )
        if reachable is None:
            unscanned.append(record.name)
        else:
            public |= reachable
    return public, tuple(sorted(dict.fromkeys(unscanned)))


def _existing_checkout(record: RepoRecord) -> Path | None:
    for raw in (record.path, *(clone.path for clone in record.clones)):
        if raw and Path(raw).expanduser().is_dir():
            return Path(raw).expanduser()
    return None


def _reachable_objects(
    checkout: Path, commit: str, wanted: set[str]
) -> set[str] | None:
    """Return the *wanted* objects reachable from *commit*, or None on failure.

    A partial clone prints the blobs it never downloaded as ``?<id>``. They are
    reachable all the same, so they count, and nothing is fetched to check them.
    """

    listed = _git(
        checkout,
        "rev-list",
        "--objects",
        "--no-object-names",
        "--missing=print",
        commit,
    )
    if listed is None:
        return None
    return wanted & {line.removeprefix("?") for line in listed.decode().splitlines()}


def _linking_prompts(sidecar: Path, revision: str) -> dict[str, set[str]]:
    """Map each object digest to the published prompts that link it."""

    prompts: dict[str, set[str]] = defaultdict(set)
    found = _git(
        sidecar,
        "grep",
        "-z",
        "-o",
        "-E",
        _OBJECT_LINK_PATTERN,
        revision,
        "--",
        "prompts",
    )
    for line in os.fsdecode(found or b"").splitlines():
        location, separator, link = line.partition("\0")
        digest = canonical_archive_object_digest(link)
        if separator and digest is not None:
            prompts[digest].add(location.removeprefix(f"{revision}:"))
    return prompts


def _local_sources(target: ProjectTarget) -> dict[str, set[str]]:
    """Map digests to source paths recorded by this machine's workspaces."""

    from sase.core.rust import require_rust_binding

    parse = require_rust_binding("prompt_artifact_manifest_parse")
    sources: dict[str, set[str]] = defaultdict(set)
    for root in dict.fromkeys((target.primary_checkout, *target.primary_roots)):
        manifest = root / ".sase" / "artifacts" / PROMPT_ARTIFACT_MANIFEST_NAME
        try:
            rows = parse(manifest.read_bytes())
        except OSError:
            continue
        for row in rows:
            if row.get("sha256") and row.get("source_path"):
                sources[row["sha256"]].add(row["source_path"])
    return sources


def _content_kind(sidecar: Path, blob: str) -> str:
    data = _git(sidecar, "cat-file", "blob", blob)
    if data is None:
        return "unreadable"
    return "text" if publication_text_bytes(data) else "binary"


def _git(repo: Path, *args: str) -> bytes | None:
    """Run one local, read-only git query; return None when it fails."""

    try:
        result = subprocess.run(
            ["git", *args],
            cwd=repo,
            capture_output=True,
            check=False,
            timeout=_GIT_TIMEOUT_SECONDS,
            env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_OPTIONAL_LOCKS": "0"},
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout if result.returncode == 0 else None


__all__ = [
    "PRIVATE_AUDIT_DIRECTORY",
    "CaptureAudit",
    "CaptureAuditError",
    "audit_published_captures",
]
