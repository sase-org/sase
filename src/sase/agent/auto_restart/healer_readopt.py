"""Healer readopt: start one held handoff again, at most once per lineage.

A turn whose handoff broke has finished its model work, so its prompt must not
run again. This attempt adopts the saved handoff instead. The failed starter
keeps its row and its ``failed`` outcome; the monitor, gate, or successor turn
it hands to is what the ledger tracks from then on.

The ledger names the action and the staged id before anything is adopted, so a
later pass can tell from the receipt what an interrupted attempt achieved.
"""

from __future__ import annotations

import contextlib
import dataclasses
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from sase.agent.auto_restart._healer_common import (
    ALREADY_READOPTED_REASON,
    BEAD_CANCELED_REASON,
    HealerOutcome,
    HealerTarget,
    apply_skip_rules,
    decline_heal,
    decline_skipped,
    defer_heal,
    escalate_healer,
    publish_relaunch_event,
    read_json,
    write_recovery,
)
from sase.agent.auto_restart.ledger import (
    ACTION_READOPT,
    ADOPTED_BY_HAND_KEY,
    STAGED_ID_KEY,
)
from sase.agent.bead_cancel import canceled_start
from sase.agent.staged_handoff_evidence import (
    adopted_refs,
    handoff_effect_started,
    repairable_handoff,
)

#: How long to let another caller finish an adoption that is under way.
_CONCURRENT_ADOPTION_WAIT_SECONDS = 10.0
_CONCURRENT_ADOPTION_POLL_SECONDS = 0.2

READOPT_FAILED_REASON = "readopt_failed"


def runner_refusal(meta: Mapping[str, Any]) -> str | None:
    """Return why the originating runner still blocks an unattended adoption."""
    from sase.axe.run_agent_exec_staged_recovery_facts import observe_runner

    state = observe_runner(meta)
    if state == "dead":
        return None
    if state == "alive":
        return "its runner is still shutting down"
    return "its runner could not be proven dead"


def readopt_claimed(
    stored: Any,
    target: HealerTarget,
    *,
    episode_id: str | None,
    now: float,
    silenced: bool = True,
    recover: Callable | None = None,
) -> HealerOutcome:
    """Spend this lineage's one attempt on adopting its held handoff again."""
    from sase.agent.auto_restart import ledger as ledger_mod

    # Re-validate against fresh state immediately before spending the attempt.
    fresh_done = read_json(target.artifacts_dir / "done.json") or {}
    fresh_meta = read_json(target.artifacts_dir / "agent_meta.json") or {}
    skip = apply_skip_rules(target, done=fresh_done, meta=fresh_meta)
    if skip.skip:
        return decline_skipped(
            stored, target, skip, now=now, silenced=silenced, episode_id=episode_id
        )
    held = repairable_handoff(target.artifacts_dir, fresh_done)
    if held is None:
        return decline_heal(
            stored,
            target,
            "handoff_changed",
            "its held handoff changed before it could start again",
            now=now,
            dry_run=False,
            escalate=True,
            episode_id=episode_id,
            silenced=silenced,
        )
    refusal = runner_refusal(fresh_meta)
    if refusal is None and _adoption_is_locked(target.artifacts_dir):
        refusal = "another caller is adopting its handoff"
    if refusal is not None:
        return defer_heal(stored, target, refusal, now=now)

    stored = ledger_mod.advance_ledger_record(
        stored,
        "begin_launch",
        note=f"starting its {held.kind} handoff again",
        extra={ledger_mod.ACTION_KEY: ACTION_READOPT, STAGED_ID_KEY: held.staged_id},
        at=ledger_mod.timestamp_for(now),
    )
    write_recovery(
        target,
        "launching",
        "starting its handoff again",
        now=now,
        ledger_key=stored.record.key,
        episode_id=episode_id,
    )
    return _attempt(
        stored,
        target,
        held.staged_id,
        episode_id=episode_id,
        now=now,
        silenced=silenced,
        recover=recover,
    )


def reconcile_readopt(
    stored: Any,
    target: HealerTarget,
    *,
    now: float,
    recover: Callable | None = None,
) -> HealerOutcome:
    """Settle an attempt whose healer died, without ever starting a second one.

    The staged member exists before the attempt, so its name and age prove
    nothing. Only the success receipt does, or an effect that recovery reuses.
    """
    staged_id = str(stored.extra.get(STAGED_ID_KEY) or "")
    raw_silenced = stored.extra.get("python_silenced")
    silenced = raw_silenced if isinstance(raw_silenced, bool) else True
    episode_id = stored.record.episode_id
    refs = adopted_refs(target.artifacts_dir, staged_id)
    if refs is None and handoff_effect_started(target.artifacts_dir, staged_id):
        return _attempt(
            stored,
            target,
            staged_id,
            episode_id=episode_id,
            now=now,
            silenced=silenced,
            recover=recover,
        )
    if refs is None:
        return _settle_failed(
            stored,
            target,
            "the attempt was interrupted before its handoff started",
            episode_id=episode_id,
            now=now,
            silenced=silenced,
        )
    return _settle_adopted(
        stored,
        target,
        refs,
        by_hand=False,
        episode_id=episode_id,
        now=now,
        silenced=silenced,
    )


def _attempt(
    stored: Any,
    target: HealerTarget,
    staged_id: str,
    *,
    episode_id: str | None,
    now: float,
    silenced: bool,
    recover: Callable | None,
) -> HealerOutcome:
    """Run host recovery once and settle the ledger from what it proved."""
    refs: dict[str, Any] | None = None
    by_hand = False
    reason = "host recovery returned no result"
    try:
        result = (recover or _recover_default)(str(target.artifacts_dir), staged_id)
    except Exception as exc:  # noqa: BLE001 - every exit settles the attempt.
        reason = f"{type(exc).__name__}: {exc}"
    else:
        reason = str(result.reason or "host recovery did not adopt it")
        if result.adopted:
            refs = dict(result.destination or {})
            by_hand = result.already_adopted and result.action != "deliver_only"
    if refs is None:
        refs = _adopted_meanwhile(target.artifacts_dir, staged_id)
        by_hand = refs is not None
    if refs is None:
        return _settle_failed(
            stored, target, reason, episode_id=episode_id, now=now, silenced=silenced
        )
    return _settle_adopted(
        stored,
        target,
        refs,
        by_hand=by_hand,
        episode_id=episode_id,
        now=now,
        silenced=silenced,
    )


def _recover_default(artifacts_dir: str, staged_id: str) -> Any:
    from sase.axe.run_agent_exec_staged_recovery import recover_staged_handoff

    return recover_staged_handoff(
        artifacts_dir, mode="repaired", expected_staged_id=staged_id
    )


def _settle_adopted(
    stored: Any,
    target: HealerTarget,
    refs: Mapping[str, Any],
    *,
    by_hand: bool,
    episode_id: str | None,
    now: float,
    silenced: bool,
) -> HealerOutcome:
    """Record the adoption with its destination, and announce only our own."""
    from sase.agent.auto_restart import ledger as ledger_mod

    destination = _verified_destination(refs)
    if destination is None:
        return _settle_failed(
            stored,
            target,
            "its handoff was adopted, but where it went could not be verified",
            episode_id=episode_id,
            now=now,
            silenced=silenced,
        )
    # One write carries the state and the destination, so no crash can leave
    # a launched record that nothing can follow.
    stored = ledger_mod.advance_ledger_record(
        ledger_mod.StoredLedgerRecord(
            record=dataclasses.replace(
                stored.record, launched_artifacts_dir=destination
            ),
            extra=dict(stored.extra),
        ),
        "launched",
        note="handoff adopted by hand" if by_hand else "handoff started again",
        extra={ADOPTED_BY_HAND_KEY: by_hand},
        at=ledger_mod.timestamp_for(now),
    )
    note = (
        "its handoff was started again by hand"
        if by_hand
        else "its handoff was started again after a sase update"
    )
    write_recovery(
        target,
        "readopted",
        note,
        now=now,
        ledger_key=stored.record.key,
        episode_id=episode_id,
    )
    with contextlib.suppress(Exception):
        ledger_mod.delete_doorbells_for(str(target.artifacts_dir))
    if by_hand:
        _refresh_episode(episode_id)
    else:
        publish_relaunch_event(
            target,
            verdict=None,
            episode_id=episode_id,
            evidence_dir=None,
            handoff=True,
        )
    return HealerOutcome(
        action="readopted",
        reason=ALREADY_READOPTED_REASON if by_hand else "readopt",
        reason_text=f"{target.agent_name}: {note}",
        ledger_key=stored.record.key,
        launched_artifacts_dir=destination,
    )


def _settle_failed(
    stored: Any,
    target: HealerTarget,
    reason: str,
    *,
    episode_id: str | None,
    now: float,
    silenced: bool,
) -> HealerOutcome:
    """End the lineage's one attempt; the handoff stays held for a person."""
    from sase.agent.auto_restart import ledger as ledger_mod

    reason = " ".join(reason.split())[:300]
    canceled = canceled_start(target.artifacts_dir) is not None
    decline_reason = BEAD_CANCELED_REASON if canceled else READOPT_FAILED_REASON
    stored = ledger_mod.advance_ledger_record(
        ledger_mod.StoredLedgerRecord(
            record=dataclasses.replace(stored.record, decline_reason=decline_reason),
            extra=dict(stored.extra),
        ),
        "settled_failed",
        note=reason,
        at=ledger_mod.timestamp_for(now),
    )
    write_recovery(
        target,
        "declined",
        f"its handoff could not start again: {reason}",
        now=now,
        ledger_key=stored.record.key,
        episode_id=episode_id,
        decline_reason=decline_reason,
    )
    with contextlib.suppress(Exception):
        ledger_mod.delete_doorbells_for(str(target.artifacts_dir))
    _refresh_episode(episode_id)
    if silenced and not canceled:
        escalate_healer(target, reason, episode_id=episode_id, kind="decline")
    return HealerOutcome(
        action="declined",
        reason=decline_reason,
        reason_text=reason,
        ledger_key=stored.record.key,
    )


def _verified_destination(refs: Mapping[str, Any]) -> str | None:
    """Return the turn an adoption handed to, if its files are really there."""
    from sase.axe._run_agent_exec_staged_shared import ESCALATION_FALLBACK_REF

    # A withdrawn escalation keeps the successor it never launched in its refs.
    keys = (
        ("gate_artifacts_dir",)
        if refs.get(ESCALATION_FALLBACK_REF)
        else ("member_artifacts_dir", "successor_artifacts_dir")
    )
    for key in keys:
        candidate = refs.get(key)
        if isinstance(candidate, str) and candidate:
            if (Path(candidate) / "agent_meta.json").is_file():
                return candidate
    return None


def _adoption_is_locked(artifacts_dir: Path) -> bool:
    from sase.agent.staged_handoff import acquire_adoption_lock

    with acquire_adoption_lock(artifacts_dir, blocking=False) as acquired:
        return not acquired


def _adopted_meanwhile(artifacts_dir: Path, staged_id: str) -> dict[str, Any] | None:
    """Return the refs of an adoption that another caller made or is making."""
    deadline = time.monotonic() + _CONCURRENT_ADOPTION_WAIT_SECONDS
    while True:
        refs = adopted_refs(artifacts_dir, staged_id)
        if refs is not None:
            return refs
        try:
            if not _adoption_is_locked(artifacts_dir):
                return adopted_refs(artifacts_dir, staged_id)
        except Exception:  # noqa: BLE001 - an unusable lock proves nothing.
            return None
        if time.monotonic() >= deadline:
            return None
        time.sleep(_CONCURRENT_ADOPTION_POLL_SECONDS)


def _refresh_episode(episode_id: str | None) -> None:
    if not episode_id:
        return
    with contextlib.suppress(Exception):
        from sase.agent.auto_restart.notify import (
            refresh_episode_report,
            refresh_episode_rows,
        )

        refresh_episode_report(episode_id)
        refresh_episode_rows(episode_id)


__all__ = [
    "READOPT_FAILED_REASON",
    "readopt_claimed",
    "reconcile_readopt",
    "runner_refusal",
]
