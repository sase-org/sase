"""Artifact status helpers for wait-dependency resolution."""

from __future__ import annotations

import os
import stat
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from typing import Any

from sase.core.agent_scan_wire_agent_session_turn import (
    agent_session_turn_from_mapping,
)
from sase.core.dismissed_agent_completion import (
    GATE_OUTCOME,
    MONITOR_OUTCOME,
    effective_done_outcome,
)
from sase.gate_turn.state import TERMINAL_GATE_STATES, is_real_gate_member
from sase.gate_turn.attempt_liveness import gate_followup_attempt_is_live
from sase.monitor_state import is_monitor_member_role
from sase.plan_chain import (
    agent_session_base,
    agent_session_role_value,
    agent_session_value,
    is_plan_chain_artifact_meta,
)

from ._json_io import read_json_dict
from ._types import (
    FAILURE_OUTCOMES,
    HANDOFF_TERMINAL_STEP_STATUSES,
    IDENTITY_SUCCESS_OUTCOMES,
    SUCCESS_OUTCOME,
    SUCCESSFUL_TURN_FOLLOWUP_OUTCOMES,
    WAIT_SUCCESS_OUTCOMES,
)

_TERMINAL_MONITOR_STATES = frozenset(
    {"completed", "failed", "timeout", "stopped", "lost"}
)
_TURN_KIND_BY_OUTCOME = {MONITOR_OUTCOME: "monitor", GATE_OUTCOME: "gate"}
_TERMINAL_STATES_BY_TURN_KIND = {
    "monitor": _TERMINAL_MONITOR_STATES,
    "gate": TERMINAL_GATE_STATES,
}
_PENDING_TURN_FOLLOWUP_AGENT = "<pending-turn-followup>"


def waiting_marker_crossed_dependency_barrier(
    artifact_dir: Path,
    meta: Mapping[str, Any],
) -> bool:
    """Return whether a pre-run ``waiting.json`` is a runner-slot queue marker.

    A ``wait_completed_at`` stamp means the agent already crossed its own
    dependency barrier: ``record_wait_completed_at`` stamps it durably before
    the runner removes its dependency marker and before runner-slot admission
    publishes a queue marker. The key is present in both the on-disk meta dict
    and ``asdict(AgentMetaWire)`` rows from the artifact index, so both
    index-build paths see it. Agents that never had a dependency wait carry no
    stamp, so fall back to the marker's ``slot_requested_at``: only the
    runner-slot queue marker sets it.
    """

    wait_completed_at = meta.get("wait_completed_at")
    if isinstance(wait_completed_at, str) and wait_completed_at:
        return True
    marker = read_json_dict(artifact_dir / "waiting.json")
    if marker is None:
        return False
    slot_requested_at = marker.get("slot_requested_at")
    return isinstance(slot_requested_at, str) and bool(slot_requested_at)


def done_outcome(artifact_dir: Path) -> str | None:
    done_data = read_json_dict(artifact_dir / "done.json")
    return done_outcome_from_data(done_data)


def done_outcome_from_data(done_data: Mapping[str, Any] | None) -> str | None:
    if done_data is None:
        return None
    return effective_done_outcome(done_data)


def _agent_session_turn_field(
    data: Mapping[str, Any] | None,
    *,
    kind: str,
    field: str,
) -> Any:
    """Read a shared ``agent_session_turn`` field from a ``meta`` / ``done_data`` mapping.

    ``meta`` / ``done_data`` reach this function in either shape:
    ``dataclasses.asdict()`` projections of ``AgentMetaWire`` /
    ``DoneMarkerWire`` already carry a nested ``agent_session_turn`` (see
    ``sase.agents._wait_live_rows._index_from_snapshot``), while
    ``WaitDependencyIndex.build()`` reads flat ``monitor_*`` / ``gate_*``
    on-disk marker keys directly. :func:`agent_session_turn_from_mapping`
    understands both, including legacy ``agent_session_turn`` /
    ``family_shell`` keys.
    """
    if data is None:
        return None
    turn = agent_session_turn_from_mapping(data)
    if turn is not None and turn.kind == kind:
        return getattr(turn, field, None)
    return None


def _terminal_turn_kind(
    meta: Mapping[str, Any],
    done_data: Mapping[str, Any] | None,
) -> str | None:
    """Return the turn kind when a monitor/gate turn member reached a terminal state."""
    if done_data is None:
        return None
    outcome = done_data.get("outcome")
    if not isinstance(outcome, str):
        return None
    kind = _TURN_KIND_BY_OUTCOME.get(outcome)
    if kind is None:
        return None

    state = _agent_session_turn_field(done_data, kind=kind, field="state") or (
        _agent_session_turn_field(meta, kind=kind, field="state")
    )
    if not isinstance(state, str) or state not in _TERMINAL_STATES_BY_TURN_KIND[kind]:
        return None
    return kind


def turn_followup_outcome(
    meta: Mapping[str, Any],
    done_data: Mapping[str, Any] | None,
) -> str | None:
    """Return a monitor/gate turn member's recorded follow-up outcome, if any.

    Unlike :func:`turn_followup_handoff_agent`, this reports the raw outcome
    (``"launched"``, ``"not-launchable"``, ...) even when no follow-up agent
    name was recorded, so terminal-blocker detection can tell a monitor whose
    follow-up launched from one whose handoff never happened.
    """
    kind = _terminal_turn_kind(meta, done_data)
    if kind is None:
        return None
    followup_outcome = _agent_session_turn_field(
        done_data,
        kind=kind,
        field="followup_outcome",
    ) or _agent_session_turn_field(meta, kind=kind, field="followup_outcome")
    if not isinstance(followup_outcome, str) or not followup_outcome:
        return None
    return followup_outcome


def turn_followup_handoff_agent(
    meta: Mapping[str, Any],
    done_data: Mapping[str, Any] | None,
    *,
    artifacts_dir: str | Path | None = None,
) -> str | None:
    """Return a successor agent or a placeholder while a gate handoff is pending.

    The on-disk meta mapping carries flat attempt liveness. Snapshot rows without
    that key fail open to the existing resolution behavior.
    """
    kind = _terminal_turn_kind(meta, done_data)
    if kind is None:
        return None

    state = _agent_session_turn_field(done_data, kind=kind, field="state") or (
        _agent_session_turn_field(meta, kind=kind, field="state")
    )

    followup_outcome = _agent_session_turn_field(
        done_data,
        kind=kind,
        field="followup_outcome",
    ) or _agent_session_turn_field(meta, kind=kind, field="followup_outcome")
    next_action = _agent_session_turn_field(
        done_data,
        kind=kind,
        field="next_action",
    ) or _agent_session_turn_field(meta, kind=kind, field="next_action")
    if (
        kind == "gate"
        and state not in {"lost", "stopped"}
        and (
            followup_outcome is None
            or (
                followup_outcome not in SUCCESSFUL_TURN_FOLLOWUP_OUTCOMES
                and gate_followup_attempt_is_live(
                    meta,
                    artifacts_dir=(
                        str(artifacts_dir) if artifacts_dir is not None else None
                    ),
                )
            )
        )
        and isinstance(next_action, str)
        and next_action.strip()
    ):
        return _PENDING_TURN_FOLLOWUP_AGENT
    if followup_outcome not in SUCCESSFUL_TURN_FOLLOWUP_OUTCOMES:
        return None

    followup_agent = _agent_session_turn_field(
        done_data,
        kind=kind,
        field="followup_agent",
    ) or _agent_session_turn_field(meta, kind=kind, field="followup_agent")
    if not isinstance(followup_agent, str):
        return None
    followup_agent = followup_agent.strip()
    return followup_agent or None


def finished_at_from_done(done_data: Mapping[str, Any] | None) -> float | None:
    """Return the starter's Unix ``finished_at`` from ``done.json``, or ``None``."""
    if not isinstance(done_data, Mapping):
        return None
    value = done_data.get("finished_at")
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        try:
            parsed = float(value)
        except (TypeError, ValueError):
            return None
        if parsed > 0.0 and parsed != float("inf") and parsed != float("-inf"):
            return parsed
    return None


def monitor_raw_facts_from_markers(
    meta: Mapping[str, Any],
    done_data: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Return raw monitor terminal facts for readopted-monitor pairing.

    Reads both shapes through :func:`agent_session_turn_from_mapping` so flat
    on-disk markers and nested scan rows agree. Prefers ``done.json`` for
    terminal state, falling back to ``agent_meta.json``; ``settled`` lives in
    metadata, so it prefers meta. Returns only string/int/bool leaves with
    ``None`` for absent facts. Never raises: malformed markers yield ``None``
    fields and fail closed in the Rust decision.
    """
    facts: dict[str, Any] = {
        "monitor_id": None,
        "monitor_state": None,
        "monitor_settled": None,
        "monitor_exit_code": None,
        "monitor_next_action": None,
        "monitor_completion_ref": None,
        "monitor_followup_error": None,
    }
    try:
        done_turn = (
            agent_session_turn_from_mapping(done_data)
            if isinstance(done_data, Mapping)
            else None
        )
    except Exception:  # noqa: BLE001 - malformed markers fail closed downstream.
        done_turn = None
    try:
        meta_turn = agent_session_turn_from_mapping(meta)
    except Exception:  # noqa: BLE001 - malformed markers fail closed downstream.
        meta_turn = None
    # Only monitor turn members carry these facts.
    done_is_monitor = done_turn is not None and done_turn.kind == "monitor"
    meta_is_monitor = meta_turn is not None and meta_turn.kind == "monitor"
    if not done_is_monitor and not meta_is_monitor:
        return facts
    primary = done_turn if done_is_monitor else meta_turn
    fallback = meta_turn if done_is_monitor else None
    if primary is None:
        return facts

    def _shared(field: str) -> Any:
        value = getattr(primary, field, None)
        if isinstance(value, str) and value:
            return value
        if value is not None and field not in (
            "followup_outcome",
            "followup_agent",
            "followup_error",
        ):
            # Non-string shared leaves (none today) pass through as-is.
            return value
        if fallback is not None:
            other = getattr(fallback, field, None)
            if isinstance(other, str) and other:
                return other
        return None

    # Shared turn identity and follow-up routing.
    monitor_id = _shared("id")
    facts["monitor_id"] = monitor_id if isinstance(monitor_id, str) else None
    state = _shared("state")
    facts["monitor_state"] = state if isinstance(state, str) else None
    next_action = _shared("next_action")
    facts["monitor_next_action"] = (
        next_action if isinstance(next_action, str) and next_action.strip() else None
    )
    completion_ref = _shared("completion_ref")
    facts["monitor_completion_ref"] = (
        completion_ref
        if isinstance(completion_ref, str) and completion_ref.strip()
        else None
    )
    followup_error = _shared("followup_error")
    facts["monitor_followup_error"] = (
        followup_error
        if isinstance(followup_error, str) and followup_error.strip()
        else None
    )

    # Monitor-only leaves live in the sub-block, not the shared projection.
    try:
        primary_monitor = primary.monitor if primary is not None else None
        fallback_monitor = fallback.monitor if fallback is not None else None
    except Exception:  # noqa: BLE001 - defensive against unexpected shapes.
        primary_monitor = None
        fallback_monitor = None
    exit_code: Any = (
        getattr(primary_monitor, "exit_code", None)
        if primary_monitor is not None
        else None
    )
    if not isinstance(exit_code, int) or isinstance(exit_code, bool):
        exit_code = (
            getattr(fallback_monitor, "exit_code", None)
            if fallback_monitor is not None
            else None
        )
    facts["monitor_exit_code"] = (
        exit_code
        if isinstance(exit_code, int) and not isinstance(exit_code, bool)
        else None
    )
    # Settled metadata is written to agent_meta; prefer it over done.
    # ``done.json`` never carries ``settled`` (the wire defaults it to
    # ``False``), so reading done first would mask a settled meta.
    meta_monitor = (
        meta_turn.monitor if meta_is_monitor and meta_turn is not None else None
    )
    meta_settled = (
        getattr(meta_monitor, "settled", None) if meta_monitor is not None else None
    )
    settled: Any = None
    if isinstance(meta_settled, bool):
        settled = meta_settled
    else:
        settled = (
            getattr(primary_monitor, "settled", None)
            if primary_monitor is not None
            else None
        )
    facts["monitor_settled"] = settled if isinstance(settled, bool) else None
    return facts


def artifact_failed_for_identity(done_data: Mapping[str, Any] | None) -> bool:
    if done_data is None:
        return False
    if bool(done_data.get("repeat_stopped")):
        return True
    outcome = done_outcome_from_data(done_data)
    return outcome in FAILURE_OUTCOMES


def artifact_succeeded_for_identity(done_data: Mapping[str, Any] | None) -> bool:
    if done_data is None or bool(done_data.get("repeat_stopped")):
        return False
    outcome = done_outcome_from_data(done_data)
    return outcome in IDENTITY_SUCCESS_OUTCOMES


def same_artifact_dir(left: str, right: str | Path | None) -> bool:
    if right is None:
        return False
    return artifact_dir_key(left) == artifact_dir_key(str(right))


@lru_cache(maxsize=65536)
def artifact_dir_key(value: str) -> str:
    return _artifact_dir_key_uncached(value)


@lru_cache(maxsize=4096)
def _resolved_parent_dir(head: str) -> str:
    try:
        return str(Path(head).resolve(strict=False))
    except (OSError, RuntimeError, ValueError):
        return head


def _artifact_dir_key_uncached(value: str) -> str:
    """Canonicalize paths, sharing parent resolution for normalized absolute leaves.

    On POSIX, realpath(parent/name) equals realpath(parent)/name when name
    is not a symlink, including a missing leaf. Parent memoization has the
    same staleness class as the existing per-value LRU in long-lived processes.
    """
    try:
        if (
            os.path.isabs(value)
            and not value.startswith("//")
            and os.path.normpath(value) == value
        ):
            head, name = os.path.split(value)
            if name:
                try:
                    is_symlink = stat.S_ISLNK(os.lstat(value).st_mode)
                except OSError:
                    is_symlink = False
                if not is_symlink:
                    return os.path.join(_resolved_parent_dir(head), name)
        return str(Path(value).expanduser().resolve(strict=False))
    except (OSError, RuntimeError, ValueError):
        return value


def artifact_is_resolved(
    artifact_dir: Path,
    meta: dict[str, Any],
    outcome: str | None,
) -> bool:
    """Return whether this member counts as finished for wait resolution.

    A successful ``done.json`` outcome is always resolved. Markerless
    completion (completed workflow and prompt-step markers, no
    ``done.json``) counts as resolved only after the runner that wrote
    those markers has exited. A still-live runner is unfinished, covering
    in-process plan handoffs and the coder's finalizer window. Legacy
    artifacts without a verifiable process identity keep the fail-open
    behavior: they resolve once the markers say completed.
    """
    if outcome is not None:
        return outcome in WAIT_SUCCESS_OUTCOMES
    if not is_plan_chain_artifact_meta(meta):
        return False
    if _is_agent_session_turn_member_meta(meta):
        return False
    if not _completed_handoff_workflow_state(artifact_dir):
        return False
    return not _member_runner_is_live(artifact_dir, meta)


def _is_agent_session_turn_member_meta(meta: Mapping[str, Any]) -> bool:
    return _is_monitor_member_meta(meta) or is_real_gate_member(
        _str_or_none(agent_session_role_value(meta)),
        _str_or_none(meta.get("gate_id")),
    )


def _is_monitor_member_meta(meta: Mapping[str, Any]) -> bool:
    return is_monitor_member_role(
        _str_or_none(agent_session_role_value(meta)),
        _str_or_none(meta.get("role_suffix")),
    )


def turn_member_kind_for_meta(meta: Mapping[str, Any]) -> str | None:
    """Classify *meta* as a ``"monitor"`` / ``"gate"`` agent-session-turn member.

    ``agent_session_role`` and ``role_suffix`` are flat fields on every meta
    shape the index ingests (on-disk ``agent_meta.json``, and the
    ``asdict(AgentMetaWire)`` snapshots ``add_scan_record`` receives), so
    monitor classification reads them directly like
    ``_is_agent_session_turn_member_meta`` does. ``gate_id`` is flat on disk but
    nested under ``agent_session_turn.id`` on the wire snapshots, so gate
    classification goes through :func:`_agent_session_turn_field`, which
    understands both shapes.
    """
    if _is_monitor_member_meta(meta):
        return "monitor"
    gate_id = _str_or_none(meta.get("gate_id")) or _str_or_none(
        _agent_session_turn_field(meta, kind="gate", field="id")
    )
    if is_real_gate_member(_str_or_none(agent_session_role_value(meta)), gate_id):
        return "gate"
    return None


def _str_or_none(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _verifiable_process_identity(value: object) -> bool:
    """Return whether *value* is a ``"<boot_id>:<start_ticks>"`` identity token."""
    if not isinstance(value, str) or not value:
        return False
    _boot_id, separator, start_ticks = value.partition(":")
    if not separator:
        return False
    try:
        int(start_ticks)
    except ValueError:
        return False
    return True


def _member_runner_is_live(artifact_dir: Path, meta: Mapping[str, Any]) -> bool:
    """Return whether the runner that wrote *meta* is provably still alive."""
    try:
        if not isinstance(meta.get("pid"), int):
            return False
        if not _verifiable_process_identity(meta.get("process_identity")):
            return False
        from sase.agent.names import is_process_alive

        return is_process_alive(dict(meta), artifact_dir)
    except Exception:  # noqa: BLE001 - liveness uncertainty keeps legacy resolution
        return False


def _completed_handoff_workflow_state(artifact_dir: Path) -> bool:
    """Return whether workflow and prompt-step markers all read completed.

    This is necessary but not sufficient for markerless resolution: the
    caller must also confirm the runner that wrote the markers has exited.
    """
    state_data = read_json_dict(artifact_dir / "workflow_state.json")
    if state_data is None or state_data.get("status") != SUCCESS_OUTCOME:
        return False
    if _has_failure_fields(state_data):
        return False

    steps_data = state_data.get("steps", [])
    if not isinstance(steps_data, list):
        return False

    for step_data in steps_data:
        if not isinstance(step_data, dict):
            return False
        if step_data.get("status") not in HANDOFF_TERMINAL_STEP_STATUSES:
            return False
        if _has_failure_fields(step_data):
            return False

    return not _has_blocking_prompt_step_marker(artifact_dir)


def _has_failure_fields(data: dict[str, Any]) -> bool:
    return bool(data.get("error") or data.get("traceback"))


def _has_blocking_prompt_step_marker(artifact_dir: Path) -> bool:
    for marker_path in artifact_dir.glob("prompt_step_*.json"):
        marker_data = read_json_dict(marker_path)
        if marker_data is None:
            return True
        if marker_data.get("status") not in HANDOFF_TERMINAL_STEP_STATUSES:
            return True
        if _has_failure_fields(marker_data):
            return True
    return False


def agent_session_base_from_meta(meta: dict[str, Any]) -> str | None:
    # legacy agent-family spelling: pre-rename metas carry ``agent_family``;
    # ``agent_session_value`` reads the new key first.
    session = agent_session_value(meta)
    if isinstance(session, str) and session:
        return session

    workflow_name = meta.get("workflow_name")
    if not isinstance(workflow_name, str) or not workflow_name:
        return None

    if is_plan_chain_artifact_meta(meta):
        return workflow_name

    name = meta.get("name")
    if isinstance(name, str) and agent_session_base(name) == workflow_name:
        return workflow_name

    return None
