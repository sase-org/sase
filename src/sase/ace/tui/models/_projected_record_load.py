"""On-demand hydration entry points for projected artifact-index records."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sase.core.agent_scan_facade import (
    default_agent_artifact_index_path,
    load_agent_artifact_records_bounded as load_agent_artifact_records,
)
from sase.core.agent_scan_wire import AgentArtifactRecordWire

from .agent_types import LinkedRepoMetadata
from ._projected_record_detail import (
    mark_projected_agent_hydration_attempted,
    projected_agent_needs_hydration,
)
from ._projected_record_restore import apply_projected_agent_record
from ._session_turn_detail import (
    TurnDetail,
    TurnDetailRequest,
    extract_turn_detail,
)

if TYPE_CHECKING:
    from .agent import Agent

log = logging.getLogger(__name__)


def resolve_step_output(agent: Agent) -> dict[str, Any] | None:
    """Return the currently hydrated step output without doing blocking work."""

    return agent.step_output if isinstance(agent.step_output, dict) else None


def resolve_linked_repos(
    agent: Agent,
    *,
    hydrate: bool = False,
) -> tuple[LinkedRepoMetadata, ...]:
    """Return linked repositories, optionally hydrating a projected record first."""

    if hydrate and projected_agent_needs_hydration(agent):
        hydrate_projected_agent(agent)
    return agent.linked_repos


def hydrate_projected_agent(agent: Agent) -> bool:
    """Load and apply the full index record for one projected agent.

    This function may block on SQLite and must be called from a worker thread
    when used by the TUI detail render path.
    """
    artifact_dir = agent.index_record_dir
    if agent.record_shape != "list" or not artifact_dir:
        return False

    record, retryable = _load_projected_agent_record(artifact_dir)
    if record is None:
        if not retryable:
            mark_projected_agent_hydration_attempted(agent)
        return False
    return apply_projected_agent_record(
        agent,
        record,
        expected_artifact_dir=artifact_dir,
    )


def _load_projected_agent_record(
    artifact_dir: str,
) -> tuple[AgentArtifactRecordWire | None, bool]:
    """Read one full record without mutating or retaining its Agent row.

    The boolean is true when the index lock made the read retryable. This is
    the worker-side half of selected-detail hydration; UI code decides
    whether the detached result still belongs to the selected row before it
    applies any payload.
    """

    records, retryable = _load_records((artifact_dir,))
    return (records[0] if records else None), retryable


def _load_records(
    artifact_dirs: tuple[str, ...],
) -> tuple[list[AgentArtifactRecordWire], bool]:
    """Read *artifact_dirs* at once; the boolean means a busy index."""
    index_path = default_agent_artifact_index_path()
    if not index_path.is_file():
        return [], False

    try:
        records = load_agent_artifact_records(index_path, list(artifact_dirs))
    except (ImportError, AttributeError, OSError, RuntimeError, ValueError):
        log.debug(
            "projected record hydration failed for %s", artifact_dirs, exc_info=True
        )
        return [], False

    return ([], True) if records is None else (records, False)


@dataclass(frozen=True, slots=True)
class _ProjectedSelectionDetail:
    """One batched read for a selected row and the turns it renders."""

    record: AgentArtifactRecordWire | None = None
    turn_details: tuple[tuple[TurnDetailRequest, TurnDetail], ...] = ()
    #: The index was busy, so nothing was learned about any requested row.
    retryable: bool = False


def load_projected_selection_detail(
    artifact_dir: str | None,
    requests: Sequence[TurnDetailRequest],
) -> _ProjectedSelectionDetail:
    """Read one selection's full records in a single bounded index call.

    *artifact_dir* names the selected row's own record, when it needs one. May
    block on SQLite, so call it from a worker. It touches no roster row, and a
    record missing for one directory does not hide the others.
    """
    wanted = [artifact_dir] if artifact_dir else []
    wanted.extend(request.artifact_dir for request in requests)
    if not wanted:
        return _ProjectedSelectionDetail()
    records, retryable = _load_records(tuple(dict.fromkeys(wanted)))
    if retryable:
        return _ProjectedSelectionDetail(retryable=True)
    by_dir = {record.artifact_dir: record for record in records}
    return _ProjectedSelectionDetail(
        record=by_dir.get(artifact_dir) if artifact_dir else None,
        turn_details=tuple(
            (
                request,
                extract_turn_detail(
                    by_dir.get(request.artifact_dir),
                    kind=request.kind,
                    turn_id=request.turn_id,
                ),
            )
            for request in requests
        ),
    )
