"""Python facade for the sase-core rules about restarting this machine.

Callers collect the facts about each agent, ask, and carry out the answer. The
Rust module ``sase_core::machine_restart`` owns what each fact means, which
agents come back by themselves, and which changes of the restart record are
legal. Agents, verdicts, events and records stay plain mappings: the record is
saved as JSON, and a verdict goes into an ``agent_decided`` or ``agent_listed``
event as it is.

Every function raises :class:`ValueError` when the core refuses the request.
Nothing may be started or rebooted after a refusal.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from sase.core.rust import require_rust_binding

_Json = dict[str, Any]


def judge_before_restart(agents: Sequence[Mapping[str, Any]]) -> list[_Json]:
    """Say what a planned restart will do to each agent, in the given order.

    A fact that could not be read is left out or ``None``. The agent is then
    listed for the user, with the fact's name in ``missing_fact``.
    """
    binding = require_rust_binding("machine_restart_before")
    return list(binding({"agents": [dict(agent) for agent in agents]}))


def next_restart_action(
    record: Mapping[str, Any],
    agents: Sequence[Mapping[str, Any]],
    *,
    canceled: bool,
    interactive: bool,
    rescanned: bool,
    confirmed: Sequence[Mapping[str, Any]] = (),
    observations: Sequence[Mapping[str, Any]] = (),
    worker_wait_seconds: float = 0.0,
    worker_elapsed_seconds: float = 0.0,
    churn_limit_reached: bool = False,
) -> _Json:
    """Choose the next step of the current planned restart.

    Each live row has a full ``turn`` mapping, its ``verdict`` from
    `judge_before_restart`, and optional ``finishing_seconds`` since this
    exact finisher was seen or given another interval. Pass accepted risk
    and timed-out finisher rows unchanged in *confirmed*. Times are monotonic
    durations. Set *rescanned* only after refreshing the inventory since
    entering pausing and after each pause batch.

    Supply fresh `judge_restart_hold` observations for every pause. Only the
    returned ``ask_failures`` holds can be offered to ``pause_turn`` for
    acceptance. A failed stop without proof needs a rescan. ``pause`` can
    have no keys when it is time to enter pausing for the final rescan.
    """
    binding = require_rust_binding("machine_restart_next")
    return dict(
        binding(
            dict(record),
            {
                "agents": [dict(row) for row in agents],
                "confirmed": [dict(row) for row in confirmed],
                "observations": [dict(row) for row in observations],
                "worker_wait_seconds": worker_wait_seconds,
                "worker_elapsed_seconds": worker_elapsed_seconds,
                "canceled": canceled,
                "interactive": interactive,
                "rescanned": rescanned,
                "churn_limit_reached": churn_limit_reached,
            },
        )
    )


def judge_after_restart(
    agents: Sequence[Mapping[str, Any]],
    *,
    current_boot_id: str,
    ended_boot_ids: Sequence[str],
    repeated: bool,
    recovery_off: bool = False,
    continue_after_unplanned: bool = False,
) -> list[_Json]:
    """Say what to do with each agent now, in the given order.

    *ended_boot_ids* are the earlier boots being recovered; an agent from any
    other earlier boot stays down. *repeated* comes from the restart record.
    With *recovery_off*, no agent comes back by itself. For ``needs_pause``,
    checkpoint ``agent_pausing`` before effects, then use `judge_restart_hold`
    to decide again. A preliminary ``continue`` cannot authorize a launch.
    """
    binding = require_rust_binding("machine_restart_after")
    return list(
        binding(
            {
                "current_boot_id": current_boot_id,
                "ended_boot_ids": list(ended_boot_ids),
                "repeated": repeated,
                "recovery_off": recovery_off,
                "continue_after_unplanned": continue_after_unplanned,
                "agents": [dict(agent) for agent in agents],
            }
        )
    )


def judge_restart_hold(
    record: Mapping[str, Any], observation: Mapping[str, Any]
) -> _Json:
    """Verify the exact live hold and judge a continuation or manual resume.

    *observation* contains the saved ``turn``, fresh ``agent`` facts with
    ``pause=restart``, the ``hijack`` ledger record, ``pinned_claim`` row and
    the two recovery settings. The core reads phases and save evidence from
    the ledger and consent from *record*. A refusal may have no verdict.

    Use the returned verdict's ``hold`` for a verified planned ``agent_paused``
    and for ``agent_starting``. Only offer ``eligible`` holds for resume. Pass
    the fresh observation to ``agent_resumed``, then judge again before launch
    and save the verdict via ``agent_decided``. Use ``agent_carried`` with the
    saved agent row before reconciling a launch from an earlier boot, and
    ``agent_hold_ended`` with the terminal hijack for an independent resolution.
    """
    binding = require_rust_binding("machine_restart_hold")
    return dict(binding(dict(record), dict(observation)))


def begin_planned_restart(
    *,
    restart_id: str,
    host: str,
    boot_id: str,
    at: float,
    previous: Mapping[str, Any] | None,
) -> _Json:
    """Return the record of a new planned restart.

    *previous* is this machine's newest record. The core refuses while that one
    is still active.
    """
    binding = require_rust_binding("machine_restart_begin")
    return dict(
        binding(
            {
                "restart_id": restart_id,
                "host": host,
                "boot_id": boot_id,
                "at": at,
                "previous": _optional_dict(previous),
            }
        )
    )


def open_restart_for_boot(
    *,
    restart_id: str,
    host: str,
    boot_id: str,
    booted_at: float,
    ended_boot_id: str | None,
    at: float,
    previous: Mapping[str, Any] | None,
) -> _Json:
    """Return ``outcome``, ``record`` and ``superseded`` for the running boot.

    Safe to call each time the service host starts. *restart_id* is used only
    when a new record is needed. Save ``superseded`` before ``record``.
    """
    binding = require_rust_binding("machine_restart_boot")
    return dict(
        binding(
            {
                "restart_id": restart_id,
                "host": host,
                "boot_id": boot_id,
                "booted_at": booted_at,
                "ended_boot_id": ended_boot_id,
                "at": at,
                "previous": _optional_dict(previous),
            }
        )
    )


def advance_restart(
    record: Mapping[str, Any],
    events: Sequence[Mapping[str, Any]],
    *,
    at: float,
) -> _Json:
    """Return *record* after *events*, applied in order, all of them or none."""
    binding = require_rust_binding("machine_restart_advance")
    return dict(binding(dict(record), [dict(event) for event in events], at))


def restart_is_active(record: Mapping[str, Any]) -> bool:
    """Return whether *record* still holds the machine's one active restart."""
    return bool(require_rust_binding("machine_restart_is_active")(dict(record)))


def outstanding_agents(record: Mapping[str, Any]) -> list[str]:
    """Return the keys of the agents that *record* owes a return or an answer.

    Whoever replaces the record keeps them until the new one decides about them.
    """
    return list(require_rust_binding("machine_restart_outstanding")(dict(record)))


def restart_claim_owners(
    turns: Sequence[Mapping[str, Any]],
    *,
    current_boot_id: str,
    unhandled_boot_ids: Sequence[str],
) -> list[str]:
    """Say who decides about the claims of each turn whose process is gone.

    The answers are ``restart``, ``user`` and ``nobody``, in the given order.
    *unhandled_boot_ids* are the ended boots whose agents are still being looked
    for. A turn has the ``boot_id`` of its process, the ``agent`` row that the
    newest restart keeps about it, and whether that is about the
    ``same_process``.
    """
    binding = require_rust_binding("machine_restart_claims")
    return list(
        binding(
            {
                "current_boot_id": current_boot_id,
                "unhandled_boot_ids": list(unhandled_boot_ids),
                "turns": [dict(turn) for turn in turns],
            }
        )
    )


def _optional_dict(value: Mapping[str, Any] | None) -> _Json | None:
    return None if value is None else dict(value)


__all__ = [
    "advance_restart",
    "begin_planned_restart",
    "judge_after_restart",
    "judge_before_restart",
    "judge_restart_hold",
    "next_restart_action",
    "open_restart_for_boot",
    "outstanding_agents",
    "restart_claim_owners",
    "restart_is_active",
]
