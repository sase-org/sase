"""Let a running turn take the weight of a heavier role, and give it back.

A grant lasts until the turn ends, or until a monitor that the turn started is
done. Growing happens under the lock that every start uses, so two agents can
never be promised the same units.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from sase.axe.agent_meta import read_live_agent_meta
from sase.axe.run_agent_helpers_artifacts import update_meta_fields
from sase.axe.run_agent_wait_slots import (
    record_liveness_probe,
    scan_runner_slot_records,
)
from sase.config import (
    get_max_running_agents,
    get_runner_slot_deference_max_seconds,
    get_runner_slot_deference_seconds_per_step,
)
from sase.core.agent_hold_facade import snapshot_active_agent_holds
from sase.core.runner_slots import (
    AGENT_ROLE_KEY,
    notify_runner_slot_state_changed,
    recorded_agent_role,
    resolve_turn_queue_weight,
    runner_slot_admission_lock,
)
from sase.core.runner_slots.claim_growth import runner_claim_growth
from sase.core.runner_slots.role_grant import (
    GRANTED_AT_ONCE,
    ROLE_GRANT_KEY,
    new_role_grant,
    read_role_grant,
    role_grant_base,
    without_role_grant,
)
from sase.core.runner_slots.urgency import turn_urgency, urgency_config, urgency_state

GROWN = "grant"


class RoleGrantNotSavedError(RuntimeError):
    """Raised when the units were free but the grant could not be recorded."""


def grow_running_turn(
    artifacts_dir: str,
    *,
    role: str,
    weight: float,
    reason: str,
    requested_at: str,
) -> dict[str, Any]:
    """Give the turn in *artifacts_dir* *weight* units if they are free now.

    Returns core's decision. Its ``outcome`` is ``grant`` only when the turn's
    own record is known to hold the new weight.
    """
    meta = read_live_agent_meta(artifacts_dir)
    levels = urgency_config()
    covering = resolve_turn_queue_weight(
        predecessor=None,
        turn_role=role,
        borrowed_role=True,
        urgency=turn_urgency(
            meta,
            levels.table,
            base_role=recorded_agent_role(without_role_grant(meta)),
        ),
    )
    with runner_slot_admission_lock():
        now = datetime.now(UTC)
        records = scan_runner_slot_records()
        _, holds, _ = snapshot_active_agent_holds(records, now=now)
        decision = runner_claim_growth(
            records,
            record_liveness_probe(),
            artifact_dir=_scanned_artifact_dir(records, artifacts_dir),
            weight=weight,
            effective_limit=float(get_max_running_agents()),
            now=now.isoformat(),
            deference_seconds_per_step=get_runner_slot_deference_seconds_per_step(),
            deference_max_seconds=get_runner_slot_deference_max_seconds(),
            active_holds=holds,
            urgency=urgency_state(levels.table) if levels.table else None,
            urgency_level=covering.urgency_level,
        )
        if decision["outcome"] != GROWN:
            return decision
        grant = new_role_grant(
            read_live_agent_meta(artifacts_dir),
            role=role,
            weight=weight,
            reason=reason,
            how=GRANTED_AT_ONCE,
            requested_at=requested_at,
            granted_at=now.isoformat(),
        )
        fields = {
            ROLE_GRANT_KEY: grant,
            AGENT_ROLE_KEY: role,
            "queue_weight": weight,
            "queue_weight_explicit": True,
        }
        update_meta_fields(artifacts_dir, fields)
        # The write above reports no error, so only the file can confirm it.
        saved = read_live_agent_meta(artifacts_dir)
        notify_runner_slot_state_changed()
        if any(saved.get(key) != value for key, value in fields.items()):
            raise RoleGrantNotSavedError("the grant could not be saved")
    return decision


def _scanned_artifact_dir(records: list[Any], artifacts_dir: str) -> str:
    """Return the scan's spelling of *artifacts_dir*."""
    real = os.path.realpath(artifacts_dir)
    return next(
        (
            record.artifact_dir
            for record in records
            if os.path.realpath(record.artifact_dir) == real
        ),
        artifacts_dir,
    )


def end_role_grant(artifacts_dir: str, *, how: str | None = None) -> bool:
    """Put the turn's own weight and role back, and note when the grant ended.

    With *how*, only a grant of that kind ends. Returns whether one did.
    """
    grant = read_role_grant(read_live_agent_meta(artifacts_dir))
    if (
        grant is None
        or grant.get("ended_at")
        or (how is not None and grant["how"] != how)
    ):
        return False
    base = role_grant_base(grant)
    # Giving units back is always safe, so this needs no admission lock.
    update_meta_fields(
        artifacts_dir,
        {ROLE_GRANT_KEY: {**grant, "ended_at": datetime.now(UTC).isoformat()}, **base},
        remove_keys=[
            key
            for key in ("queue_weight", "queue_weight_explicit", AGENT_ROLE_KEY)
            if key not in base
        ],
    )
    notify_runner_slot_state_changed()
    return True


def format_units(value: float) -> str:
    """Return *value* as words, such as ``4 units`` or ``1 unit``."""
    return f"{value:g} unit" if value == 1 else f"{value:g} units"


def with_role_request_notice(prompt: str, artifacts_dir: str | None) -> str:
    """Tell a light turn how to ask for the worker role before heavy work.

    The line comes last, because some providers read a leading ``/command``.
    """
    notice = _role_request_notice(artifacts_dir)
    return prompt if notice is None else f"{prompt.rstrip()}\n\n{notice}\n"


def _role_request_notice(artifacts_dir: str | None) -> str | None:
    from sase.core.runner_slots import (
        DEFAULT_QUEUE_WEIGHT,
        WORKER_ROLE,
        valid_queue_weight,
    )
    from sase.core.runner_slots.role_grant import (
        role_weight,
    )
    from sase.turns.settlement import project_name_from_artifacts_dir

    # The command acts on the turn that these two name.
    if (
        not artifacts_dir
        or not os.environ.get("SASE_AGENT")
        or os.environ.get("SASE_ARTIFACTS_DIR") != artifacts_dir
    ):
        return None
    meta: Mapping[str, Any] = read_live_agent_meta(artifacts_dir)
    if not meta.get("run_started_at"):
        return None
    held = valid_queue_weight(
        meta.get("queue_weight", DEFAULT_QUEUE_WEIGHT),
        explicit=meta.get("queue_weight_explicit") is True,
    )
    if held is None or held >= role_weight(
        WORKER_ROLE, project_name_from_artifacts_dir(artifacts_dir)
    ):
        return None
    units = f"{held:g} capacity unit" + ("" if held == 1 else "s")
    return (
        f"Host notice: you hold {units}. Right before a build, a test suite, or "
        "another long CPU-heavy command, run "
        "`sase role request worker '<what you will run and why>'` and follow its "
        "reply. Don't ask for reading or searching."
    )


__all__ = [
    "GROWN",
    "RoleGrantNotSavedError",
    "end_role_grant",
    "format_units",
    "grow_running_turn",
    "with_role_request_notice",
]
