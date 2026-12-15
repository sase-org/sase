"""Seed missing bead pages inside the bead-store commit that births a bead.

Page addresses are lexical, so every link surface can name a bead's page the
moment the bead exists. Full pages are published only by a ``SASE_BEAD``
tagged commit or ``sase bead pages refresh``, which left most beads (filed
tasks, research beads, unlaunched epics) linking to a page that was never
written. Seeding closes that gap: the bead-store commit choke points call
:func:`seed_missing_bead_pages` under the store write lock, before they
compute their change set, so a new bead's page lands in the same sidecar
commit that created the bead.

A seed is the ordinary page renderer fed only the bead store and an empty
association index, so it never pays for a store-wide association scan. It
never overwrites an existing page (a seed must not regress a full page) and
never touches the ``pages/README.md`` roster. Tagged-commit publication and
``sase bead pages refresh`` keep overwriting seeds with full pages.
"""

from __future__ import annotations

from collections.abc import Iterable
import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING

from sase.bead_pages.paths import bead_lineage_root, bead_page_path

if TYPE_CHECKING:
    from sase.sdd.store import SddStore

_logger = logging.getLogger(__name__)

_STREAM_DIR_PARTS = ("events", "streams")
_STREAM_SUFFIX = ".jsonl"
_ISSUE_CREATED = "issue_created"
_ISSUE_REMOVED = "issue_removed"


def seed_missing_bead_pages(
    beads_dir: Path | str,
    *,
    changed_paths: Iterable[str] | None = None,
    store: SddStore | None = None,
    primary_root: Path | str | None = None,
    project: str | None = None,
) -> tuple[Path, ...]:
    """Write seed pages for touched beads whose page file is missing.

    *changed_paths* are the pending bead-state changes relative to the beads
    repository root (``None`` lists them from git). Every bead born in a
    changed ``events/streams/<id>.jsonl`` stream is a touched bead. When each
    touched bead already has a page the call returns without opening the
    bead store.

    Seeds are written only into a hosted beads sidecar whose clone is
    *beads_dir* itself. *store*, *primary_root*, and *project* are resolved
    from the clone's owning checkout when omitted.

    Returns the written page paths. Never raises: a bead mutation must never
    fail because of page seeding, so any error logs a warning and returns
    ``()`` with no page left behind.
    """

    try:
        return _seed_missing_bead_pages(
            Path(beads_dir),
            changed_paths=changed_paths,
            store=store,
            primary_root=primary_root,
            project=project,
        )
    except Exception as exc:  # noqa: BLE001 - seeding is best-effort.
        _logger.warning("Could not seed bead pages: %s", str(exc) or type(exc).__name__)
        return ()


def _seed_missing_bead_pages(
    beads_dir: Path,
    *,
    changed_paths: Iterable[str] | None,
    store: SddStore | None,
    primary_root: Path | str | None,
    project: str | None,
) -> tuple[Path, ...]:
    # Pages live at the beads repository root, so only a store that owns its
    # whole repository (a split beads sidecar clone) can carry them.
    if not (beads_dir / ".git").exists():
        return ()
    if changed_paths is None:
        changed_paths = _changed_stream_paths(beads_dir)
    missing = {
        bead_id
        for bead_id in _born_ids_in_streams(beads_dir, changed_paths)
        if not (beads_dir / bead_page_path(bead_id)).is_file()
    }
    if not missing:
        return ()

    context = _hosted_seed_context(
        beads_dir,
        store=store,
        primary_root=primary_root,
        project=project,
    )
    if context is None:
        return ()
    resolved_store, resolved_root, resolved_project = context
    payloads = _render_missing_lineage_pages(
        beads_dir,
        lineages=frozenset(bead_lineage_root(bead_id) for bead_id in missing),
        store=resolved_store,
        primary_root=resolved_root,
        project=resolved_project,
    )
    return _write_new_pages(payloads)


def _valid_ids(bead_ids: Iterable[str]) -> Iterable[str]:
    for bead_id in bead_ids:
        try:
            bead_page_path(bead_id)
        except ValueError:
            continue
        yield bead_id.strip()


def _born_ids_in_streams(beads_dir: Path, changed_paths: Iterable[str]) -> set[str]:
    """Return the live bead IDs created by each changed event stream.

    A plan bead owns its stream and its non-plan children live there too, so
    the stream's own name is not enough: a new phase appended to an epic's
    stream must still be noticed. This is only a fast-path probe; rendering
    reads the authoritative store, so an unreadable stream falls back to its
    stem and a schema surprise costs at most one store read.
    """

    born: set[str] = set()
    for relpath in changed_paths:
        parts = Path(relpath).parts
        if len(parts) < 3 or tuple(parts[-3:-1]) != _STREAM_DIR_PARTS:
            continue
        if not parts[-1].endswith(_STREAM_SUFFIX):
            continue
        stem = parts[-1][: -len(_STREAM_SUFFIX)]
        stream = beads_dir / relpath
        if not stream.is_file():
            continue
        try:
            born.update(_valid_ids(_stream_born_ids(stream)))
        except (OSError, UnicodeDecodeError, ValueError):
            born.update(_valid_ids((stem,)))
    return born


def _stream_born_ids(stream: Path) -> set[str]:
    created: set[str] = set()
    removed: set[str] = set()
    with stream.open(encoding="utf-8") as handle:
        for line in handle:
            if _ISSUE_CREATED not in line and _ISSUE_REMOVED not in line:
                continue
            event = json.loads(line)
            if not isinstance(event, dict):
                continue
            operation = event.get("operation")
            issue_id = event.get("issue_id")
            if operation == _ISSUE_CREATED and isinstance(issue_id, str):
                created.add(issue_id)
                removed.discard(issue_id)
            elif operation == _ISSUE_REMOVED:
                if isinstance(issue_id, str):
                    removed.add(issue_id)
                payload = event.get("payload")
                cascade = (
                    payload.get("cascade_removed_issue_ids")
                    if isinstance(payload, dict)
                    else None
                )
                if isinstance(cascade, list):
                    removed.update(item for item in cascade if isinstance(item, str))
    return created - removed


def _changed_stream_paths(beads_dir: Path) -> tuple[str, ...]:
    """List changed and staged event streams relative to *beads_dir*."""

    from sase.sdd._git import run_sdd_git

    pathspec = "/".join(_STREAM_DIR_PARTS) + "/"
    paths: dict[str, None] = {}
    for args, op in (
        (
            [
                "ls-files",
                "--modified",
                "--others",
                "--exclude-standard",
                "-z",
                "--",
                pathspec,
            ],
            "bead_pages.seed.changed_streams",
        ),
        (
            ["diff", "--cached", "--name-only", "-z", "--", pathspec],
            "bead_pages.seed.staged_streams",
        ),
    ):
        result = run_sdd_git(
            args,
            cwd=beads_dir,
            capture_output=True,
            check=False,
            op=op,
        )
        if result.returncode != 0:
            # An unborn HEAD has nothing staged against it; the worktree
            # listing above still names every new stream.
            continue
        for entry in result.stdout.split(b"\x00"):
            if entry:
                paths.setdefault(entry.decode(), None)
    return tuple(paths)


def _hosted_seed_context(
    beads_dir: Path,
    *,
    store: SddStore | None,
    primary_root: Path | str | None,
    project: str | None,
) -> tuple[SddStore, Path, str | None] | None:
    """Return the hosted store that owns *beads_dir*, or ``None`` to skip."""

    from sase.sdd.checkout_anchor import resolve_checkout_anchor

    anchor_path = beads_dir if primary_root is None else primary_root
    anchor = resolve_checkout_anchor(anchor_path)
    root = anchor.primary_root
    if _same_path(root, beads_dir):
        # No managed checkout owns this clone (for example a hidden host
        # clone), so commit and agent links have no primary to resolve
        # against; later publication or a refresh fills its pages.
        return None
    if store is None:
        from sase.sdd.plan_refs import workspace_context_for_plan_resolution
        from sase.sdd.store import resolve_sdd_store

        store = resolve_sdd_store(*workspace_context_for_plan_resolution(root))
    # The same gate tagged-commit publication uses, plus proof that the
    # store's beads clone is the repository being committed.
    if not store.is_sidecar_storage or store.beads_dir is None:
        return None
    if not _same_path(store.beads_dir, beads_dir):
        return None
    return store, root, project or anchor.project_name


def _render_missing_lineage_pages(
    beads_dir: Path,
    *,
    lineages: frozenset[str],
    store: SddStore,
    primary_root: Path,
    project: str | None,
) -> tuple[tuple[Path, bytes], ...]:
    from sase.bead.cli_detail import IssueDetailIndex
    from sase.bead.store_locator import open_bead_project_for_beads_dir
    from sase.bead_pages.associations import BeadAssociationIndex
    from sase.bead_pages.rendering import render_bead_page_detail_bytes
    from sase.sdd.hosted_links import hosted_link_resolver

    with open_bead_project_for_beads_dir(beads_dir) as view:
        all_issues = tuple(view.list_issues())
    targets = tuple(
        sorted(
            (
                issue
                for issue in all_issues
                if bead_lineage_root(issue.id) in lineages
                and not (beads_dir / bead_page_path(issue.id)).is_file()
            ),
            key=lambda issue: issue.id,
        )
    )
    if not targets:
        return ()
    resolver = hosted_link_resolver(
        store,
        project=project,
        primary_root=primary_root,
    )
    empty_index = BeadAssociationIndex(by_bead={})
    detail_index = IssueDetailIndex.from_issues(all_issues)
    return tuple(
        (
            beads_dir / bead_page_path(issue.id),
            render_bead_page_detail_bytes(
                detail_index.resolve(issue),
                all_issues,
                empty_index,
                link_resolver=resolver,
            ),
        )
        for issue in targets
    )


def _write_new_pages(payloads: tuple[tuple[Path, bytes], ...]) -> tuple[Path, ...]:
    """Create each page that is still missing; undo every write on failure.

    A partial seed must not leave stray pages behind: the commit choke points
    treat any leftover worktree file as unfinished bead state.
    """

    written: list[Path] = []
    created_dirs: list[Path] = []
    try:
        for path, payload in payloads:
            if path.exists():
                continue
            # Pages sit at ``pages/<root>/<file>``: at most two new levels.
            created_dirs.extend(
                directory
                for directory in (path.parent, path.parent.parent)
                if not directory.is_dir()
            )
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as handle:
                written.append(path)
                handle.write(payload)
    except BaseException:
        for path in written:
            path.unlink(missing_ok=True)
        for directory in sorted(
            set(created_dirs), key=lambda item: len(item.parts), reverse=True
        ):
            try:
                directory.rmdir()
            except OSError:
                pass
        raise
    return tuple(written)


def _same_path(left: Path | str, right: Path | str) -> bool:
    return Path(left).expanduser().resolve(strict=False) == Path(
        right
    ).expanduser().resolve(strict=False)


__all__ = ["seed_missing_bead_pages"]
