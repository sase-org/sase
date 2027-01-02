"""Runner-slot admission for a successor that continues in the same process.

A successor of the same weight keeps the claim of the turn before it and starts
at once. A heavier one, such as a coder after a planner, has to ask for its
capacity. It gives the old claim back first: waiting while holding it could
deadlock, and growing it unconditionally could oversubscribe the machine.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sase.agent.bead_cancel import refuse_canceled_start
from sase.agent.start_refusal import StartRefusedError
from sase.axe.agent_meta import read_live_agent_meta
from sase.axe.capacity_queue_waits import forget_queue_wait, record_queue_wait
from sase.axe.queue_weight_stamp import RUNNER_CLAIM_OWNER_KEY
from sase.axe.run_agent_helpers_artifacts import update_meta_fields
from sase.axe.run_agent_markers import record_run_started_at
from sase.axe.run_agent_wait_slots import wait_for_runner_slot
from sase.axe.runner_lifecycle_phase import mark_lifecycle_phase
from sase.core.process_identity import process_identity_token
from sase.core.runner_slots import (
    DEFAULT_QUEUE_WEIGHT,
    MONITOR_INHERITED_QUEUE_WEIGHT_EXPLICIT_KEY,
    MONITOR_INHERITED_QUEUE_WEIGHT_KEY,
    MONITOR_QUEUE_WEIGHT_OVERRIDDEN_KEY,
    collect_runner_slot_records,
    notify_runner_slot_state_changed,
)
from sase.core.runner_slots.role_capacity import (
    ROLE_CAPACITY_KEY,
    TYPED_CAPACITY_KEYS,
    typed_capacity_fields,
)

if TYPE_CHECKING:
    from sase.axe.run_agent_exec_types import AgentExecContext, LoopState
    from sase.macro._directive_types import PromptDirectives

_WEIGHT_KEYS = ("queue_weight", "queue_weight_explicit")
_RELEASE_KEYS = (
    MONITOR_QUEUE_WEIGHT_OVERRIDDEN_KEY,
    MONITOR_INHERITED_QUEUE_WEIGHT_KEY,
    MONITOR_INHERITED_QUEUE_WEIGHT_EXPLICIT_KEY,
)


@dataclass(frozen=True)
class _ReleasedTurn:
    """An earlier turn of this process and the weight fields it had."""

    artifacts_dir: str
    weight_fields: dict[str, Any]

    @property
    def weight(self) -> float:
        return float(self.weight_fields.get("queue_weight", DEFAULT_QUEUE_WEIGHT))


def admit_inprocess_successor(ctx: AgentExecContext, state: LoopState) -> None:
    """Wait for the current turn's own capacity when it has not started yet.

    Does nothing for a turn that shares the claim before it. Exits like the
    first turn's wait does when the runner is killed while it is queued.
    """
    artifacts_dir = state.current_artifacts_dir
    if artifacts_dir == ctx.artifacts_dir:
        return
    meta = read_live_agent_meta(artifacts_dir)
    timestamp = os.path.basename(artifacts_dir.rstrip("/"))
    if meta.get("run_started_at") or meta.get(RUNNER_CLAIM_OWNER_KEY) != timestamp:
        return

    weight = float(meta.get("queue_weight", DEFAULT_QUEUE_WEIGHT))
    queue = _prompt_directives(state.current_prompt)
    typed = _typed_capacity(queue)
    if typed:
        # The record says so while it waits, as a launched agent's does.
        for key in (*TYPED_CAPACITY_KEYS, ROLE_CAPACITY_KEY):
            meta.pop(key, None)
        meta.update(typed)
        update_meta_fields(
            artifacts_dir, typed, remove_keys=(*TYPED_CAPACITY_KEYS, ROLE_CAPACITY_KEY)
        )
    slot_wait_started_at = time.time()
    slot_wait_started_monotonic = time.monotonic()
    released = _release_own_turns(artifacts_dir)

    def claim() -> str:
        # Still under the admission lock, so the old turns never count twice.
        for turn in released:
            if turn.weight <= weight:
                _restore_turn(turn, claim_key=timestamp)
        if isinstance(ctx.agent_meta, dict):
            ctx.agent_meta[RUNNER_CLAIM_OWNER_KEY] = timestamp
        return record_run_started_at(
            artifacts_dir,
            meta,
            slot_wait_started_at=slot_wait_started_at,
            slot_wait_started_monotonic=slot_wait_started_monotonic,
        )

    try:
        wait_for_runner_slot(
            artifacts_dir,
            ctx.cl_name,
            timestamp,
            meta,
            wait_runners=None if queue is None else queue.wait_runners,
            queue_capacity_multiplier=(
                None if queue is None else queue.queue_capacity_multiplier
            ),
            wait_priority=None if queue is None else queue.wait_priority,
            queue_weight=weight,
            queue_weight_explicit=meta.get("queue_weight_explicit") is True,
            claim=claim,
        )
    except BaseException:
        # This process is on its way out. Leave its turns with their own weight.
        for turn in released:
            _restore_turn(turn)
        raise

    # The queue can hold a successor for hours, so ask again now that it is over.
    try:
        refuse_canceled_start(artifacts_dir)
    except StartRefusedError:
        forget_queue_wait(artifacts_dir)
        raise
    record_queue_wait(artifacts_dir)
    mark_lifecycle_phase(artifacts_dir, "provider_running")


def _release_own_turns(successor_dir: str) -> tuple[_ReleasedTurn, ...]:
    """Take the capacity of this process's earlier turns off the machine.

    They stay live records until the process ends, so each gets a temporary
    zero weight. The keys beside it keep the real weight readable for anything
    that continues such a turn, as for a monitor's zero override.
    """
    pid = os.getpid()
    identity = process_identity_token(pid)
    released: list[_ReleasedTurn] = []
    for record in collect_runner_slot_records():
        recorded = record.agent_meta
        if (
            recorded is None
            or recorded.pid != pid
            or recorded.process_identity not in (None, identity)
            or record.has_done_marker
            or not recorded.run_started_at
            or os.path.realpath(record.artifact_dir) == os.path.realpath(successor_dir)
        ):
            continue
        meta = read_live_agent_meta(record.artifact_dir)
        turn = _ReleasedTurn(
            record.artifact_dir,
            {key: meta[key] for key in _WEIGHT_KEYS if key in meta},
        )
        override: dict[str, Any] = {
            "queue_weight": 0.0,
            "queue_weight_explicit": True,
            MONITOR_QUEUE_WEIGHT_OVERRIDDEN_KEY: True,
        }
        if "queue_weight" in meta:
            override[MONITOR_INHERITED_QUEUE_WEIGHT_KEY] = meta["queue_weight"]
            override[MONITOR_INHERITED_QUEUE_WEIGHT_EXPLICIT_KEY] = (
                meta.get("queue_weight_explicit") is True
            )
        update_meta_fields(record.artifact_dir, override)
        released.append(turn)
    if released:
        notify_runner_slot_state_changed()
    return tuple(released)


def _restore_turn(turn: _ReleasedTurn, *, claim_key: str | None = None) -> None:
    """Give *turn* its weight back, on *claim_key*'s claim when one is given."""
    fields = dict(turn.weight_fields)
    if claim_key is not None:
        fields[RUNNER_CLAIM_OWNER_KEY] = claim_key
    update_meta_fields(
        turn.artifacts_dir, fields, remove_keys=(*_WEIGHT_KEYS, *_RELEASE_KEYS)
    )


def _prompt_directives(prompt: str) -> PromptDirectives | None:
    from sase.macro._exceptions import MacroError
    from sase.macro.directives import extract_prompt_directives

    try:
        return extract_prompt_directives(prompt)[1]
    except MacroError:
        return None


def _typed_capacity(directives: PromptDirectives | None) -> dict[str, Any]:
    if directives is None:
        return {}
    return typed_capacity_fields(
        directives.queue_capacity, directives.queue_capacity_multiplier
    )


def prompt_types_capacity(prompt: str) -> bool:
    """Return whether a successor's own prompt types a queue limit."""
    return bool(_typed_capacity(_prompt_directives(prompt)))


def prompt_queue_weight(prompt: str) -> float | None:
    """Return the weight that a successor's own prompt authors, if any."""
    directives = _prompt_directives(prompt)
    if directives is None or not directives.queue_weight_explicit:
        return None
    return directives.queue_weight


def prompt_role(prompt: str, project: str | None) -> str | None:
    """Return the role that a successor's own prompt names, if any."""
    from sase.macro.role_directive import require_project_role

    directives = _prompt_directives(prompt)
    if directives is None:
        return None
    require_project_role(directives.agent_role, project)
    return directives.agent_role


def prompt_queue_roles(prompt: str, project: str | None) -> dict[str, Any]:
    """Return the role lines of a successor's own prompt."""
    from sase.macro.role_directive import require_project_queue_roles

    directives = _prompt_directives(prompt)
    if directives is None:
        return {}
    require_project_queue_roles(directives.queue_roles, project)
    return dict(directives.queue_roles)


def prompt_urgency(prompt: str) -> int | None:
    """Return the urgency level that a successor's own prompt names, if any."""
    from sase.macro.urgency_directive import require_urgency_level

    directives = _prompt_directives(prompt)
    if directives is None:
        return None
    require_urgency_level(directives.urgency_level)
    return directives.urgency_level


__all__ = [
    "admit_inprocess_successor",
    "prompt_queue_roles",
    "prompt_queue_weight",
    "prompt_role",
    "prompt_types_capacity",
    "prompt_urgency",
]
