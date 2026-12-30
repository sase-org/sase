"""Which repositories hold a turn's unfinished work.

Giving a workspace back hands over its whole checkout, so every repository
inside it counts, whether or not the turn recorded opening it. Outside of it,
only a repository that the turn itself opened counts.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from sase.agent.bead_stop.turn_facts import TurnFacts
from sase.turns._workspace_retention.types import WorkspaceRetentionRepo


@dataclass(frozen=True, slots=True)
class _TurnCheckouts:
    """The repositories to save, and why any may be missing."""

    checkout: str | None = None
    repos: tuple[WorkspaceRetentionRepo, ...] = ()
    errors: tuple[str, ...] = ()


def turn_checkouts(
    turn: TurnFacts,
    project_file: str,
    workspace_num: int,
    *,
    replacing: bool = False,
) -> _TurnCheckouts:
    """Find every repository whose unsaved work belongs to *turn*.

    Reads the turn's repository baseline, the repositories it opened, what it
    inherited from the turn that started it, and the checkout itself. A
    placeholder claim has no checkout yet, so nothing is found for it.

    *replacing* is for a caller that is about to delete the turn, and must not
    get stuck on what cannot be lost. A monitor then needs no list of its own if
    the turn that started it in the same workspace has one, and a checkout that
    is proven to be gone is no error.
    """
    if workspace_num <= 0:
        return _TurnCheckouts()
    try:
        checkout = _checkout_of(turn, project_file, workspace_num)
    except Exception as exc:  # noqa: BLE001 - not knowing it is an error like any.
        checkout, reason = None, f": {exc}"
    else:
        reason = ""
    if checkout is None:
        unknown = f"the checkout of workspace #{workspace_num} is unknown{reason}"
        return _TurnCheckouts(errors=(unknown,))
    from sase._git_worktree import is_worktree_root
    from sase.linked_repos import inventory_repo_dirs
    from sase.turns.workspace_retention import discover_workspace_retention_repos
    from sase.workspace_provider._snapshot_nested import discover_nested_git_repos

    gone = replacing and _is_gone(checkout)
    if not gone and not os.path.isdir(checkout):
        missing = f"{checkout}: the checkout is missing"
        return _TurnCheckouts(checkout, errors=(missing,))
    own_dir = turn.identity.artifacts_dir
    found: dict[str, WorkspaceRetentionRepo] = {}
    errors: list[str] = []
    for evidence in (own_dir, *_inherited_evidence(turn)):
        errors.extend(_unreadable_evidence(turn, evidence, replacing=replacing))
        for repo in discover_workspace_retention_repos(evidence, checkout)[0]:
            if _is_inside(repo.path, checkout) or (
                evidence == own_dir
                and repo.positive_custody
                and not _is_shared(repo.path)
            ):
                found.setdefault(os.path.realpath(repo.path), repo)
    nested = [
        path
        for path in inventory_repo_dirs(meta=turn.meta, artifacts_dir=own_dir)
        if _is_inside(path, checkout)
    ]
    try:
        if not gone:
            nested += [str(path) for path in discover_nested_git_repos(checkout)]
    except Exception as exc:  # noqa: BLE001 - an unreadable directory hides work.
        errors.append(str(exc))
    for path in nested:
        name = os.path.relpath(path, checkout)
        found.setdefault(
            os.path.realpath(path), WorkspaceRetentionRepo(repo_id=name, path=path)
        )

    repos = []
    for path, repo in sorted(found.items()):
        if _is_clone_in_progress(path) or (gone and _is_inside(path, checkout)):
            continue
        if is_worktree_root(path):
            repos.append(repo)
        elif _holds_files(path) or repo.is_primary:
            errors.append(f"{path}: it is not a readable Git checkout")
    return _TurnCheckouts(checkout, tuple(repos), tuple(dict.fromkeys(errors)))


def _checkout_of(turn: TurnFacts, project_file: str, workspace_num: int) -> str | None:
    """Return the checkout of the workspace that the turn has claimed."""
    recorded = turn.meta.get("workspace_dir")
    if turn.meta.get("workspace_num") == workspace_num and isinstance(recorded, str):
        return recorded.rstrip("/") or None
    from sase.workspace_provider.lookup import peek_workspace_checkout_dir

    found = peek_workspace_checkout_dir(project_file, workspace_num)
    return found.rstrip("/") if found else None


def _inherited_evidence(turn: TurnFacts) -> Iterator[str]:
    """Return the directory of the turn that a gate or monitor carries on."""
    from sase.core.agent_artifact_paths import (
        ACE_RUN_WORKFLOW_DIR,
        resolve_agent_artifact_timestamp_path,
    )

    starter = turn.meta.get("monitor_starter_artifacts_dir")
    if not isinstance(starter, str) or not starter:
        parent = turn.meta.get("parent_timestamp")
        if turn.identity.gate_id is None or not isinstance(parent, str) or not parent:
            return
        starter = str(
            resolve_agent_artifact_timestamp_path(
                turn.identity.project, ACE_RUN_WORKFLOW_DIR, parent
            )
        )
    if os.path.isdir(starter):
        yield starter


def _unreadable_evidence(
    turn: TurnFacts, evidence: str, *, replacing: bool
) -> Iterator[str]:
    """Say which list of the turn's repositories cannot be trusted.

    The readers of these files take a broken one for an empty one.
    """
    from sase._linked_repo_markers import (
        OPENED_LINKED_FILENAME,
        OPENED_SIBLINGS_FILENAME,
    )
    from sase.llm_provider.commit_finalizer_baseline import (
        FINALIZER_BASELINE_FILENAME,
        load_finalizer_baseline_records,
    )

    baseline = Path(evidence) / FINALIZER_BASELINE_FILENAME
    if load_finalizer_baseline_records(Path(evidence)) is None and (
        baseline.exists()
        or (
            evidence == turn.identity.artifacts_dir
            and _has_worked(turn)
            and not (replacing and _starter_lists_repos(turn))
        )
    ):
        yield f"{baseline}: the list of its repositories is missing or broken"
    for name in (OPENED_LINKED_FILENAME, OPENED_SIBLINGS_FILENAME):
        path = Path(evidence) / name
        try:
            readable = isinstance(json.loads(path.read_text(encoding="utf-8")), dict)
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            readable = False
        if not readable:
            yield f"{path}: the list of repositories it opened is broken"


def _has_worked(turn: TurnFacts) -> bool:
    """Return whether the turn ran, or carries on work from one that did."""
    return bool(
        turn.meta.get("run_started_at") or turn.meta.get("carried_repositories")
    )


def _starter_lists_repos(turn: TurnFacts) -> bool:
    """Return whether a monitor's starter listed the repositories they share."""
    from sase.llm_provider.commit_finalizer_baseline import (
        load_finalizer_baseline_records,
    )

    workspace = turn.meta.get("workspace_num")
    if turn.identity.monitor_id is None or not isinstance(workspace, int):
        return False
    for starter in _inherited_evidence(turn):
        try:
            meta = json.loads(
                (Path(starter) / "agent_meta.json").read_text(encoding="utf-8")
            )
        except (OSError, ValueError):
            continue
        if (
            isinstance(meta, dict)
            and meta.get("workspace_num") == workspace
            and load_finalizer_baseline_records(Path(starter)) is not None
        ):
            return True
    return False


def _is_gone(checkout: str) -> bool:
    """Return whether *checkout* is proven not to exist.

    An unmounted or unreadable parent directory proves nothing.
    """
    try:
        os.lstat(checkout)
    except FileNotFoundError:
        try:
            with os.scandir(os.path.dirname(checkout)):
                return True
        except OSError:
            return False
    except OSError:
        return False
    return False


def _is_shared(path: str) -> bool:
    """Return whether *path* is in another workspace or in SASE's own state."""
    from sase.core.paths import is_under, sase_home
    from sase.workspace_provider.marker import find_marker_from_cwd

    return is_under(Path(path), sase_home()) or find_marker_from_cwd(path) is not None


def _is_inside(path: str, checkout: str) -> bool:
    from sase.core.paths import is_under

    return is_under(Path(path), Path(checkout))


def _is_clone_in_progress(path: str) -> bool:
    from sase.sdd._store_clone_transaction import CLONE_STAGE_CONTAINER_NAME

    return CLONE_STAGE_CONTAINER_NAME in Path(path).parts


def _holds_files(path: str) -> bool:
    """Return whether *path* has anything in it that could be lost."""
    try:
        return any(Path(path).iterdir())
    except FileNotFoundError:
        return False
    except OSError:
        return True


__all__ = ["turn_checkouts"]
