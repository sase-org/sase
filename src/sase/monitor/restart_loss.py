"""A watched command that a restart of the machine cut off.

Its state is ``lost``, like that of a command whose supervisor died while the
machine stayed up. Only its termination reason tells the two apart, and only a
restart gives it a second life: its follow-up agent starts and is told that the
result is unknown.

Settlement never starts that agent. Right after a boot, the network can be down
or a login locked, and the machine may be restarting in circles. The recovery
after the restart weighs that and calls :func:`sase.monitor.hand_over`, which
goes the same way as a person's ``sase monitor resume``. Until then the monitor
keeps its workspace. An unknown result is never committed.
"""

from __future__ import annotations

from collections.abc import Mapping, MutableMapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from .naming import short_monitor_id

#: The termination reason of a command that ended with its boot.
RESTART_LOSS_REASON = "reboot"

#: ``recovery``: the recovery after the restart starts the follow-up agent.
#: ``person``: only ``sase monitor resume`` does.
type _FollowupStarter = Literal["recovery", "person"]

_STARTER_FIELD = "monitor_after_restart"

_UNKNOWN_RESULT = "the machine restarted, so the result of the command is unknown"

_PROMPT_NOTE = (
    "The machine restarted while this command was running, so its result is "
    "unknown. It may have run in part. Its saved output below can end early and "
    "proves nothing. Check what the command already changed before you run it "
    "again."
)
_UNCOMMITTED_NOTE = "The completion you prepared did not run, so nothing was committed."


@dataclass(frozen=True, slots=True)
class _RestartPlan:
    """What follows a command if a restart cuts it off."""

    decision: Mapping[str, Any] | None
    """The branch of the frozen outcome policy, as resolved at the start. It is
    ``None`` if the policy cannot be read, and then nobody starts by itself."""
    commits_on_success: bool | None
    """SASE would have committed by itself once the command had passed. ``None``
    is unknown."""
    is_wait: bool
    """It is a plain ``sleep``, which keeps its own end time instead."""

    @property
    def has_follow_up(self) -> bool | None:
        """Whether an agent follows. ``None`` is unknown."""
        from .outcome_policy import decision_continues

        return None if self.decision is None else decision_continues(self.decision)


def was_lost_to_restart(meta: Mapping[str, Any]) -> bool:
    """Return whether a restart cut off the command of *meta*."""
    return (
        meta.get("monitor_state") == "lost"
        and meta.get("monitor_termination_reason") == RESTART_LOSS_REASON
    )


def restart_plan(artifacts_dir: str, meta: Mapping[str, Any]) -> _RestartPlan:
    """Return what follows the command of *meta* if a restart cuts it off."""
    from .outcome_policy import completes_by_host, restart_policy_decision
    from .reconcile import monitor_command_argv_from_meta, parse_pure_sleep_duration

    return _RestartPlan(
        decision=restart_policy_decision(artifacts_dir, meta),
        commits_on_success=completes_by_host(artifacts_dir, meta),
        is_wait=parse_pure_sleep_duration(monitor_command_argv_from_meta(meta))
        is not None,
    )


def followup_starter(meta: Mapping[str, Any]) -> _FollowupStarter | None:
    """Return who starts the follow-up agent of a lost command, if anyone can."""
    starter = meta.get(_STARTER_FIELD)
    return starter if starter in ("recovery", "person") else None


def choose_followup_starter(
    artifacts_dir: str,
    meta: MutableMapping[str, Any],
    plan: _RestartPlan,
    *,
    recovery_declined: bool,
) -> _FollowupStarter | None:
    """Decide who starts the follow-up agent of a lost command, and save it."""
    from sase.axe.run_agent_helpers_artifacts import update_meta_field

    starter: _FollowupStarter | None = None
    if plan.commits_on_success is not False or plan.has_follow_up is None:
        starter = "person"
    elif plan.has_follow_up and not plan.is_wait:
        by_recovery = not recovery_declined and _recovery_decides(artifacts_dir, meta)
        starter = "recovery" if by_recovery else "person"
    if starter is not None:
        meta[_STARTER_FIELD] = starter
        update_meta_field(artifacts_dir, _STARTER_FIELD, starter)
    return starter


def end_wait_for_recovery(artifacts_dir: str, *, launched: bool) -> None:
    """Save that the recovery is done with the follow-up agent of a command."""
    from sase.axe.run_agent_helpers_artifacts import update_meta_field

    starter: _FollowupStarter | None = None if launched else "person"
    update_meta_field(artifacts_dir, _STARTER_FIELD, starter)


def forget_followup_starter(meta: MutableMapping[str, Any]) -> None:
    """Drop from *meta* who starts the follow-up agent, because nobody has to."""
    meta.pop(_STARTER_FIELD, None)


def _recovery_decides(artifacts_dir: str, meta: Mapping[str, Any]) -> bool:
    """Return whether the recovery after the restart still looks at this one."""
    from sase.config import get_reboot_recover_agents
    from sase.reboot.claims import RestartClaims

    identity = meta.get("monitor_supervisor_identity")
    owner = RestartClaims().owner(
        artifacts_dir, identity if isinstance(identity, str) else ""
    )
    return owner == "restart" and get_reboot_recover_agents()


# --- What people and agents read --------------------------------------------


def followup_refusal(meta: Mapping[str, Any]) -> str:
    """Say why no follow-up agent runs yet, and what starts it."""
    resume = f"`{_resume_command(meta)}`"
    if followup_starter(meta) == "recovery":
        return (
            f"{_UNKNOWN_RESULT}; its follow-up agent starts once the machine is "
            f"ready, or now with {resume}"
        )
    if meta.get("monitor_completion_ref"):
        return f"{_UNKNOWN_RESULT} and nothing was committed; continue with {resume}"
    return f"{_UNKNOWN_RESULT}; start its follow-up agent with {resume}"


def _resume_command(meta: Mapping[str, Any]) -> str:
    """Return the command that starts the follow-up agent of *meta*."""
    return f"sase monitor resume {_short_id(meta)}"


def restart_prompt_note(meta: Mapping[str, Any]) -> str | None:
    """Return what the follow-up agent must know about the restart, if any."""
    if not was_lost_to_restart(meta):
        return None
    if meta.get("monitor_completion_ref"):
        return f"{_PROMPT_NOTE} {_UNCOMMITTED_NOTE}"
    return _PROMPT_NOTE


def post_restart_loss_notice(
    meta: Mapping[str, Any],
    *,
    project_name: str | None,
    followup_error: str | None,
) -> None:
    """Tell the user once that a restart cut a command off.

    Never raises, because a notice must not fail a settlement.
    """
    try:
        _post_notice(meta, project_name=project_name, followup_error=followup_error)
    except Exception:  # noqa: BLE001 - see the docstring.
        return


def _post_notice(
    meta: Mapping[str, Any],
    *,
    project_name: str | None,
    followup_error: str | None,
) -> None:
    from uuid import uuid4

    from sase.core.time import get_timezone
    from sase.notifications.models import Notification, normalize_notification_tags
    from sase.notifications.store import load_notifications, upsert_notification

    monitor_id = str(meta.get("monitor_id") or "")
    if not monitor_id or not project_name:
        return
    dedup_key = f"reboot-lost:{project_name}:{monitor_id}"
    if any(
        row.sender == "monitor" and row.dedup_key == dedup_key
        for row in load_notifications(include_dismissed=True)
    ):
        return
    notes = [
        f"Monitor {_short_id(meta)} lost to a reboot",
        f"Command `{meta.get('monitor_command') or 'unknown'}` never reported an "
        "outcome",
        _what_to_do(meta),
    ]
    if followup_error and followup_starter(meta) is None:
        notes.append(f"Follow-up: {followup_error}")
    lane = str(meta.get("agent_session") or "").strip()
    member = str(meta.get("name") or "").strip()
    action_data = {"cl_name": lane, "agent_name": member} if lane and member else {}
    now = datetime.now(get_timezone()).isoformat()
    upsert_notification(
        Notification(
            id=str(uuid4()),
            timestamp=now,
            sender="monitor",
            icon="⚙",
            color=None,
            notes=notes,
            tags=normalize_notification_tags(["monitor", "reboot", "lost"]),
            action="JumpToAgent" if action_data else None,
            action_data=action_data,
            dedup_key=dedup_key,
        ),
        plus_one_note=notes[0],
        plus_one_timestamp=now,
    )


def _what_to_do(meta: Mapping[str, Any]) -> str:
    starter = followup_starter(meta)
    if starter is None:
        return f"See what it did with `sase monitor show {_short_id(meta)}`"
    resume = f"`{_resume_command(meta)}`"
    if starter == "recovery":
        return (
            "Its follow-up agent starts once the machine is ready. To start it "
            f"now: {resume}"
        )
    if meta.get("monitor_completion_ref"):
        return f"Nothing was committed. To continue: {resume}"
    return f"To start its follow-up agent: {resume}"


def _short_id(meta: Mapping[str, Any]) -> str:
    monitor_id = meta.get("monitor_id")
    return short_monitor_id(monitor_id) if isinstance(monitor_id, str) else "unknown"


__all__ = [
    "RESTART_LOSS_REASON",
    "choose_followup_starter",
    "end_wait_for_recovery",
    "followup_refusal",
    "followup_starter",
    "forget_followup_starter",
    "post_restart_loss_notice",
    "restart_plan",
    "restart_prompt_note",
    "was_lost_to_restart",
]
