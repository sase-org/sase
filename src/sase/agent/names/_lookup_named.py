"""Find named agents and the most recently created agent."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import json
from pathlib import Path
from typing import Any

from sase.agent.names._common import (
    NamedAgent,
    is_dismissed_prefixed,
    is_process_alive,
)
from sase.agent.names._lookup_artifacts import (
    iter_ace_run_artifact_dirs,
    projects_root,
)
from sase.core.index_lookup_errors import IndexLookupUnavailable


class AgentNamedLookupUnavailable(IndexLookupUnavailable):
    """A bounded named lookup could not prove a winner or a miss."""

    def __init__(
        self,
        *,
        availability: str,
        source: str,
        diagnostic: str | None,
        truncated: bool = False,
    ) -> None:
        detail = [f"availability={availability}", f"source={source}"]
        if diagnostic:
            detail.append(diagnostic)
        super().__init__(
            "agent name lookup is incomplete (" + "; ".join(detail) + ")",
            availability=availability,
            source=source,
            diagnostic=diagnostic,
            truncated=truncated,
        )


def find_named_agent(
    name: str,
    *,
    only_done: bool = False,
    include_dead: bool = False,
) -> NamedAgent | None:
    """Find a named agent via indexed exact name/workflow queries.

    Delegates candidate discovery to the Rust-backed targeted artifact lookup
    (:func:`sase.core.agent_artifact_lookup.lookup_agent_artifacts`) instead
    of scanning every project artifact, and falls back to the dismissed-bundle
    archive index instead of recursively walking bundle JSON files. Only
    matching artifact directories and the newest usable bundle candidate are
    revalidated on disk; unrelated archive records are never hydrated.

    Prefers running (non-done) agents over completed ones. Exact ``name``
    matches take priority over ``workflow_name`` matches. Among workflow
    matches, the most recent (by timestamp) is preferred.

    Args:
        name: The agent name to search for.
        only_done: When True, ignore running candidates and return only
            historical/done matches.
        include_dead: When True, include non-done records whose recorded
            process is no longer alive. Restart uses this for crashed agents;
            wait resolution keeps the default liveness filter.

    Returns:
        A NamedAgent if found, or None.

    Raises:
        AgentNamedLookupUnavailable: If bounded recovery cannot prove a winner
            or a miss.
    """
    return find_named_agents((name,), only_done=only_done, include_dead=include_dead)[
        name
    ]


def find_named_agents(
    names: Sequence[str],
    *,
    only_done: bool = False,
    include_dead: bool = False,
) -> dict[str, NamedAgent | None]:
    """Find several named agents with one read of the artifact index.

    Every name gets the answer :func:`find_named_agent` would give for it.

    Raises:
        AgentNamedLookupUnavailable: If the answer for any one name cannot be
            proven. A caller that must keep the others asks for them one by one.
    """
    from sase.core.agent_artifact_lookup import lookup_agent_artifacts
    from sase.core.agent_artifact_lookup_wire import (
        AgentArtifactLookupQueryWire,
        AgentArtifactLookupTargetWire,
        NamedAgentObservationWire,
    )
    from sase.core.agent_identity_facade import (
        current_owner_agent_name_lookup_candidates,
    )
    from sase.core.agent_scan_facade import default_agent_artifact_index_path
    from sase.core.agent_named_selection import select_named_agent

    spellings = {
        name: current_owner_agent_name_lookup_candidates(name) for name in names
    }
    wanted = tuple(
        dict.fromkeys(spelling for group in spellings.values() for spelling in group)
    )
    if not wanted:
        return dict.fromkeys(spellings)

    query = AgentArtifactLookupQueryWire(
        target=AgentArtifactLookupTargetWire(kind="names", names=wanted),
        include_hidden=True,
    )
    try:
        result = lookup_agent_artifacts(
            default_agent_artifact_index_path(), projects_root(), query
        )
    except Exception as exc:
        raise AgentNamedLookupUnavailable(
            availability="corrupt",
            source="artifact_index",
            diagnostic=str(exc),
        ) from exc
    if not result.complete:
        raise AgentNamedLookupUnavailable(
            availability=result.availability,
            source=result.source,
            diagnostic=result.diagnostic,
            truncated=result.truncated,
        )

    observations = tuple(
        NamedAgentObservationWire(
            artifact_dir=hit.artifact_dir,
            process_alive=(
                is_process_alive(
                    _read_meta_for_liveness(Path(hit.artifact_dir)),
                    Path(hit.artifact_dir),
                )
                if not hit.has_done_marker
                else False
            ),
            done_outcome=(
                _read_done_outcome(Path(hit.artifact_dir))
                if hit.has_done_marker
                else None
            ),
        )
        for hit in result.hits
    )

    try:
        selections = select_named_agent(
            wanted,
            result.hits,
            observations,
            only_done=only_done,
            include_dead=include_dead,
        ).selections
    except Exception as exc:
        raise AgentNamedLookupUnavailable(
            availability="corrupt",
            source="named_selection",
            diagnostic=str(exc),
        ) from exc
    if len(selections) != len(wanted):
        raise AgentNamedLookupUnavailable(
            availability="corrupt",
            source="named_selection",
            diagnostic="Rust selector returned the wrong number of spellings",
        )

    selected = dict(zip(wanted, selections, strict=True))
    return {name: _first_spelling(group, selected) for name, group in spellings.items()}


def named_agent_process_alive(agent: NamedAgent) -> bool:
    """Whether a named agent without a done marker still has its process."""
    if agent.is_done or not agent.artifacts_dir:
        return False
    artifact_dir = Path(agent.artifacts_dir)
    return is_process_alive(_read_meta_for_liveness(artifact_dir), artifact_dir)


def _first_spelling(
    spellings: tuple[str, ...],
    selected: Mapping[str, Any],
) -> NamedAgent | None:
    """The first spelling that names an agent, in the index or a dismissed bundle."""
    for spelling in spellings:
        hit = selected[spelling]
        if hit is not None:
            return NamedAgent(
                name=hit.requested_name,
                artifacts_dir=hit.hit.artifact_dir,
                is_done=hit.is_done,
                outcome=hit.outcome,
            )

        bundle = _find_named_dismissed_bundle(spelling)
        if bundle is not None:
            return bundle
    return None


def _read_done_outcome(artifact_dir: Path) -> str | None:
    """Return the ``outcome`` from ``done.json``, or None when absent."""
    try:
        with open(artifact_dir / "done.json", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    outcome = data.get("outcome")
    return outcome if isinstance(outcome, str) else None


def _read_meta_for_liveness(artifact_dir: Path) -> dict[str, Any]:
    """Read ``agent_meta.json`` liveness fields for one matching directory."""
    try:
        with open(artifact_dir / "agent_meta.json", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(data, dict):
        return {}
    out: dict[str, Any] = {}
    pid = data.get("pid")
    if isinstance(pid, int):
        out["pid"] = pid
    stopped_at = data.get("stopped_at")
    if stopped_at is not None:
        out["stopped_at"] = stopped_at
    process_identity = data.get("process_identity")
    if process_identity is not None:
        out["process_identity"] = process_identity
    return out


def _find_named_dismissed_bundle(name: str) -> NamedAgent | None:
    """Return a dismissed-bundle match for *name*, or ``None``.

    Queries the dismissed-bundle archive index for a bundle whose source
    ``agent_name`` or ``workflow_name`` equals *name* (all visibilities,
    including workflow children), hydrating matching candidates in legacy
    order until a usable bundle is found. Used when artifact directories no
    longer carry the metadata (e.g. dismissed agents whose artifact dir was
    cleaned up). An unusable index uses bounded Rust recovery.
    """
    from sase.core.dismissed_agents_facade import dismissed_bundles_dir
    from sase.core.dismissed_bundle_lookup import lookup_named_dismissed_bundle

    try:
        lookup = lookup_named_dismissed_bundle(dismissed_bundles_dir(), name)
    except Exception as exc:
        raise AgentNamedLookupUnavailable(
            availability="corrupt",
            source="dismissed_bundle_index",
            diagnostic=str(exc),
        ) from exc
    if not lookup.complete:
        raise AgentNamedLookupUnavailable(
            availability=lookup.availability,
            source=lookup.source,
            diagnostic=lookup.diagnostic,
            truncated=lookup.truncated,
        )
    if lookup.winner is None:
        return None
    return NamedAgent(
        name=name,
        artifacts_dir=lookup.winner.artifacts_dir,
        is_done=True,
        outcome="dismissed",
    )


def get_most_recent_agent_ref(
    *, exclude_artifacts_dir: str | Path | None = None
) -> tuple[str, str] | None:
    """Return ``(name, artifact_dir)`` for the most recently created agent.

    Uses the same candidate rules as :func:`get_most_recent_agent_name`:
    scans ``~/.sase/projects/*/artifacts/ace-run/*/agent_meta.json`` for
    agents with a name, ordered by artifact directory timestamp. Dismissed
    (``YYmmdd.``-prefixed) names are skipped so the bare-wait path stays
    anchored on visible/active agents.

    Args:
        exclude_artifacts_dir: Optional artifact directory to ignore. Used by
            bare ``%wait`` resolution so a waiter never selects its own
            just-written metadata as the most recent agent.

    Returns the newest ``(name, artifact_dir)`` pair, or ``None`` when no
    named agent exists.
    """
    projects_dir = projects_root()
    if not projects_dir.exists():
        return None

    excluded: Path | None = None
    if exclude_artifacts_dir:
        excluded = Path(exclude_artifacts_dir).expanduser().resolve(strict=False)

    candidates: list[tuple[str, str, str]] = []  # (dir_name, agent_name, dir)
    for artifact_dir in iter_ace_run_artifact_dirs():
        if excluded is not None:
            candidate_dir = artifact_dir.expanduser().resolve(strict=False)
            if candidate_dir == excluded:
                continue

        meta_path = artifact_dir / "agent_meta.json"
        if not meta_path.exists():
            continue

        try:
            with open(meta_path, encoding="utf-8") as f:
                data = json.load(f)
        except (json.JSONDecodeError, OSError):
            continue

        if not isinstance(data, dict):
            continue

        name = data.get("name")
        if not name:
            continue

        # Bare ``%wait`` should never resolve to a dismissed historical
        # agent. Dismissal-prefixed names (``YYmmdd.foo``) are reserved
        # for explicit references (``%w:260428.foo``); skip them so the
        # bare-wait path stays anchored on visible/active agents.
        if isinstance(name, str) and is_dismissed_prefixed(name):
            continue

        candidates.append((artifact_dir.name, name, str(artifact_dir)))

    if not candidates:
        return None

    # Sort by directory name descending — most recent first
    candidates.sort(key=lambda x: x[0], reverse=True)
    return candidates[0][1], candidates[0][2]


def get_most_recent_agent_name(
    *, exclude_artifacts_dir: str | Path | None = None
) -> str | None:
    """Return the name of the most recently created named agent.

    Scans ``~/.sase/projects/*/artifacts/ace-run/*/agent_meta.json``
    for agents with a name, ordered by artifact directory timestamp
    (directory names are timestamps).

    Args:
        exclude_artifacts_dir: Optional artifact directory to ignore. Used by
            bare ``#fork`` resolution so a workflow does not select its own
            just-written metadata as the most recent agent.

    Returns the name of the most recently created one, or ``None`` if no named
    agents exist.
    """
    ref = get_most_recent_agent_ref(exclude_artifacts_dir=exclude_artifacts_dir)
    return ref[0] if ref is not None else None
