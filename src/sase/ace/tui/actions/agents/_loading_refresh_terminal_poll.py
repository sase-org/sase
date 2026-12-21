"""Rotating stat batch of visible terminal dirs for the in-flight poll.

Startup watches never walk pre-existing run directories, so a finished row
that already existed when ACE started has no inotify coverage. Each countdown
tick stats a bounded slice of visible terminal dirs and their session
ancestors, starting at the selected row and wrapping, off the pump. Marker
drift becomes an exact delta through the existing in-flight poll apply path.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ._live_watch_coverage import poll_agent_status_is_inflight
from ._roster_generation import get_roster_generation

TERMINAL_POLL_BATCH_SIZE = 32

_TerminalPollCandidate = tuple[tuple[Any, str], str, Path]


@dataclass(slots=True)
class _TerminalPollMemo:
    """Ordered terminal-poll candidates for one visible roster + selection."""

    key: tuple[object, ...]
    candidates: tuple[_TerminalPollCandidate, ...]
    cursor: int = 0


def take_terminal_poll_batch(app: Any) -> tuple[_TerminalPollCandidate, ...]:
    """Return this tick's wrapping slice of visible terminal poll candidates.

    Advances the rotation cursor so the next tick continues after this batch.
    An empty or missing visible list yields no candidates and drops the memo.
    """
    visible = getattr(app, "_agents", None)
    if not visible:
        app._terminal_poll_candidate_memo = None
        return ()
    try:
        selected_idx = int(getattr(app, "current_idx", 0) or 0)
    except (TypeError, ValueError):
        selected_idx = 0
    if not (0 <= selected_idx < len(visible)):
        selected_idx = 0
    selected_identity = getattr(visible[selected_idx], "identity", None)
    key = (
        get_roster_generation(app),
        id(visible),
        len(visible),
        selected_idx,
        selected_identity,
        TERMINAL_POLL_BATCH_SIZE,
    )
    memo = getattr(app, "_terminal_poll_candidate_memo", None)
    if not isinstance(memo, _TerminalPollMemo) or memo.key != key:
        memo = _TerminalPollMemo(
            key=key,
            candidates=_compute_terminal_poll_candidates(visible, selected_idx),
            cursor=0,
        )
        app._terminal_poll_candidate_memo = memo
    candidates = memo.candidates
    if not candidates:
        return ()
    batch = _wrapping_slice(candidates, memo.cursor, TERMINAL_POLL_BATCH_SIZE)
    memo.cursor = (memo.cursor + TERMINAL_POLL_BATCH_SIZE) % len(candidates)
    return batch


def _compute_terminal_poll_candidates(
    visible: list[Any],
    start_idx: int,
) -> tuple[_TerminalPollCandidate, ...]:
    n = len(visible)
    if n == 0:
        return ()
    if not (0 <= start_idx < n):
        start_idx = 0
    ordered_agents = [visible[(start_idx + offset) % n] for offset in range(n)]
    by_dir: dict[str, _TerminalPollCandidate] = {}
    ordered_keys: list[str] = []

    def consider(agent: Any) -> None:
        if poll_agent_status_is_inflight(agent):
            return
        get_dir = getattr(agent, "get_artifacts_dir", None)
        if not callable(get_dir):
            return
        try:
            artifacts_dir = get_dir()
        except Exception:  # noqa: BLE001 - poll must never fail a countdown tick
            return
        if not artifacts_dir:
            return
        artifacts_path = Path(artifacts_dir)
        dir_key = str(artifacts_path.expanduser())
        if dir_key in by_dir:
            return
        identity = getattr(agent, "identity", None)
        if identity is None:
            return
        status = getattr(agent, "status", None) or ""
        by_dir[dir_key] = ((identity, dir_key), status, artifacts_path)
        ordered_keys.append(dir_key)

    for agent in ordered_agents:
        consider(agent)
        ancestor = getattr(agent, "agent_session_container", None)
        seen_ancestors: set[int] = set()
        while ancestor is not None and id(ancestor) not in seen_ancestors:
            seen_ancestors.add(id(ancestor))
            consider(ancestor)
            ancestor = getattr(ancestor, "agent_session_container", None)
    return tuple(by_dir[key] for key in ordered_keys)


def _wrapping_slice(
    items: tuple[_TerminalPollCandidate, ...],
    start: int,
    size: int,
) -> tuple[_TerminalPollCandidate, ...]:
    n = len(items)
    if n == 0 or size <= 0:
        return ()
    start %= n
    if size >= n:
        return items[start:] + items[:start]
    end = start + size
    if end <= n:
        return items[start:end]
    return items[start:] + items[: end - n]
