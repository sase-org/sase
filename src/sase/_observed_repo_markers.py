"""Markers for repository opens that belong to another workspace.

A run owes commits only for checkouts in its own workspace. Opening a clone from
another workspace is allowed and audited, but the run only *observes* it, so the
open is recorded here instead of in the owned markers written by
:mod:`sase._linked_repo_markers`. The separate file is deliberate: no reader of the
owned markers can mistake an observed checkout for a commit obligation, and
rewriting those markers cannot drop an observation.

Ownership is decided once, when the open is recorded. Readers trust the file an
open landed in and never classify it again.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, replace
import json
import os
from pathlib import Path
from typing import Any

from sase._linked_repo_config import normalize_path
from sase._linked_repo_markers import OpenedRepoKind
from sase.core.atomic_json import write_text_atomic
from sase.core.paths import is_under
from sase.env_contracts import (
    SASE_ACTIVE_PROJECT_DIR_ENV,
    SASE_AGENT_WORKSPACE_NUM_ENV,
    SASE_WORKSPACE_DIR_ENV_VARS,
    provider_project_dir_from_env,
)

OBSERVED_REPOS_FILENAME = "observed_repo_workspaces.json"

_OBSERVED_SCHEMA_VERSION = 1
_OBSERVED_RECORDS_KEY = "observed_repos"
_RUN_PROJECT_FILE_ENV = "SASE_AGENT_PROJECT_FILE"
_VCS_WORKSPACE_NUM_ENV = "SASE_GIT_WORKSPACE_NUM"


@dataclass(frozen=True)
class OpenedCheckout:
    """One opened checkout plus the host workspace it was opened for.

    ``host_primary_dir`` is ``None`` when the open could not name the project
    whose workspace number was requested. ``machine_scoped`` marks a hidden
    sidecar, which every workspace selector resolves to the same path.
    """

    path: str
    workspace_num: int
    host_project_file: str
    host_primary_dir: str | None
    machine_scoped: bool = False


@dataclass(frozen=True)
class _RunWorkspaceBinding:
    """The workspace this run was launched into, independent of its cwd."""

    workspace_num: int | None
    checkout_dir: str | None
    project_file: str | None
    primary_dirs: frozenset[str]


@dataclass(frozen=True)
class ObservedOpen:
    """Why one open is observed: the run's workspace differs from the opened one.

    ``same_project`` is ``None`` when the projects could not be compared.
    """

    run_workspace_num: int
    run_checkout_dir: str | None
    run_project_file: str | None
    same_project: bool | None


@dataclass(frozen=True)
class ObservedRepoRecord:
    """One persisted observation, keyed on disk by its normalized checkout path."""

    name: str
    kind: OpenedRepoKind
    workspace_dir: str
    workspace_num: int
    run_workspace_num: int
    reason: str = ""
    opened_at: str = ""
    ref: str | None = None
    memory_prompted: bool = False
    memory_target_project: str | None = None


def classify_observed_open(
    opened: OpenedCheckout, artifact_root: Path
) -> ObservedOpen | None:
    """Return the observation facts for *opened*, or ``None`` when the run owns it.

    An unknown run workspace number keeps the open owned, because nothing then
    shows that the checkout belongs to anyone else.
    """
    from sase.workspace_provider.ownership import normalize_workspace_num

    run = _run_workspace_binding(artifact_root)
    if run.workspace_num is None or is_inside_checkout(opened.path, run.checkout_dir):
        return None
    same_project = _is_run_project(opened, run)
    if same_project is not False and (
        opened.machine_scoped
        or normalize_workspace_num(opened.workspace_num)
        == normalize_workspace_num(run.workspace_num)
    ):
        return None
    return ObservedOpen(
        run_workspace_num=run.workspace_num,
        run_checkout_dir=run.checkout_dir,
        run_project_file=run.project_file,
        same_project=same_project,
    )


def run_checkout_dir(artifact_root: Path | None) -> str | None:
    """Return the checkout this run was launched into, independent of its cwd."""
    return _run_workspace_binding(artifact_root).checkout_dir


def record_observed_repo(artifact_root: Path, record: ObservedRepoRecord) -> None:
    """Persist *record*, keeping observations of every other checkout path.

    Best-effort, like the owned markers: a failed write never fails an open.
    """
    path = normalize_path(record.workspace_dir)
    records = observed_repo_records(artifact_root)
    records[path] = replace(record, workspace_dir=path)
    payload = {
        "schema_version": _OBSERVED_SCHEMA_VERSION,
        _OBSERVED_RECORDS_KEY: {
            key: {
                field: value
                for field, value in asdict(records[key]).items()
                if value is not None
                and not (field == "memory_prompted" and value is False)
            }
            for key in sorted(records)
        },
    }
    try:
        artifact_root.mkdir(parents=True, exist_ok=True)
        write_text_atomic(
            artifact_root / OBSERVED_REPOS_FILENAME,
            json.dumps(payload, indent=2, sort_keys=True) + "\n",
        )
    except OSError:
        pass


def observed_repo_records(
    artifact_root: Path | None,
) -> dict[str, ObservedRepoRecord]:
    """Return observed opens keyed by normalized checkout path."""
    if artifact_root is None:
        return {}
    entries = _read_json_object(artifact_root / OBSERVED_REPOS_FILENAME).get(
        _OBSERVED_RECORDS_KEY
    )
    if not isinstance(entries, Mapping):
        return {}
    records: dict[str, ObservedRepoRecord] = {}
    for path, item in entries.items():
        record = _parse_observed_record(path, item)
        if record is not None:
            records[record.workspace_dir] = record
    return records


def mark_observed_repo_memory_prompted(
    artifact_root: Path | None,
    workspace_dir: str,
    *,
    target_project: str | None = None,
) -> bool:
    """Record that an observed open printed a ``sase memory read`` prompt."""
    if artifact_root is None:
        return False
    normalized_dir = normalize_path(workspace_dir)
    if not normalized_dir:
        return False
    records = observed_repo_records(artifact_root)
    existing = records.get(normalized_dir)
    if existing is None:
        return False
    cleaned_target = (
        target_project.strip()
        if isinstance(target_project, str) and target_project.strip()
        else None
    )
    record_observed_repo(
        artifact_root,
        replace(
            existing,
            memory_prompted=True,
            memory_target_project=cleaned_target,
        ),
    )
    return True


def _parse_observed_record(path: object, item: object) -> ObservedRepoRecord | None:
    if not isinstance(path, str) or not path or not isinstance(item, Mapping):
        return None
    name = _text(item.get("name"))
    kind = _repo_kind(item.get("kind"))
    workspace_num = _workspace_num(item.get("workspace_num"))
    run_workspace_num = _workspace_num(item.get("run_workspace_num"))
    if not name or kind is None or workspace_num is None or run_workspace_num is None:
        return None
    memory_prompted = item.get("memory_prompted") is True
    memory_target_project = (
        _text(item.get("memory_target_project")) or None if memory_prompted else None
    )
    return ObservedRepoRecord(
        name=name,
        kind=kind,
        workspace_dir=path,
        workspace_num=workspace_num,
        run_workspace_num=run_workspace_num,
        reason=_text(item.get("reason")),
        opened_at=_text(item.get("opened_at")),
        ref=_text(item.get("ref")) or None,
        memory_prompted=memory_prompted,
        memory_target_project=memory_target_project,
    )


def _repo_kind(value: object) -> OpenedRepoKind | None:
    if value == "linked":
        return "linked"
    if value == "external":
        return "external"
    return None


def _run_workspace_binding(artifact_root: Path | None) -> _RunWorkspaceBinding:
    """Resolve the run's own workspace from launch state, never from the cwd.

    An agent may ``cd`` into a foreign checkout before opening a repo, and a
    requested ``-p`` or ``-w`` describes the target, so neither is evidence.
    """
    from sase.workspace_provider.marker import read_marker

    meta: Mapping[str, Any] = (
        {}
        if artifact_root is None
        else _read_json_object(artifact_root / "agent_meta.json")
    )
    meta_checkout = _optional_path(meta.get("workspace_dir"))
    checkout = (
        _optional_path(os.environ.get(SASE_ACTIVE_PROJECT_DIR_ENV))
        or meta_checkout
        or _optional_path(provider_project_dir_from_env())
        or next(
            (
                path
                for key in SASE_WORKSPACE_DIR_ENV_VARS
                if (path := _optional_path(os.environ.get(key)))
            ),
            None,
        )
    )
    marker = read_marker(checkout) if checkout else None

    candidates: list[object] = [os.environ.get(SASE_AGENT_WORKSPACE_NUM_ENV)]
    if meta_checkout is None or meta_checkout == checkout:
        # Metadata for a checkout the run has since left names the wrong number.
        candidates.append(meta.get("workspace_num"))
    candidates.append(os.environ.get(_VCS_WORKSPACE_NUM_ENV))
    if marker is not None:
        candidates.append(marker.workspace_num)
    workspace_num = next(
        (num for value in candidates if (num := _workspace_num(value)) is not None),
        None,
    )

    project_file = _optional_path(os.environ.get(_RUN_PROJECT_FILE_ENV))
    primary_dirs = {
        path
        for path in (
            _project_primary_dir(project_file),
            _optional_path(marker.primary_workspace_dir) if marker else None,
        )
        if path is not None
    }
    return _RunWorkspaceBinding(
        workspace_num=workspace_num,
        checkout_dir=checkout,
        project_file=project_file,
        primary_dirs=frozenset(primary_dirs),
    )


def _project_primary_dir(project_file: str | None) -> str | None:
    if project_file is None:
        return None
    from sase.workspace_provider.utils import parse_workspace_dir

    try:
        return _optional_path(parse_workspace_dir(project_file))
    except (OSError, ValueError):
        return None


def is_inside_checkout(path: str, checkout_dir: str | None) -> bool:
    """Whether *path* sits in *checkout_dir* and not in one nested below it.

    A run bound to a broad directory such as the user's home contains every
    managed workspace on the machine, so the nearest checkout marker decides.
    """
    if checkout_dir is None or not is_under(Path(path), Path(checkout_dir)):
        return False
    from sase.workspace_provider.marker import find_marker_from_cwd

    found = find_marker_from_cwd(normalize_path(path))
    if found is None:
        return True
    nearest = normalize_path(found[0])
    return nearest == checkout_dir or not is_under(Path(nearest), Path(checkout_dir))


def _is_run_project(opened: OpenedCheckout, run: _RunWorkspaceBinding) -> bool | None:
    """Whether the opened workspace belongs to the run's project, if knowable.

    Primary checkouts are compared first. The hidden legacy open can carry the
    linked repo's own ProjectSpec, whose path says nothing about the host.
    """
    host_primary = _optional_path(opened.host_primary_dir)
    if host_primary is not None and run.primary_dirs:
        return host_primary in run.primary_dirs
    host_file = _optional_path(opened.host_project_file)
    if host_file is None or run.project_file is None:
        return None
    if host_file == run.project_file:
        return True
    return False if host_primary is not None else None


def _read_json_object(path: Path) -> Mapping[str, Any]:
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return loaded if isinstance(loaded, Mapping) else {}


def _workspace_num(value: object) -> int | None:
    """Parse one nonnegative workspace number, or ``None`` when it is unusable."""
    if isinstance(value, bool) or not isinstance(value, int | str):
        return None
    try:
        number = int(value)
    except ValueError:
        return None
    return number if number >= 0 else None


def _optional_path(value: object) -> str | None:
    text = _text(value)
    return normalize_path(text) if text else None


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


__all__ = [
    "OBSERVED_REPOS_FILENAME",
    "ObservedOpen",
    "ObservedRepoRecord",
    "OpenedCheckout",
    "classify_observed_open",
    "is_inside_checkout",
    "mark_observed_repo_memory_prompted",
    "observed_repo_records",
    "record_observed_repo",
    "run_checkout_dir",
]
