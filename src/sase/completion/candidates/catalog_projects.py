"""Catalog fetchers backed by project lifecycle records.

Repos, workspace numbers, and Patches all start from the same project record
set; see :mod:`sase.completion.candidates.catalog` for the import contract.
"""

from __future__ import annotations

import json
import os
import re
from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING

from sase.completion.candidates.catalog_support import (
    dedupe,
    project_records_and_snapshot,
)
from sase.completion.candidates.protocol import Candidate

if TYPE_CHECKING:
    from sase.core.project_lifecycle_wire import ProjectRecordWire


def _read_json_object(path: Path) -> dict[str, object] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def _workspace_state_root() -> Path:
    override = os.environ.get("SASE_WORKSPACE_ROOT", "").strip()
    if override:
        return Path(override)
    xdg = os.environ.get("XDG_STATE_HOME")
    if xdg:
        return Path(xdg) / "sase" / "workspaces"
    return Path.home() / ".local" / "state" / "sase" / "workspaces"


def _workspace_nums_from_registry(path: Path) -> list[tuple[int, str]]:
    payload = _read_json_object(path)
    if payload is None:
        return []
    raw = payload.get("workspaces")
    if not isinstance(raw, dict):
        return []
    found: list[tuple[int, str]] = []
    for key, value in raw.items():
        try:
            number = int(key)
        except (TypeError, ValueError):
            continue
        role = ""
        if isinstance(value, dict):
            role = str(value.get("role") or "")
        found.append((number, role))
    return found


def repo_source_path(_project: str | None) -> Path | None:
    """Return the cache-invalidation path for repo candidates."""
    from sase.core.paths import sase_projects_dir

    return sase_projects_dir()


def repo_candidates(project: str | None) -> list[Candidate]:
    """Return known repo display names from the read-only inventory."""
    from sase.repo_inventory import collect_repo_inventory, repo_display_name

    inventory = collect_repo_inventory(project=project)
    candidates = [
        Candidate(repo_display_name(record), f"{record.kind} · {record.project}")
        for record in inventory.records
    ]
    return dedupe(candidates)


def workspace_source_path(_project: str | None) -> Path | None:
    """Return the cache-invalidation path for workspace candidates."""
    from sase.core.paths import sase_projects_dir

    return sase_projects_dir()


def workspace_candidates(project: str | None) -> list[Candidate]:
    """Return each project's workspace numbers, primary first."""
    records, snapshot = project_records_and_snapshot(project)
    state_root = _workspace_state_root()
    candidates: list[Candidate] = []
    for record in records:
        if not record.is_project:
            continue
        label = snapshot.label_for(record.project_name)
        candidates.append(Candidate("0", f"{label} primary"))
        seen = {0}
        registry_paths = [
            state_root / record.project_name / "registry.json",
        ]
        workspace_dir = (record.workspace_dir or "").strip()
        if workspace_dir:
            parent = Path(workspace_dir).expanduser()
            registry_paths.append(parent.parent / "registry.json")
            registry_paths.append(parent / ".sase" / "registry.json")
        for registry_path in registry_paths:
            for number, role in _workspace_nums_from_registry(registry_path):
                if number in seen:
                    continue
                seen.add(number)
                candidates.append(
                    Candidate(str(number), f"{label} {role or 'workspace'}")
                )
    return dedupe(candidates)


def patch_source_path(_project: str | None) -> Path | None:
    """Return the cache-invalidation path for Patch candidates."""
    from sase.core.paths import sase_projects_dir

    return sase_projects_dir()


def project_tag_source_path(_project: str | None) -> Path | None:
    """Return the newest of the paths project tag candidates come from.

    Those are the projects directory and the user's config files. The config
    directory itself stands in for a deleted overlay. This runs on every cached
    completion, so it stats files without importing the config package.
    """
    from sase.core.paths import machine_name_path, sase_projects_dir, user_config_dir

    config_dir = user_config_dir()
    paths = (
        sase_projects_dir(),
        config_dir,
        *config_dir.glob("sase*.yml"),
        machine_name_path(),
    )
    return max(paths, key=_mtime_ns)


def _mtime_ns(path: Path) -> int:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return 0


def project_tag_candidates(_project: str | None) -> list[Candidate]:
    """Return project names for ``+<project>`` completion.

    Values are bare project names (the shell re-adds the ``+`` marker as
    the completion prefix). Enabled projects come first, then configured
    projects this machine has not set up, each sorted case-insensitively.
    Only launchable, non-system projects whose display name is in the tag
    grammar are offered; ``home`` is never offered, matching the TUI menu.

    This stays off provider detection (and the ``sase.macro`` /
    ``sase.workspace_provider`` packages) so the ``completion candidates``
    fast path never pays for plugin loads or process spawns; a tag that
    resolves to a provider-less project fails at launch with the usual D3
    diagnostic.
    """
    from sase.core.paths import sase_projects_dir
    from sase.core.project_lifecycle_facade import list_project_records
    from sase.core.project_lifecycle_wire import effective_project_name
    from sase.project_tags.catalog import is_project_tag_name

    records = [
        record
        for record in list_project_records(
            sase_projects_dir(), ("enabled", "disabled"), include_home=False
        )
        if record.is_project and not record.system_managed
    ]
    names = [
        name
        for record in records
        if record.state == "enabled" and record.launchable
        for name in (effective_project_name(record),)
        if is_project_tag_name(name)
    ]
    try:
        missing = _names_not_set_up(records)
    except Exception:  # noqa: BLE001 - broken config keeps registered projects.
        missing = []
    return dedupe(
        [
            *(Candidate(name) for name in sorted(names, key=str.casefold)),
            *(
                Candidate(name, "not set up")
                for name in sorted(missing, key=str.casefold)
            ),
        ]
    )


def _names_not_set_up(records: list[ProjectRecordWire]) -> list[str]:
    """Return configured project names that no record here appears to cover.

    Only the providers can match repositories exactly. This compares names and
    directory keys instead, and leaves out anything doubtful. A launch checks
    the full match.
    """
    from sase.config._sources import load_project_config
    from sase.core.project_lifecycle_wire import effective_project_name
    from sase.project_tags.catalog import is_project_tag_name

    config, _sources = load_project_config()
    specs = config.get("projects") or {}
    keys = [record.project_name.casefold() for record in records]
    taken = {
        name.casefold()
        for record in records
        for name in (effective_project_name(record), *record.aliases)
    } | {"home", *keys}
    folded = Counter(str(name).casefold() for name in specs)
    return [
        name
        for name, spec in specs.items()
        if isinstance(name, str)
        and is_project_tag_name(name)
        and name.casefold() not in taken
        and folded[name.casefold()] == 1
        and isinstance(spec, dict)
        and isinstance(repo := spec.get("repo"), str)
        and repo.strip()
        and not _has_repo_key(repo, keys)
    ]


def _has_repo_key(repo: str, keys: list[str]) -> bool:
    """Return whether a directory key such as ``gh_owner__repo`` names *repo*."""
    provider, _, rest = repo.strip().casefold().rpartition(":")
    owner, _, name = rest.strip("/").removesuffix(".git").rpartition("/")
    if not owner or provider == "git":
        return name in keys
    # A second checkout of one repository gets a numbered key.
    slug = re.escape(f"_{owner.rsplit('/', 1)[-1]}__{name}")
    return any(re.search(rf"{slug}(-\d+)?$", key) for key in keys)


def patch_candidates(project: str | None) -> list[Candidate]:
    """Return Patch names parsed from each project's ``.sase`` files."""
    from sase.core.rust import require_rust_binding

    records, snapshot = project_records_and_snapshot(project)
    parse = require_rust_binding("parse_patch_project_bytes")
    candidates: list[Candidate] = []
    for record in records:
        project_label = snapshot.label_for(record.project_name)
        for raw_path in (record.project_file, record.archive_file):
            if not raw_path:
                continue
            path = Path(raw_path)
            try:
                payload = path.read_bytes()
            except OSError:
                continue
            try:
                parsed = parse(str(path), payload)
            except Exception:
                continue
            if not isinstance(parsed, list):
                continue
            for item in parsed:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name") or "")
                if not name:
                    continue
                status = str(item.get("status") or "")
                display = str(item.get("project_display_name") or "") or project_label
                description = " · ".join(part for part in (status, display) if part)
                candidates.append(Candidate(name, description))
    return dedupe(candidates)


__all__ = [
    "patch_candidates",
    "patch_source_path",
    "project_tag_candidates",
    "project_tag_source_path",
    "repo_candidates",
    "repo_source_path",
    "workspace_candidates",
    "workspace_source_path",
]
