"""Canonical project keys for attachment stores and the upload outbox.

Stores and outboxes live under ``<sase home>/projects/<key>``, where the key
is the registered project's directory name (``gh_owner__repo``). Managed
checkouts name the same project by its raw workspace key (``owner/repo``), so
every lookup resolves through the project registry first.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sase.bead.attachments.upload.errors import AttachmentProjectKeyError
from sase.core.paths import is_safe_path_component, sase_projects_dir

if TYPE_CHECKING:
    from sase.workspace_provider.marker import CheckoutMarker


def resolve_project_key(
    bead_context: Any | None = None, *, cwd: str | Path | None = None
) -> str | None:
    """Return the canonical project key for outbox and store paths.

    An explicit project key on *bead_context* (``project_key``, ``project``,
    or ``context.project``) wins over the checkout that owns *cwd* (derived
    from *bead_context* first, then the process directory). Returns ``None``
    when nothing names a project, and raises :class:`AttachmentProjectKeyError`
    when something does but no registered project matches it.
    """
    effective_cwd = _context_cwd(bead_context, cwd)
    key = _context_project_key(bead_context)
    if key:
        return _project_for_explicit_key(key, effective_cwd)
    return _project_for_checkout(effective_cwd)


def _context_project_key(bead_context: Any | None) -> str | None:
    if bead_context is None:
        return None
    nested = getattr(bead_context, "context", None)
    for candidate in (
        getattr(bead_context, "project_key", None),
        getattr(bead_context, "project", None),
        getattr(nested, "project", None) if nested is not None else None,
    ):
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    return None


def _context_cwd(bead_context: Any | None, cwd: str | Path | None) -> str | Path | None:
    if cwd is not None:
        return cwd
    if bead_context is None:
        return None
    nested = getattr(bead_context, "context", None)
    ownership = getattr(bead_context, "ownership_context", None)
    for source in (bead_context, ownership, nested):
        if source is None:
            continue
        for attr in (
            "primary_workspace",
            "primary_checkout_dir",
            "checkout_dir",
            "invocation_cwd",
        ):
            value = getattr(source, attr, None)
            if isinstance(value, (str, Path)) and str(value).strip():
                return value
    return None


def _project_for_explicit_key(key: str, cwd: str | Path | None) -> str:
    """Canonicalize a caller-supplied project key, alias, or ``owner/repo``."""
    from sase.project_aliases import resolve_project_alias_ref

    try:
        canonical = resolve_project_alias_ref(key)
    except Exception:
        canonical = key
    if is_safe_path_component(canonical):
        return canonical
    marker = _checkout_marker(cwd)
    if marker is not None and marker.project_key == key:
        project = _project_for_checkout(cwd)
    else:
        project = _project_for_owner_repo(key)
    if project is None:
        raise AttachmentProjectKeyError(key)
    return project


def _project_for_owner_repo(key: str) -> str | None:
    """Return the project registered at the ``owner/repo`` checkout *key*.

    The registry's matcher falls back to a bare basename, which could pick a
    fork or a namesake. A store lookup must not cross projects, so only a
    checkout that really sits at ``owner/repo`` counts.
    """
    from sase.macro._parsing import resolve_known_project_ref
    from sase.macro.loader import get_known_project_workspaces

    try:
        known = get_known_project_workspaces(include_states="all")
        project = resolve_known_project_ref(key, known)
    except Exception:
        return None
    if project is None or known[project].parts[-2:] != tuple(key.split("/")):
        return None
    return project


def _project_for_checkout(cwd: str | Path | None) -> str | None:
    """Return the canonical project of the checkout that owns *cwd*."""
    from sase.bead.project_name import infer_project_name_from_cwd

    try:
        project = infer_project_name_from_cwd(None if cwd is None else str(cwd))
    except Exception:
        project = None
    marker = _checkout_marker(cwd)
    if marker is None:
        return project
    project = _project_for_marker_primary(project, marker)
    if project is not None:
        return project
    key = marker.project_key
    if not key or is_safe_path_component(key):
        # A single-component key already names one projects child, so an
        # unregistered checkout can still own a store and an outbox there.
        return key or None
    raise AttachmentProjectKeyError(key)


def _checkout_marker(cwd: str | Path | None) -> CheckoutMarker | None:
    """Return the marker of the managed checkout that owns *cwd*, if any."""
    from sase.workspace_provider.marker import find_marker_from_cwd

    try:
        found = find_marker_from_cwd(os.getcwd() if cwd is None else str(cwd))
    except Exception:
        return None
    return None if found is None else found[1]


def _project_for_marker_primary(
    project: str | None, marker: CheckoutMarker
) -> str | None:
    """Return the project registered at *marker*'s own primary checkout.

    Inference matches a marker by its primary's basename, which a fork or a
    stray project can share. The recorded primary path decides between them,
    so one project's private bytes never reach another project's store.
    """
    from sase.bead.project_name import scan_projects_for_cwd

    primary = marker.primary_workspace_dir.strip()
    if not primary:
        return project
    try:
        if project is not None:
            registered = _registered_primary(project)
            if registered is None or _same_checkout(registered, primary):
                return project
        scanned = scan_projects_for_cwd(primary.rstrip("/"), exact=True)
    except Exception:
        return None
    if scanned is None or not _same_checkout(str(scanned[1]), primary):
        return None
    return scanned[0]


def _registered_primary(project: str) -> str | None:
    """Return the primary checkout recorded in *project*'s spec, if any."""
    from sase.ace.patch.project_spec_path import preferred_project_spec_path
    from sase.workspace_provider.utils import parse_workspace_dir

    project_dir = str(sase_projects_dir() / project)
    return parse_workspace_dir(preferred_project_spec_path(project_dir, project))


def _same_checkout(left: str, right: str) -> bool:
    return Path(left).expanduser().resolve() == Path(right).expanduser().resolve()


__all__ = ["resolve_project_key"]
