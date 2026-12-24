"""Gather host-normalized facts for one stamped commit-expectation assignment.

Settlement calls :func:`gather_assignment_facts` once per settled assignment.
Every fact comes from host-owned evidence, never from agent prose:

- the assignment's turns: the terminal turn, every turn the assignment ledger
  registered, and every predecessor reachable through ``parent_timestamp`` or
  ``monitor_starter_artifacts_dir`` whose stamp carries the same
  ``assignment_id`` (so a commit in an earlier turn still counts);
- ``commit_results.json`` markers in each turn, linked repos included;
- upheld typed deferrals in each turn's ``finalizer_result.json``;
- the latest turn's ``NO_COMMIT_REASON`` output variable;
- the assigned bead's state and whether a turn of the assignment closed it.

Unreadable commit or deferral evidence becomes an ``evidence_errors`` entry, so
the core settles ``unavailable`` instead of guessing. An unreadable bead only
drops the adjudication fact and records a diagnostic.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sase.axe.commit_expectation_stamp import (
    COMMIT_EXPECTATION_FIELD,
    NO_COMMIT_REASON_VARIABLE,
    coerce_commit_expectation,
)
from sase.finalizers.commit_expectation_core import (
    COMMIT_EXPECTATION_WIRE_SCHEMA_VERSION,
)

COMMIT_RESULTS_FILENAME = "commit_results.json"
FINALIZER_RESULT_FILENAME = "finalizer_result.json"
AGENT_META_FILENAME = "agent_meta.json"
BEADS_SIDECAR_REPO_NAME = "beads"
MAX_ASSIGNMENT_TURNS = 256
MAX_FACT_LIST_LEN = 1024

TERMINAL_SETTLED = "settled"
TERMINAL_HANDOFF_PENDING = "handoff_pending"
TERMINAL_DEAD_CHAIN = "dead_chain"
TERMINALS = frozenset({TERMINAL_SETTLED, TERMINAL_HANDOFF_PENDING, TERMINAL_DEAD_CHAIN})

_PREDECESSOR_DIR_FIELDS = ("monitor_starter_artifacts_dir",)
_BEADS_SIDECAR_SEGMENTS = ("sase", "repos", BEADS_SIDECAR_REPO_NAME)


@dataclass(frozen=True)
class _AssignedBeadFact:
    """One read of the assignment's assigned bead."""

    bead_id: str
    closed: bool
    close_run_id: str | None = None
    close_artifacts_dir: str | None = None


BeadReader = Callable[[str, Path, Mapping[str, Any]], _AssignedBeadFact | None]


@dataclass(frozen=True)
class _AssignmentFacts:
    """Core facts plus the host bookkeeping settlement persists beside them."""

    facts: dict[str, Any]
    turn_artifacts_dirs: tuple[str, ...]
    assigned_bead_id: str | None
    diagnostics: tuple[str, ...]


def read_agent_meta(artifacts_dir: str | Path) -> dict[str, Any]:
    """Return ``agent_meta.json`` for *artifacts_dir*, or ``{}`` when unreadable."""
    try:
        data = json.loads(
            (Path(artifacts_dir) / AGENT_META_FILENAME).read_text(encoding="utf-8")
        )
    except (OSError, ValueError, UnicodeDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _assignment_id_of(meta: Mapping[str, Any]) -> str | None:
    """Return the stamped assignment id in *meta*, if any."""
    stamp = coerce_commit_expectation(meta.get(COMMIT_EXPECTATION_FIELD))
    return None if stamp is None else str(stamp["assignment_id"])


def project_name_for_artifacts_dir(artifacts_dir: str | Path) -> str | None:
    """Return the project owning *artifacts_dir* under the SASE projects root."""
    from sase.core.paths import sase_projects_dir

    try:
        relative = (
            Path(artifacts_dir)
            .expanduser()
            .resolve(strict=False)
            .relative_to(sase_projects_dir().expanduser().resolve(strict=False))
        )
    except ValueError:
        return None
    return relative.parts[0] if relative.parts else None


def gather_assignment_facts(
    terminal_artifacts_dir: str | Path,
    stamp: Mapping[str, Any],
    *,
    terminal: str,
    terminal_cause: str | None = None,
    known_turn_dirs: Iterable[str | Path] = (),
    bead_reader: BeadReader | None = None,
) -> _AssignmentFacts:
    """Return core ``CommitExpectationFactsWire`` facts for one assignment."""
    if terminal not in TERMINALS:
        raise ValueError(f"unknown commit expectation terminal {terminal!r}")
    assignment_id = str(stamp["assignment_id"])
    diagnostics: list[str] = []
    turns = _discover_assignment_turns(
        terminal_artifacts_dir,
        assignment_id,
        known_turn_dirs=known_turn_dirs,
    )
    markers: list[dict[str, Any]] = []
    deferrals: list[dict[str, Any]] = []
    evidence_errors: list[str] = []
    reason: str | None = None
    for turn_dir, meta in turns:
        turn_markers, marker_error = _read_turn_markers(turn_dir, meta)
        markers.extend(turn_markers)
        if marker_error:
            evidence_errors.append(marker_error)
        turn_deferrals, deferral_error = _read_turn_deferrals(turn_dir)
        deferrals.extend(turn_deferrals)
        if deferral_error:
            evidence_errors.append(deferral_error)
        turn_reason = _no_commit_reason(meta)
        if turn_reason is not None and not _retried_attempt(turn_dir, meta):
            reason = turn_reason

    facts: dict[str, Any] = {
        "schema_version": COMMIT_EXPECTATION_WIRE_SCHEMA_VERSION,
        "mode": str(stamp["mode"]),
        "markers": markers[-MAX_FACT_LIST_LEN:],
        "upheld_deferrals": deferrals[-MAX_FACT_LIST_LEN:],
        "terminal": terminal,
        "evidence_errors": evidence_errors[:MAX_FACT_LIST_LEN],
    }
    if reason is not None:
        facts["no_commit_reason"] = reason
    cause = (terminal_cause or "").strip()
    if cause:
        facts["terminal_cause"] = cause

    terminal_dir = _normalize_dir(terminal_artifacts_dir)
    terminal_meta = turns[-1][1] if turns else read_agent_meta(terminal_dir)
    bead_id = _assigned_bead_id(meta for _dir, meta in reversed(turns))
    if bead_id is not None:
        bead_fact = _read_bead_fact(
            bead_reader or _read_assigned_bead,
            bead_id,
            terminal_dir,
            terminal_meta,
            diagnostics,
        )
        if bead_fact is not None:
            facts["assigned_bead"] = {
                "id": bead_fact.bead_id,
                "state": "closed" if bead_fact.closed else "open",
                "closed_by_session": _closed_by_session(bead_fact, turns),
            }
    return _AssignmentFacts(
        facts=facts,
        turn_artifacts_dirs=tuple(str(turn_dir) for turn_dir, _meta in turns),
        assigned_bead_id=bead_id,
        diagnostics=tuple(diagnostics),
    )


def _discover_assignment_turns(
    terminal_artifacts_dir: str | Path,
    assignment_id: str,
    *,
    known_turn_dirs: Iterable[str | Path] = (),
) -> list[tuple[Path, dict[str, Any]]]:
    """Return ``(dir, meta)`` for every turn of *assignment_id*, oldest first.

    Only directories whose own stamp carries *assignment_id* are kept, and the
    predecessor walk never crosses a turn of another assignment, so a fresh
    assignment in an old session never inherits an older one's commits.
    """
    pending: list[Path] = [_normalize_dir(terminal_artifacts_dir)]
    pending.extend(_normalize_dir(item) for item in known_turn_dirs)
    seen: set[Path] = set()
    turns: dict[Path, dict[str, Any]] = {}
    project = project_name_for_artifacts_dir(terminal_artifacts_dir)
    while pending and len(seen) < MAX_ASSIGNMENT_TURNS:
        current = pending.pop()
        if current in seen:
            continue
        seen.add(current)
        meta = read_agent_meta(current)
        if _assignment_id_of(meta) != assignment_id:
            continue
        turns[current] = meta
        pending.extend(_predecessor_dirs(meta, project))
    return sorted(turns.items(), key=lambda item: (item[0].name, str(item[0])))


def _assigned_bead_id(metas: Iterable[Mapping[str, Any]]) -> str | None:
    """Return the first assigned bead recorded on any of *metas*."""
    for meta in metas:
        for key in ("phase_bead_id", "bead_id"):
            value = meta.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return None


def _read_assigned_bead(
    bead_id: str,
    terminal_dir: Path,
    terminal_meta: Mapping[str, Any],
) -> _AssignedBeadFact | None:
    """Read *bead_id* from the workspace store, then the project's canonical one."""
    from sase.bead.model import Status
    from sase.bead.store_locator import open_bead_project_for_beads_dir

    last_error: Exception | None = None
    for beads_dir in _bead_store_candidates(terminal_dir, terminal_meta):
        try:
            issue = open_bead_project_for_beads_dir(beads_dir).show(bead_id)
        except Exception as exc:  # noqa: BLE001 - try the next store.
            last_error = exc
            continue
        provenance = getattr(issue, "close_provenance", None)
        return _AssignedBeadFact(
            bead_id=bead_id,
            closed=issue.status is Status.CLOSED,
            close_run_id=_clean(getattr(provenance, "run_id", None)),
            close_artifacts_dir=_clean(getattr(provenance, "artifact_dir", None)),
        )
    if last_error is not None:
        raise last_error
    return None


def _read_bead_fact(
    reader: BeadReader,
    bead_id: str,
    terminal_dir: Path,
    terminal_meta: Mapping[str, Any],
    diagnostics: list[str],
) -> _AssignedBeadFact | None:
    try:
        fact = reader(bead_id, terminal_dir, terminal_meta)
    except Exception as exc:  # noqa: BLE001 - bead state only adjudicates.
        diagnostics.append(f"assigned bead {bead_id} unreadable: {exc}")
        return None
    if fact is None:
        diagnostics.append(f"assigned bead {bead_id} has no readable store")
    return fact


def _bead_store_candidates(
    terminal_dir: Path,
    terminal_meta: Mapping[str, Any],
) -> list[Path]:
    candidates: list[Path] = []
    env_dir = os.environ.get("SASE_SDD_BEADS_DIR", "").strip()
    if env_dir:
        candidates.append(Path(env_dir))
    workspace_dir = terminal_meta.get("workspace_dir")
    if isinstance(workspace_dir, str) and workspace_dir.strip():
        candidates.append(Path(workspace_dir).joinpath(*_BEADS_SIDECAR_SEGMENTS))
    project = project_name_for_artifacts_dir(terminal_dir)
    if project:
        from sase.bead.store_locator import canonical_beads_dir_for_project

        try:
            canonical = canonical_beads_dir_for_project(project)
        except Exception:  # noqa: BLE001 - missing project config is not fatal.
            canonical = None
        if canonical is not None:
            candidates.append(canonical)
    unique: list[Path] = []
    for candidate in candidates:
        if candidate.is_dir() and candidate not in unique:
            unique.append(candidate)
    return unique


def _closed_by_session(
    bead_fact: _AssignedBeadFact,
    turns: list[tuple[Path, dict[str, Any]]],
) -> bool:
    if not bead_fact.closed:
        return False
    turn_dirs = {turn_dir for turn_dir, _meta in turns}
    run_ids = {turn_dir.name for turn_dir, _meta in turns}
    if bead_fact.close_artifacts_dir:
        if _normalize_dir(bead_fact.close_artifacts_dir) in turn_dirs:
            return True
    return bool(bead_fact.close_run_id and bead_fact.close_run_id in run_ids)


def _predecessor_dirs(meta: Mapping[str, Any], project: str | None) -> list[Path]:
    dirs: list[Path] = []
    for field in _PREDECESSOR_DIR_FIELDS:
        value = meta.get(field)
        if isinstance(value, str) and value.strip():
            dirs.append(_normalize_dir(value))
    parent_timestamp = meta.get("parent_timestamp")
    if project and isinstance(parent_timestamp, str) and parent_timestamp.strip():
        from sase.core.agent_artifact_paths import canonical_agent_artifact_path

        try:
            dirs.append(
                _normalize_dir(
                    canonical_agent_artifact_path(
                        project, "ace-run", parent_timestamp.strip()
                    )
                )
            )
        except Exception:  # noqa: BLE001 - a bad link only shortens the walk.
            pass
    return dirs


def _read_turn_markers(
    turn_dir: Path,
    meta: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], str | None]:
    rows, error = read_turn_commits(turn_dir, meta)
    return [fact for _row, fact in rows], error


def read_turn_commits(
    turn_dir: Path,
    meta: Mapping[str, Any],
) -> tuple[list[tuple[Mapping[str, Any], dict[str, Any]]], str | None]:
    """Return each commit row of *turn_dir* with its core fact, or an error.

    The core decides which facts are commits that landed.
    """
    path = turn_dir / COMMIT_RESULTS_FILENAME
    payload, error = _read_json(path)
    if error is not None:
        return [], error
    if payload is None:
        return [], None
    if not isinstance(payload, list):
        return [], f"{path} is not a JSON list"
    workspace_dir = meta.get("workspace_dir")
    rows = [
        (item, normalized)
        for item in payload
        if isinstance(item, Mapping)
        and (normalized := _normalize_commit_marker(item, workspace_dir)) is not None
    ]
    return rows, None


def _normalize_commit_marker(
    marker: Mapping[str, Any],
    workspace_dir: object = None,
) -> dict[str, Any] | None:
    """Return the core ``CommitMarkerFactWire`` for one ledger row."""
    method = _clean(marker.get("method"))
    if method is None:
        return None
    fact: dict[str, Any] = {"method": method}
    for key in ("run_id", "cwd", "commit_sha", "result"):
        value = _clean(marker.get(key))
        if value is not None:
            fact[key] = value
    pushed = marker.get("pushed")
    if isinstance(pushed, bool):
        fact["pushed"] = pushed
    fact["settled"] = bool(marker.get("settled"))
    superseded_by = marker.get("superseded_by")
    if superseded_by:
        fact["superseded_by"] = str(superseded_by)
    fact["beads_sidecar"] = _is_beads_sidecar(marker, workspace_dir)
    return fact


def _is_beads_sidecar(marker: Mapping[str, Any], workspace_dir: object) -> bool:
    if _clean(marker.get("repo_name")) == BEADS_SIDECAR_REPO_NAME:
        return True
    cwd = _clean(marker.get("cwd"))
    if cwd is None or not isinstance(workspace_dir, str) or not workspace_dir:
        return False
    sidecar = _normalize_dir(Path(workspace_dir).joinpath(*_BEADS_SIDECAR_SEGMENTS))
    commit_dir = _normalize_dir(cwd)
    return commit_dir == sidecar or sidecar in commit_dir.parents


def _read_turn_deferrals(turn_dir: Path) -> tuple[list[dict[str, Any]], str | None]:
    path = turn_dir / FINALIZER_RESULT_FILENAME
    payload, error = _read_json(path)
    if error is not None:
        return [], error
    if payload is None:
        return [], None
    if not isinstance(payload, Mapping):
        return [], f"{path} is not a JSON object"
    instances = payload.get("instances")
    if not isinstance(instances, list):
        return [], None
    deferrals: list[dict[str, Any]] = []
    for instance in instances:
        if not isinstance(instance, Mapping) or instance.get("status") != "deferred":
            continue
        deferral = instance.get("deferral")
        reason = (
            _clean(deferral.get("reason")) if isinstance(deferral, Mapping) else None
        )
        if reason is None:
            continue
        fact: dict[str, Any] = {"reason": reason}
        repo = _deferred_repo(instance.get("evidence"))
        if repo is not None:
            fact["repo"] = repo
        deferrals.append(fact)
    return deferrals, None


def _deferred_repo(evidence: object) -> str | None:
    if not isinstance(evidence, list):
        return None
    for item in evidence:
        if isinstance(item, Mapping) and item.get("kind") == "deferred_repo":
            value = _clean(item.get("value"))
            if value:
                return value.split(":", 1)[0] or None
    return None


def _no_commit_reason(meta: Mapping[str, Any]) -> str | None:
    variables = meta.get("output_variables")
    if not isinstance(variables, Mapping):
        return None
    value = variables.get(NO_COMMIT_REASON_VARIABLE)
    if value is None:
        return None
    if isinstance(value, str):
        return value
    return json.dumps(value, sort_keys=True)


def _retried_attempt(turn_dir: Path, meta: Mapping[str, Any]) -> bool:
    """Return whether *turn_dir* is a failed attempt a retry continued.

    A spawn-on-retry child keeps the assignment, so the failed attempt's
    commits still count but its ``NO_COMMIT_REASON`` must never satisfy the
    retry.
    """
    if _clean(meta.get("retried_as_timestamp")):
        return True
    done, _error = _read_json(turn_dir / "done.json")
    return isinstance(done, Mapping) and bool(_clean(done.get("retried_as_timestamp")))


def _read_json(path: Path) -> tuple[Any, str | None]:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None, None
    except (OSError, UnicodeDecodeError) as exc:
        return None, f"{path} unreadable: {exc}"
    try:
        return json.loads(text), None
    except ValueError as exc:
        return None, f"{path} is not valid JSON: {exc}"


def _normalize_dir(value: str | Path) -> Path:
    return Path(os.path.normpath(Path(value).expanduser().resolve(strict=False)))


def _clean(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


__all__ = [
    "BeadReader",
    "TERMINAL_DEAD_CHAIN",
    "TERMINAL_HANDOFF_PENDING",
    "TERMINAL_SETTLED",
    "gather_assignment_facts",
    "project_name_for_artifacts_dir",
    "read_agent_meta",
    "read_turn_commits",
]
