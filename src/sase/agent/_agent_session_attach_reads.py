"""Where one agent-session attach reads its records, dismissals, and names.

An attach that allocates a suffix needs the whole project history, because any
record can hold the next free number. An attach that already knows its exact
suffix needs only the records carrying a few names, so it can skip hydrating
the archive and rebuilding the name registry.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from typing import Any

from sase.agent import _agent_session_attach_candidates as _candidates

AgentSessionSnapshot = Callable[[str], Any]
DismissedIdentityDicts = Callable[[], list[dict[str, str | None]]]


@dataclass(frozen=True)
class _AttachReads:
    """Reads behind one attach resolution.

    ``records_named`` may return more than the records carrying the requested
    names, never fewer. The resolver and core re-check every match.
    """

    records_named: Callable[[Collection[str]], list[Any]]
    dismissed_for: Callable[[Collection[str]], list[dict[str, str | None]]]
    reserved_among: Callable[[Collection[str]], Collection[str]]


def full_history_reads(
    project_name: str,
    *,
    agent_session_snapshot: AgentSessionSnapshot,
    dismissed_identity_dicts: DismissedIdentityDicts,
) -> _AttachReads:
    """Read the project's whole history once and answer everything from it."""
    records = agent_session_snapshot(project_name).records

    def _reserved(_names: Collection[str]) -> Collection[str]:
        from sase.agent.names import get_reserved_agent_names

        return get_reserved_agent_names()

    return _AttachReads(
        records_named=lambda _names: records,
        dismissed_for=lambda _timestamps: dismissed_identity_dicts(),
        reserved_among=_reserved,
    )


def exact_name_reads(
    project_name: str, *, agent_session_snapshot: AgentSessionSnapshot
) -> _AttachReads:
    """Read only what the requested names can match.

    An index that cannot answer completely falls back to the full snapshot.
    """
    full_records: list[Any] | None = None
    reconciled = False

    def _records_named(names: Collection[str]) -> list[Any]:
        nonlocal full_records, reconciled
        if full_records is None:
            found = _indexed_records_named(
                project_name, names, reconcile=not reconciled
            )
            if found is not None:
                reconciled = True
                return found
            full_records = agent_session_snapshot(project_name).records
        return full_records

    def _reserved(names: Collection[str]) -> Collection[str]:
        from sase.agent.names import reserved_spellings_of

        return reserved_spellings_of(names)

    return _AttachReads(
        records_named=_records_named,
        dismissed_for=_dismissed_identity_dicts_for,
        reserved_among=_reserved,
    )


def _indexed_records_named(
    project_name: str, names: Collection[str], *, reconcile: bool
) -> list[Any] | None:
    """Return the project's records named by any of *names*, or ``None``.

    ``None`` means the index could not prove its answer complete. *reconcile*
    first indexes artifact directories the index has not seen, exactly as the
    full snapshot does. A name lookup alone never does that.
    """
    from sase.core.agent_artifact_lookup import lookup_agent_artifacts
    from sase.core.agent_artifact_lookup_wire import (
        AgentArtifactLookupQueryWire,
        AgentArtifactLookupTargetWire,
    )
    from sase.core.agent_identity_facade import (
        current_owner_agent_name_lookup_candidates,
    )
    from sase.core.agent_scan_facade import (
        default_agent_artifact_index_path,
        load_agent_artifact_records_bounded,
        query_agent_artifact_index,
    )
    from sase.core.paths import sase_projects_dir

    spellings = tuple(
        dict.fromkeys(
            spelling
            for name in names
            for spelling in current_owner_agent_name_lookup_candidates(name)
        )
    )
    index_path = default_agent_artifact_index_path()
    if not index_path.is_file():
        return None
    projects_root = sase_projects_dir()
    try:
        if reconcile:
            query_agent_artifact_index(
                index_path,
                projects_root,
                _candidates.attach_history_query(_agent_name_filter(spellings)),
                _candidates.attach_scan_options(project_name),
            )
        # The lookup also matches ``workflow_name``, which core's parent rule
        # accepts and the query filter cannot express.
        result = lookup_agent_artifacts(
            index_path,
            projects_root,
            AgentArtifactLookupQueryWire(
                target=AgentArtifactLookupTargetWire(kind="names", names=spellings)
            ),
        )
        if not result.complete:
            return None
        directories = [
            hit.artifact_dir for hit in result.hits if hit.project_name == project_name
        ]
        # Load the indexed rows, not the directories: the index alone knows that
        # an abandoned run without a ``done.json`` has ended.
        return load_agent_artifact_records_bounded(index_path, directories)
    except (OSError, RuntimeError, ValueError, ImportError, AttributeError):
        return None


def _agent_name_filter(spellings: Sequence[str]) -> dict[str, Any]:
    return {
        "kind": "any",
        "filters": [
            {"kind": "equals", "field": "agent_name", "value": spelling}
            for spelling in spellings
        ],
    }


def _dismissed_identity_dicts_for(
    timestamps: Collection[str],
) -> list[dict[str, str | None]]:
    """Return dismissals for *timestamps*; core never matches any other suffix."""
    from sase.ace.dismissed_agents import load_dismissed_agents

    wanted = set(timestamps)
    return [
        _candidates.dismissed_identity_dict(identity)
        for identity in load_dismissed_agents()
        if identity[2] in wanted
    ]


__all__ = [
    "AgentSessionSnapshot",
    "DismissedIdentityDicts",
    "exact_name_reads",
    "full_history_reads",
]
