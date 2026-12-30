"""Resolve which project's memory, in which checkout, a read command means.

``sase memory read`` and ``show`` share this resolver. Other ``sase memory``
subcommands keep :func:`~sase.memory.cli_common.resolve_memory_cli_project`,
which knows registered checkouts only.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
import shlex
from typing import TYPE_CHECKING, Literal

from sase.content_layout import LayoutCollisionError
from sase.memory.paths import memory_read_root
from sase.memory.selector_models import MemorySelectorError, memory_selector_error

if TYPE_CHECKING:
    from sase.core.project_lifecycle_wire import ProjectRecordWire
    from sase.macro._glossary_catalog_projects import EditorGlossaryProject

# `sase.macro` is imported inside functions: the pager and scheduler import this
# package on cold paths, and the glossary catalog imports it back.

MemoryTargetKind = Literal["project", "linked", "external"]


@dataclass(frozen=True, slots=True)
class MemoryReadTarget:
    """The memory one ``read``/``show`` command reads.

    ``key`` is the project's directory key, or the opened name of a repo that is
    not a registered project. ``opened`` says whether this run opened
    ``checkout``. ``own`` marks the reader's own project, which behaves exactly
    as if no project had been named.

    ``command_ref`` is a ``-p`` value that resolves back to ``checkout``, or
    ``None`` when only running from inside it does. ``named`` is false when the
    current directory, not ``-p``, selected this target.
    """

    key: str
    display_name: str
    kind: MemoryTargetKind
    checkout: Path
    opened: bool = False
    own: bool = False
    named: bool = True
    command_ref: str | None = None


@dataclass(frozen=True, slots=True)
class _OpenedCheckout:
    """One checkout this run opened, from either of its open markers."""

    names: tuple[str, ...]
    kind: Literal["linked", "external"]
    path: Path
    primary_dir: Path | None = None


class _ReadContext:
    """The reader's launch state plus the enabled projects it can name."""

    def __init__(self, cwd: Path) -> None:
        from sase._observed_repo_markers import run_checkout_dir
        from sase.agent.launch_project import (
            bound_launch_project_key,
            run_artifacts_root,
        )

        self.cwd = cwd
        self.artifacts_root = run_artifacts_root()
        self.launch_key = bound_launch_project_key(self.artifacts_root)
        checkout = (
            run_checkout_dir(self.artifacts_root)
            if self.launch_key is not None
            else None
        )
        self.run_checkout = (
            Path(checkout) if checkout is not None and Path(checkout).is_dir() else None
        )
        self._reader_key = self.launch_key
        self._reader_resolved = self.launch_key is not None
        self._records: tuple[ProjectRecordWire, ...] | None = None

    @property
    def records(self) -> tuple[ProjectRecordWire, ...]:
        """Return the enabled projects, loaded only when a lookup needs them."""
        if self._records is None:
            from sase.macro.glossary_catalog import enabled_project_records

            self._records = enabled_project_records(None)
        return self._records

    @property
    def reader_key(self) -> str | None:
        """Return the reader's project, inferred from ``cwd`` outside any run."""
        if not self._reader_resolved:
            from sase.agent.launch_project import resolve_launch_project_key

            self._reader_key = resolve_launch_project_key(self.cwd)
            self._reader_resolved = True
        return self._reader_key

    def project(self, ref: str) -> EditorGlossaryProject | None:
        from sase.macro._glossary_catalog_projects import select_project

        return select_project(ref, self.records, launch_workspace=None)

    def in_run_checkout(self, path: Path) -> bool:
        from sase._observed_repo_markers import is_inside_checkout

        return self.run_checkout is not None and is_inside_checkout(
            str(path), str(self.run_checkout)
        )


def resolve_memory_read_target(
    project_ref: str | None, *, cwd: Path | None = None
) -> MemoryReadTarget | None:
    """Resolve the target *project_ref* or the current directory selects.

    Returns ``None`` when no project was named and *cwd* is not another
    project's checkout, so the caller keeps reading from *cwd*. Raises
    :class:`MemorySelectorError` when a named project has no readable checkout.
    """
    directory = (cwd or Path.cwd()).resolve(strict=False)
    context = _ReadContext(directory)
    ref = (project_ref or "").strip().removeprefix("+").strip()
    if not ref:
        if project_ref:
            raise _target_error("project name must not be empty")
        return _directory_target(context)
    target = _own_target(ref, context) or _foreign_target(ref, context)
    if target.own:
        return target
    return replace(
        target, command_ref=_command_ref((target.display_name, ref), target, context)
    )


def memory_reader_roots(cwd: Path | None = None) -> tuple[Path, ...]:
    """Return the directories the reader may paste a suggested command into."""
    context = _ReadContext((cwd or Path.cwd()).resolve(strict=False))
    roots = [context.cwd]
    if context.run_checkout is not None:
        roots.append(context.run_checkout.resolve(strict=False))
    return tuple(dict.fromkeys(roots))


# --- the reader's own project ----------------------------------------------


def _own_target(ref: str, context: _ReadContext) -> MemoryReadTarget | None:
    """Return the reader's own checkout when *ref* names the reader's project."""
    reader_key = context.reader_key
    if reader_key is None:
        return None
    project = context.project(ref)
    if ref.casefold() != reader_key.casefold() and (
        project is None or project.key != reader_key
    ):
        return None
    checkout = context.run_checkout or _checkout_containing(context.cwd, project)
    return MemoryReadTarget(
        key=reader_key,
        display_name=reader_key if project is None else project.name,
        kind="project",
        checkout=checkout,
        own=True,
    )


def _checkout_containing(cwd: Path, project: EditorGlossaryProject | None) -> Path:
    """Return the project checkout around *cwd*, or its registered one."""
    from sase.workspace_provider.marker import find_marker_from_cwd

    found = find_marker_from_cwd(str(cwd))
    if found is not None:
        return Path(found[0])
    return cwd if project is None else project.workspace_dir


# --- other projects ---------------------------------------------------------


def _foreign_target(ref: str, context: _ReadContext) -> MemoryReadTarget:
    """Return an opened checkout for *ref*, else its registered one."""
    project = context.project(ref)
    # The run's own opens win. Checkouts it only observes belong to other
    # workspaces, so they count only when the run opened none of its own.
    for opened in (_owned_opens(context), _observed_opens(context)):
        target = _opened_target(ref, project, opened, context)
        if target is not None:
            return target
    if project is not None:
        return MemoryReadTarget(
            key=project.key,
            display_name=project.name,
            kind="project",
            checkout=project.workspace_dir,
        )
    if _is_configured_linked_repo(ref, context):
        command = f'sase repo open {shlex.quote(ref)} -r "<why>"'
        if context.run_checkout is not None and not context.in_run_checkout(
            context.cwd
        ):
            command = f"(cd {shlex.quote(str(context.run_checkout))} && {command})"
        raise _target_error(
            f"linked repo {ref} is not open in this run; open it first with `{command}`"
        )
    if ref.casefold() == "home":
        raise _target_error("home memory belongs to no project; read it without -p")
    from sase.project_tags.catalog import project_not_set_up_message

    raise _target_error(
        project_not_set_up_message(ref)
        or f"project ref {ref!r} did not resolve to an enabled workspace"
    )


def _opened_target(
    ref: str,
    project: EditorGlossaryProject | None,
    opened: Sequence[_OpenedCheckout],
    context: _ReadContext,
) -> MemoryReadTarget | None:
    """Return the one checkout in *opened* that *ref* means, if any."""
    wanted = {name.casefold() for name in _ref_names(ref)}
    matches = {
        item.path: item
        for item in opened
        if any(name.casefold() in wanted for name in item.names)
        or (
            project is not None
            and (owner := _opened_project(item, context)) is not None
            and owner.key == project.key
        )
    }
    if not matches:
        return None
    if len(matches) > 1:
        paths = "\n".join(f"  {path}" for path in sorted(matches))
        raise _target_error(
            f"{ref} matches several checkouts opened by this run; "
            f"run the command without -p from inside the one you mean:\n{paths}"
        )
    return _target_for_opened(next(iter(matches.values())), context)


def _target_for_opened(
    opened: _OpenedCheckout, context: _ReadContext
) -> MemoryReadTarget:
    owner = _opened_project(opened, context)
    return MemoryReadTarget(
        key=opened.names[0] if owner is None else owner.key,
        display_name=opened.names[0] if owner is None else owner.name,
        kind=opened.kind if owner is None else "project",
        checkout=opened.path,
        opened=True,
    )


def _directory_target(context: _ReadContext) -> MemoryReadTarget | None:
    """Return the other project whose memory the current directory holds."""
    if context.launch_key is None or not _has_memory(context.cwd):
        return None
    for item in (*_owned_opens(context), *_observed_opens(context)):
        if context.cwd.is_relative_to(item.path):
            target = _target_for_opened(item, context)
            break
    else:
        if context.in_run_checkout(context.cwd):
            return None
        from sase.macro._glossary_catalog_projects import (
            glossary_project_record_for_workspace,
            project_from_record,
        )

        record = glossary_project_record_for_workspace(context.cwd, context.records)
        project = None if record is None else project_from_record(record)
        if project is None:
            return None
        target = MemoryReadTarget(
            key=project.key,
            display_name=project.name,
            kind="project",
            checkout=context.cwd,
        )
    if target.key == context.launch_key:
        return None
    return replace(
        target,
        checkout=context.cwd,
        named=False,
        command_ref=_command_ref(
            (target.display_name,), replace(target, checkout=context.cwd), context
        ),
    )


def _command_ref(
    candidates: Iterable[str], target: MemoryReadTarget, context: _ReadContext
) -> str | None:
    """Return the first ``-p`` value that leads back to *target*'s checkout."""
    expected = target.checkout.resolve(strict=False)
    for candidate in dict.fromkeys(candidates):
        if _own_target(candidate, context) is not None:
            continue
        try:
            resolved = _foreign_target(candidate, context)
        except MemorySelectorError:
            continue
        if resolved.checkout.resolve(strict=False) == expected:
            return candidate
    return None


# --- the run's opened checkouts ---------------------------------------------


def _owned_opens(context: _ReadContext) -> tuple[_OpenedCheckout, ...]:
    from sase.linked_repos import linked_repo_metadata_from_env, opened_repo_records

    primaries = {
        str(entry.get("name")): str(entry.get("primary_dir") or "")
        for entry in linked_repo_metadata_from_env()
    }
    return _existing_opens(
        _OpenedCheckout(
            names=_opened_names(record["name"], record.get("ref")),
            kind="external" if record["kind"] == "external" else "linked",
            path=Path(record["workspace_dir"]),
            primary_dir=(
                Path(primary)
                if record["kind"] == "linked"
                and (primary := primaries.get(record["name"]))
                else None
            ),
        )
        for record in opened_repo_records(context.artifacts_root).values()
        if record["workspace_dir"]
    )


def _observed_opens(context: _ReadContext) -> tuple[_OpenedCheckout, ...]:
    from sase._observed_repo_markers import observed_repo_records

    return _existing_opens(
        _OpenedCheckout(
            names=_opened_names(record.name, record.ref),
            kind=record.kind,
            path=Path(record.workspace_dir),
        )
        for record in observed_repo_records(context.artifacts_root).values()
    )


def _existing_opens(
    opened: Iterable[_OpenedCheckout],
) -> tuple[_OpenedCheckout, ...]:
    return tuple(
        replace(item, path=item.path.resolve(strict=False))
        for item in opened
        if item.path.is_dir()
    )


def _opened_names(name: str, ref: str | None) -> tuple[str, ...]:
    return tuple(dict.fromkeys(item for item in (name, ref) if item))


def _opened_project(
    opened: _OpenedCheckout, context: _ReadContext
) -> EditorGlossaryProject | None:
    """Return the registered project *opened* is a checkout of, if any.

    A shared name alone is not proof: a linked repo may carry the name of an
    unrelated project.
    """
    from sase.macro._glossary_catalog_projects import project_from_record

    for record in context.records:
        project = project_from_record(record)
        if project is not None and project.workspace_dir in {
            opened.path,
            None
            if opened.primary_dir is None
            else opened.primary_dir.expanduser().resolve(strict=False),
        }:
            return project
    project = context.project(opened.names[0])
    if project is None:
        return None
    if opened.kind == "external" and _provider_ref_name(opened.names[0]) is None:
        # A bare external name is by definition the project it was opened from.
        return project
    return project if _same_origin(opened.path, project.workspace_dir) else None


def _same_origin(left: Path, right: Path) -> bool:
    from sase._git_remote import git_remotes_match
    from sase._git_worktree import worktree_origin

    left_origin, right_origin = worktree_origin(left), worktree_origin(right)
    return (
        left_origin is not None
        and right_origin is not None
        and git_remotes_match(left_origin, right_origin)
    )


def _ref_names(ref: str) -> tuple[str, ...]:
    """Return *ref* plus the canonical name an open of it is recorded under."""
    canonical = _provider_ref_name(ref)
    return (ref,) if canonical is None else (ref, canonical)


def _provider_ref_name(ref: str) -> str | None:
    from sase.external_repos import ExternalRepoRefError, parse_external_repo_ref

    try:
        return parse_external_repo_ref(ref).canonical_name
    except ExternalRepoRefError:
        return None


def _is_configured_linked_repo(ref: str, context: _ReadContext) -> bool:
    """Whether *ref* is a linked repo that this run could still open."""
    from sase.linked_repos import linked_repo_metadata_from_env

    return context.artifacts_root is not None and any(
        str(entry.get("name")) == ref for entry in linked_repo_metadata_from_env()
    )


def _has_memory(root: Path) -> bool:
    try:
        return memory_read_root(root) is not None
    except LayoutCollisionError:
        return True


def _target_error(message: str) -> MemorySelectorError:
    return memory_selector_error(message, "unknown_scope")


__all__ = [
    "MemoryReadTarget",
    "MemoryTargetKind",
    "memory_reader_roots",
    "resolve_memory_read_target",
]
