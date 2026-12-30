"""Shared healer plumbing: models, ledger annotations, and notifications.

Public names in this private module are the only cross-module sharing
point for the healer split. Every other healer module keeps its
``_``-prefixed helpers local and imports shared behavior from here.
"""

from __future__ import annotations

import contextlib
import json
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sase.agent.bead_cancel import canceled_start
from sase.agent.staged_handoff_evidence import (
    adopted_since_failure,
    repairable_handoff,
)

#: The decline reason of a failure whose bead a person canceled.
BEAD_CANCELED_REASON = "bead_canceled"
#: The decline reason of a held handoff that somebody already started again.
ALREADY_READOPTED_REASON = "already_readopted"


@dataclass(frozen=True)
class HealerTarget:
    """One failure the healer should attempt."""

    artifacts_dir: Path
    project: str
    agent_name: str
    died_at: float | None = None


@dataclass(frozen=True)
class HealerOutcome:
    """What one healer pass did with one target."""

    action: str
    reason: str
    reason_text: str
    ledger_key: str | None = None
    launched_artifacts_dir: str | None = None
    evidence_dir: str | None = None


@dataclass(frozen=True)
class SkipDecision:
    """One skip-rule evaluation."""

    skip: bool
    decline_reason: str = ""
    reason_text: str = ""
    loud: bool = True


def read_json(path: Path) -> dict[str, Any] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, NotADirectoryError, OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def apply_skip_rules(
    target: HealerTarget,
    *,
    done: Mapping[str, Any],
    meta: Mapping[str, Any],
) -> SkipDecision:
    """Apply the user-intent skip rules against fresh state (re-validated)."""
    if meta.get("auto_restart") is not None:
        return SkipDecision(
            skip=True,
            decline_reason="already_restarted",
            reason_text="auto-restart skipped — already restarted once",
        )
    if _is_remote_done(done, meta):
        return SkipDecision(
            skip=True,
            decline_reason="remote",
            reason_text="auto-restart skipped — remote agent",
            loud=False,
        )
    if _outcome_is_killed(done):
        return SkipDecision(
            skip=True,
            decline_reason="killed",
            reason_text="auto-restart skipped — agent was killed or stopped",
            loud=False,
        )
    if _outcome_is_hijacked(done, target):
        return SkipDecision(
            skip=True,
            decline_reason="agent_hijacked",
            reason_text="auto-restart skipped — agent was hijacked",
            loud=False,
        )
    if str(done.get("outcome", "")) != "failed":
        return SkipDecision(
            skip=True,
            decline_reason="no_longer_failed",
            reason_text="auto-restart skipped — row is no longer failed",
            loud=False,
        )
    canceled = canceled_start(target.artifacts_dir)
    if canceled is not None:
        return SkipDecision(
            skip=True,
            decline_reason=BEAD_CANCELED_REASON,
            reason_text=f"auto-restart skipped — {canceled.reason}",
            loud=False,
        )
    if _find_moved_on(target, meta):
        return SkipDecision(
            skip=True,
            decline_reason="manual_relaunch",
            reason_text="auto-restart skipped — already relaunched by hand",
            loud=False,
        )
    if adopted_since_failure(target.artifacts_dir, done):
        return SkipDecision(
            skip=True,
            decline_reason=ALREADY_READOPTED_REASON,
            reason_text="its handoff was already started again by hand",
            loud=False,
        )
    if _has_pending_marker(target, meta, done):
        return SkipDecision(
            skip=True,
            decline_reason="needs_user_decision",
            reason_text=(
                "not restarted — holding a question, plan, or gate marker"
                if held_remedy(target) is None
                else "its handoff is on hold and needs a person"
            ),
        )
    return SkipDecision(skip=False)


def _is_remote_done(done: Mapping[str, Any], meta: Mapping[str, Any]) -> bool:
    for mapping in (done, meta):
        value = mapping.get("is_remote") if isinstance(mapping, Mapping) else None
        if value is True:
            return True
    return False


def _outcome_is_killed(done: Mapping[str, Any]) -> bool:
    outcome = str(done.get("outcome", ""))
    if outcome in ("killed", "stopped", "cancelled", "canceled"):
        return True
    kill_source = str(done.get("kill_source") or "")
    return bool(kill_source) and outcome != "failed"


def _outcome_is_hijacked(done: Mapping[str, Any], target: HealerTarget) -> bool:
    if str(done.get("outcome", "")) == "hijacked":
        return True
    recovery = done.get("recovery")
    if isinstance(recovery, Mapping) and str(recovery.get("kind") or "") == "hijack":
        return True
    try:
        from sase.agent._user_kill_intent import has_hijack_intent

        return bool(has_hijack_intent(target.artifacts_dir))
    except Exception:
        return False


def _find_moved_on(target: HealerTarget, meta: Mapping[str, Any]) -> bool:
    """Return whether the user already handled this failure by hand.

    True when the name now resolves to a different artifacts dir (a manual
    ``,x`` or relaunch won the race), or when the name is gone from the
    index *and* the failed row itself is gone (dismissed or wiped). A
    missing index entry with the failed row still on disk is a stale
    index, not user intent: the ledger still guards at-most-once.
    """
    try:
        from sase.agent.names._lookup_named import find_named_agent
    except Exception:
        return False
    name = str(meta.get("name") or meta.get("workflow_name") or "")
    if not name:
        return False
    try:
        agent = find_named_agent(name)
    except Exception:
        return False
    if agent is None:
        return not (target.artifacts_dir / "done.json").is_file()
    try:
        current = str(Path(str(agent.artifacts_dir)).resolve())
        wanted = str(target.artifacts_dir.resolve())
    except OSError:
        return False
    return current != wanted


def _has_pending_marker(
    target: HealerTarget, meta: Mapping[str, Any], done: Mapping[str, Any]
) -> bool:
    """Return whether the row waits on a person or on another reconciler.

    A held staged handoff that this failure left behind and that can start
    again is the one exception: the classifier decides about it.
    """
    try:
        from sase.agent.auto_restart.inputs import (
            pending_handoff,
            pending_marker_handoff,
            pending_question,
        )
    except Exception:
        return False
    try:
        if bool(pending_question(target.artifacts_dir, meta)):
            return True
    except Exception:
        pass
    try:
        if repairable_handoff(target.artifacts_dir, done) is not None:
            return bool(pending_marker_handoff(target.artifacts_dir))
        return bool(pending_handoff(target.artifacts_dir))
    except Exception:
        return False


def annotate_record(
    stored: Any,
    *,
    decline_reason: str | None = None,
    launched_artifacts_dir: str | None = None,
    evidence_dir: str | None = None,
    episode_id: str | None = None,
    planned_name: str | None = None,
) -> Any:
    """Persist annotation-only wire fields without a state transition."""
    import dataclasses

    from sase.agent.auto_restart import ledger as ledger_mod

    record = stored.record
    changes: dict[str, Any] = {}
    if decline_reason is not None:
        changes["decline_reason"] = decline_reason
    if launched_artifacts_dir is not None:
        changes["launched_artifacts_dir"] = launched_artifacts_dir
    if evidence_dir is not None:
        changes["evidence_dir"] = evidence_dir
    if episode_id is not None:
        changes["episode_id"] = episode_id
    if planned_name is not None:
        changes["planned_name"] = planned_name
    if not changes:
        return stored
    return ledger_mod.store_ledger_record(
        ledger_mod.StoredLedgerRecord(
            record=dataclasses.replace(record, **changes), extra=dict(stored.extra)
        )
    )


def defer_heal(
    stored: Any, target: HealerTarget, detail: str, *, now: float, dry_run: bool = False
) -> HealerOutcome:
    from sase.agent.auto_restart import ledger as ledger_mod

    if not dry_run:
        stored = ledger_mod.advance_ledger_record(
            stored, "defer", note=detail, at=ledger_mod.timestamp_for(now)
        )
    write_recovery(
        target,
        "deferred",
        detail,
        now=now,
        dry_run=dry_run,
        ledger_key=stored.record.key,
        episode_id=stored.record.episode_id,
    )
    return HealerOutcome(
        action="deferred",
        reason="deferred",
        reason_text=detail,
        ledger_key=stored.record.key,
    )


def decline_skipped(
    stored: Any,
    target: HealerTarget,
    skip: SkipDecision,
    *,
    now: float,
    dry_run: bool = False,
    silenced: bool = True,
    episode_id: str | None = None,
) -> HealerOutcome:
    """Decline a row that a skip rule excludes, as loudly as the rule asks."""
    already_restarted = skip.decline_reason == "already_restarted"
    quiet = skip.decline_reason in (BEAD_CANCELED_REASON, ALREADY_READOPTED_REASON)
    return decline_heal(
        stored,
        target,
        skip.decline_reason,
        skip.reason_text,
        now=now,
        dry_run=dry_run,
        escalate=skip.loud,
        episode_id=stored.record.episode_id or episode_id,
        escalate_kind="already_restarted" if already_restarted else "decline",
        # Whoever canceled the bead or started the handoff needs no word.
        silenced=not quiet and (silenced or already_restarted),
        recovery_state=(
            "readopted"
            if skip.decline_reason == ALREADY_READOPTED_REASON
            else "declined"
        ),
    )


def decline_heal(
    stored: Any,
    target: HealerTarget,
    reason: str,
    reason_text: str,
    *,
    now: float,
    dry_run: bool,
    escalate: bool = False,
    episode_id: str | None = None,
    escalate_kind: str = "decline",
    silenced: bool = True,
    recovery_state: str = "declined",
) -> HealerOutcome:
    """Decline one claimed lineage, notifying only for silenced rows.

    A silenced row (doorbell or ``pending`` recovery) gets the loud path —
    escalation copy when ``escalate`` else a re-surface — because its
    terminal outcome would otherwise stay invisible. A row that was not
    silenced already notified the user at failure time, so the decline
    records the ledger and the dim Agents-tab hint only (decision
    ``quiet_declines = quiet``): no ``resurface_failure`` or escalation.
    """
    from sase.agent.auto_restart import ledger as ledger_mod

    if not dry_run:
        stored = ledger_mod.advance_ledger_record(
            stored, "decline", note=reason, at=ledger_mod.timestamp_for(now)
        )
        stored = annotate_record(stored, decline_reason=reason)
        write_recovery(
            target,
            recovery_state,
            reason_text,
            now=now,
            ledger_key=stored.record.key,
            episode_id=episode_id or stored.record.episode_id,
        )
        with contextlib.suppress(Exception):
            ledger_mod.delete_doorbells_for(str(target.artifacts_dir))
        if silenced:
            if escalate:
                escalate_healer(
                    target, reason_text, episode_id=episode_id, kind=escalate_kind
                )
            else:
                resurface_healer(target, reason_text)
    return HealerOutcome(
        action="declined",
        reason=reason,
        reason_text=reason_text,
        ledger_key=stored.record.key,
    )


def _short_episode_ref(episode_id: str | None) -> str:
    """Return the short display ref for an episode id (never ``sase@…``)."""
    if not episode_id or episode_id == "unknown":
        return "a sase update"
    short = episode_id.split("@")[-1] if "@" in episode_id else episode_id
    if not short or short == "unknown":
        return "a sase update"
    return short


def _held_workspace_suffix(target: HealerTarget) -> str:
    """Return the held-workspace phrase, naming the number when known."""
    number: int | None = None
    for filename in ("done.json", "agent_meta.json"):
        try:
            payload = read_json(target.artifacts_dir / filename)
        except Exception:
            payload = None
        if isinstance(payload, Mapping):
            raw = payload.get("workspace_num")
            try:
                candidate = int(raw) if raw is not None else 0
            except (TypeError, ValueError):
                candidate = 0
            if candidate > 0:
                number = candidate
                break
    if number is not None:
        return f"workspace #{number} held with its changes. "
    return "workspace held with its changes. "


def escalate_healer(
    target: HealerTarget,
    reason_text: str,
    *,
    episode_id: str | None,
    kind: str = "decline",
) -> None:
    """Escalate one declined restart with the per-situation loud copy."""
    from sase.agent.auto_restart.notify import publish_escalation

    if kind != "storm" and canceled_start(target.artifacts_dir) is not None:
        return
    handoff_remedy = held_remedy(target)
    by_hand = handoff_remedy or f"Press ,x on {target.agent_name} to retry by hand."
    if kind == "storm":
        title = f"Auto-restart paused: {reason_text[:200]}"
        detail = (
            f"Episode {_short_episode_ref(episode_id)}. Triage the failures, "
            "then run `sase agent auto-restart resume` to re-arm."
        )
    elif kind == "post_provider":
        title = (
            f"{target.agent_name} broke after its model turn during a sase "
            f"update — {_held_workspace_suffix(target)}"
            f"{handoff_remedy or 'Review, then ,x to relaunch.'}"
        )
        detail = reason_text
    elif kind == "already_restarted":
        from sase.agent.auto_restart._notify_report import update_phrase

        phrase = update_phrase(episode_id)
        title = (
            f"This was its automatic restart after {phrase} — not retrying. {by_hand}"
        )
        detail = reason_text
    elif handoff_remedy is not None:
        title = (
            f"Couldn't start {target.agent_name}'s handoff again automatically — "
            f"{reason_text[:160]}"
        )
        detail = f"Its turn is finished and the handoff is on hold. {handoff_remedy}"
    else:
        title = (
            f"Couldn't restart {target.agent_name} automatically — {reason_text[:160]}"
        )
        detail = (
            f"{target.agent_name} broke during a sase update but was left alone: "
            f"{reason_text} Press ,x on it to retry by hand."
        )
    from sase.axe.staged_handoff_notifications import saved_swap_explanation

    explanation = saved_swap_explanation(str(target.artifacts_dir))
    if explanation:
        detail = f"{detail} {explanation}"
    with contextlib.suppress(Exception):
        publish_escalation(
            agent_name=target.agent_name,
            title=title,
            detail=detail,
            episode_id=episode_id,
            kind=kind if kind == "storm" else "decline",
            artifacts_dir=str(target.artifacts_dir),
        )


def held_remedy(target: HealerTarget) -> str | None:
    """Return the next step for a held handoff, or ``None`` without one.

    Relaunching such a row would repeat its whole prompt, so every loud
    message about it names this instead of ``,x``.
    """
    try:
        from sase.axe.staged_handoff_notifications import held_handoff_remedy

        return held_handoff_remedy(str(target.artifacts_dir))
    except Exception:
        return None


def resurface_healer(target: HealerTarget, reason_text: str) -> None:
    from sase.agent.auto_restart.notify import resurface_failure

    if canceled_start(target.artifacts_dir) is not None:
        return
    remedy = held_remedy(target)
    if remedy is not None:
        reason_text = f"{reason_text} {remedy}"
    with contextlib.suppress(Exception):
        resurface_failure(
            agent_name=target.agent_name,
            reason_text=reason_text,
            artifacts_dir=str(target.artifacts_dir),
        )


def publish_relaunch_event(
    target: HealerTarget,
    *,
    verdict: Any,
    episode_id: str | None,
    evidence_dir: str | None,
    handoff: bool = False,
) -> None:
    from sase.agent.auto_restart.notify import publish_relaunch

    files = [evidence_dir] if evidence_dir else []
    with contextlib.suppress(Exception):
        publish_relaunch(
            episode_id=episode_id,
            agent_name=target.agent_name,
            update_ref=_short_episode_ref(episode_id),
            reason_text=getattr(verdict, "reason_text", "") or "",
            evidence_files=files,
            artifacts_stamp=target.artifacts_dir.name,
            handoff=handoff,
        )


def write_recovery(
    target: HealerTarget,
    state: str,
    note: str,
    *,
    now: float | None = None,
    dry_run: bool = False,
    ledger_key: str | None = None,
    episode_id: str | None = None,
    decline_reason: str | None = None,
) -> None:
    """Write the ``recovery`` object on the failed row's ``done.json``.

    Never creates anything: when ``done.json`` is missing (a dismissed or
    wiped row, or the just-wiped pre-relaunch row) it returns without
    writing, so no phantom artifacts directory is recreated. Dry runs
    never write.
    """
    import datetime

    from sase.core.time import get_timezone

    if dry_run:
        return
    path = target.artifacts_dir / "done.json"
    if not path.is_file():
        return
    at = time.time() if now is None else now
    done = read_json(path) or {}
    if not isinstance(done, dict):
        return
    previous = done.get("recovery")
    previous_episode = (
        previous.get("episode_id") if isinstance(previous, dict) else None
    )
    previous_ledger_key = (
        previous.get("ledger_key") if isinstance(previous, dict) else None
    )
    done["recovery"] = {
        "state": state,
        "reason": (decline_reason or note[:200] if state == "declined" else None),
        "reason_text": note,
        "requested_at": (
            previous.get("requested_at")
            if isinstance(previous, dict) and previous.get("requested_at")
            else datetime.datetime.fromtimestamp(at, tz=get_timezone()).isoformat()
        ),
        "updated_at": datetime.datetime.fromtimestamp(
            at, tz=get_timezone()
        ).isoformat(),
        "episode_id": episode_id or previous_episode,
        "ledger_key": ledger_key or previous_ledger_key,
    }
    try:
        from sase.notification_gates.durability import atomic_write_json

        atomic_write_json(path, done)
    except OSError:
        return
    with contextlib.suppress(Exception):
        from sase.core.agent_artifact_index_lifecycle_mutations import (
            update_agent_artifact_index_for_marker_mutation,
        )

        update_agent_artifact_index_for_marker_mutation(target.artifacts_dir)


__all__ = [
    "ALREADY_READOPTED_REASON",
    "BEAD_CANCELED_REASON",
    "HealerOutcome",
    "HealerTarget",
    "SkipDecision",
    "annotate_record",
    "apply_skip_rules",
    "decline_heal",
    "decline_skipped",
    "defer_heal",
    "escalate_healer",
    "held_remedy",
    "publish_relaunch_event",
    "read_json",
    "resurface_healer",
    "write_recovery",
]
