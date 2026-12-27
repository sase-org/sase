"""Healer claimed-pass orchestration: classify, gate, and decide relaunch."""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Mapping
from typing import Any

from sase.agent.auto_restart._healer_common import (
    HealerOutcome,
    HealerTarget,
    SkipDecision,
    annotate_record,
    apply_skip_rules,
    decline_heal,
    decline_skipped,
    defer_heal,
    escalate_healer,
)
from sase.agent.auto_restart.healer_readopt import readopt_claimed, runner_refusal
from sase.agent.auto_restart.healer_relaunch import relaunch_claimed


#: What starting a held handoff again imports, whichever kind it is.
_READOPT_PROBE_MODULES = (
    "sase.axe.run_agent_exec_staged_recovery",
    "sase.axe.run_agent_successor_delivery",
    "sase.gate_turn.publisher",
    "sase.monitor.start_stage_adopt",
)


def heal_claimed(
    stored: Any,
    target: HealerTarget,
    *,
    done: Mapping[str, Any],
    meta: Mapping[str, Any],
    dry_run: bool,
    lineage_root: str | None = None,
    classify: Callable | None = None,
    check_quiescence: Callable | None = None,
    run_probe: Callable | None = None,
    plan_restart: Callable | None = None,
    execute_restart: Callable | None = None,
    recover_handoff: Callable | None = None,
    derive_episode: Callable | None = None,
    now: float,
    silenced: bool = True,
) -> HealerOutcome:
    from sase.agent.auto_restart import ledger as ledger_mod

    key = stored.record.key
    skip: SkipDecision = apply_skip_rules(target, done=done, meta=meta)
    if skip.skip:
        return decline_skipped(
            stored, target, skip, now=now, dry_run=dry_run, silenced=silenced
        )

    try:
        assembled = _assemble(target, done=done, meta=meta)
    except Exception as exc:
        return defer_heal(
            stored,
            target,
            f"could not assemble inputs: {exc}",
            now=now,
            dry_run=dry_run,
        )
    classifier = classify or _classify_default
    verdict = classifier(assembled)
    stored = _store_verdict(stored, verdict, assembled, dry_run=dry_run)
    episode_id = _episode_id(verdict, assembled, derive_episode)
    if episode_id is not None and not dry_run:
        stored = annotate_record(stored, episode_id=episode_id)
    terminal = _terminal_verdict(
        stored, target, verdict, now=now, dry_run=dry_run, silenced=silenced
    )
    if terminal is not None:
        return terminal

    if verdict.mode == "defer" and verdict.reason != "probe_pending":
        return defer_heal(
            stored,
            target,
            verdict.reason_text or "classifier deferred",
            now=now,
            dry_run=dry_run,
        )

    if _holds_readoptable_handoff(assembled):
        # The doorbell rings while the runner is still on its way out.
        refusal = runner_refusal(meta)
        if refusal is not None:
            return defer_heal(stored, target, refusal, now=now, dry_run=dry_run)

    quiescence = (check_quiescence or _quiescence_default)()
    if not quiescence.ok:
        return defer_heal(
            stored,
            target,
            quiescence.reason or "managed code is not quiescent",
            now=now,
            dry_run=dry_run,
        )

    if verdict.mode == "defer" and verdict.reason == "probe_pending":
        probe_ok, probe_failures = _probe_for_verdict(
            verdict, assembled, run_probe=run_probe
        )
        assembled = _with_probe_result(assembled, ok=probe_ok, failures=probe_failures)
        verdict = classifier(assembled)
        stored = _store_verdict(stored, verdict, assembled, dry_run=dry_run)
        episode_id = _episode_id(verdict, assembled, derive_episode) or episode_id
        if episode_id is not None and not dry_run:
            stored = annotate_record(stored, episode_id=episode_id)
        terminal = _terminal_verdict(
            stored, target, verdict, now=now, dry_run=dry_run, silenced=silenced
        )
        if terminal is not None:
            return terminal
        if verdict.mode == "defer":
            detail = verdict.reason_text or "classifier deferred after probe"
            if not probe_ok and probe_failures:
                detail = f"{detail}; probe failed: {'; '.join(probe_failures)[:300]}"
            return defer_heal(stored, target, detail, now=now, dry_run=dry_run)

    episode_id = _episode_id(verdict, assembled, derive_episode) or episode_id
    if episode_id is not None and not dry_run:
        stored = annotate_record(stored, episode_id=episode_id)

    storm = _storm_decision(episode_id, now=now)
    if not storm.allowed:
        from sase.agent.auto_restart import storm as storm_mod

        if not dry_run:
            try:
                already_paused, _ = storm_mod.is_paused()
            except Exception:
                already_paused = False
            if not already_paused:
                # The pass that trips sends the one storm escalation for the
                # episode; every later target while paused declines quietly.
                storm_mod.trip_pause(reason=storm.reason, episode=episode_id)
                escalate_healer(
                    target, storm.reason, episode_id=episode_id, kind="storm"
                )
        return decline_heal(
            stored,
            target,
            "paused",
            storm.reason,
            now=now,
            dry_run=dry_run,
            silenced=False,
        )

    readopt = verdict.mode == "readopt"
    if dry_run and readopt:
        return HealerOutcome(
            action="dry_run",
            reason="would_readopt",
            reason_text="dry run: handoff skew verified; nothing started again",
            ledger_key=key,
        )
    if dry_run:
        return HealerOutcome(
            action="dry_run",
            reason="would_relaunch",
            reason_text="dry run: pre-provider skew verified; nothing relaunched",
            ledger_key=key,
        )
    if readopt:
        # Never fall through: a relaunch would wipe the finished turn and
        # repeat its prompt.
        return readopt_claimed(
            stored,
            target,
            episode_id=episode_id,
            now=now,
            silenced=silenced,
            recover=recover_handoff,
        )
    return relaunch_claimed(
        stored,
        target,
        done=done,
        meta=meta,
        verdict=verdict,
        assembled=assembled,
        episode_id=episode_id,
        lineage_root=lineage_root or stored.record.lineage_root,
        plan_restart=plan_restart,
        execute_restart=execute_restart,
        now=now,
        silenced=silenced,
    )


def _holds_readoptable_handoff(assembled: Any) -> bool:
    context = getattr(assembled, "context", None)
    return getattr(context, "has_readoptable_handoff", False) is True


def _episode_id(
    verdict: Any, assembled: Any, derive_episode: Callable | None
) -> str | None:
    episode_id = getattr(verdict, "episode_id", None)
    if episode_id is None and derive_episode is not None:
        try:
            episode_id = derive_episode(assembled.witnesses).id or None
        except Exception:
            episode_id = None
    return episode_id


def _assemble(target: HealerTarget, *, done: Mapping, meta: Mapping) -> Any:
    from sase.agent.auto_restart.history import candidate_log_tail
    from sase.agent.auto_restart.inputs import assemble_done_row_input
    from sase.agent.auto_restart.managed_roots import collect_managed_roots

    log_tail = ""
    try:
        from sase.agent.auto_restart.history import FailedCandidate
        from sase.agent.auto_restart.inputs import find_runner_log

        output_path = done.get("output_path")
        log_path = find_runner_log(
            target.artifacts_dir.name,
            output_path if isinstance(output_path, str) else None,
        )

        candidate = FailedCandidate(
            source="done",
            name=target.agent_name,
            project=target.project,
            died_at=target.died_at,
            mtime=None,
            artifacts_dir=target.artifacts_dir,
            done=dict(done),
            meta=dict(meta),
            bundle=None,
            log_path=log_path,
        )
        log_tail = candidate_log_tail(candidate)
    except Exception:
        log_tail = ""
    return assemble_done_row_input(
        artifacts_dir=target.artifacts_dir,
        done=done,
        meta=meta,
        managed_roots=collect_managed_roots(),
        project=target.project,
        died_at=target.died_at,
        log_tail=log_tail,
    )


def _terminal_verdict(
    stored: Any,
    target: HealerTarget,
    verdict: Any,
    *,
    now: float,
    dry_run: bool,
    silenced: bool,
) -> HealerOutcome | None:
    """Apply the notification policy for verdicts that start nothing."""
    mode = getattr(verdict, "mode", "decline")
    if mode in ("relaunch", "readopt", "defer"):
        return None
    reason = getattr(verdict, "reason", None) or mode or "declined"
    reason_text = getattr(verdict, "reason_text", None) or "classifier declined"
    escalate_kind = "post_provider" if mode == "notify_post_provider" else "decline"
    return decline_heal(
        stored,
        target,
        reason,
        reason_text,
        now=now,
        dry_run=dry_run,
        escalate=silenced,
        episode_id=getattr(verdict, "episode_id", None),
        escalate_kind=escalate_kind,
        silenced=silenced,
    )


def _with_probe_result(assembled: Any, *, ok: bool, failures: tuple[str, ...]) -> Any:
    """Attach the fresh-interpreter witness before classifying again."""
    from dataclasses import replace
    from types import SimpleNamespace

    witnesses = replace(
        assembled.witnesses,
        probe=SimpleNamespace(ok=ok, failures=failures),
    )
    return replace(assembled, witnesses=witnesses)


def _classify_default(assembled: Any) -> Any:
    from sase.core.agent_auto_restart_facade import classify_agent_failure

    return classify_agent_failure(
        assembled.context, assembled.witnesses, assembled.facts
    )


def _quiescence_default() -> Any:
    from sase.agent.auto_restart.quiescence import check_quiescence
    from sase.config._settings_system import (
        get_agent_auto_restart_quiescence_seconds,
    )

    return check_quiescence(
        quiescence_seconds=get_agent_auto_restart_quiescence_seconds()
    )


def _probe_for_verdict(
    verdict: Any, assembled: Any, *, run_probe: Callable | None
) -> tuple[bool, tuple[str, ...]]:
    from sase.agent.auto_restart.probe import (
        probe_modules_for_frames,
        run_probe as _run,
    )

    probe_wire = getattr(assembled.witnesses, "probe", None)
    if probe_wire is not None and getattr(probe_wire, "ok", False):
        return True, ()
    modules = probe_modules_for_frames(
        list(getattr(assembled.facts, "frames", None) or []),
        target_module=getattr(verdict, "origin_module", None),
    )
    binding_checks: list[tuple[str, str]] = []
    missing = getattr(verdict, "missing_symbol", None)
    origin = getattr(verdict, "origin_module", None)
    if origin == "sase_core_rs" and missing:
        binding_checks.append(("sase_core_rs", missing))
    if _holds_readoptable_handoff(assembled):
        if not modules and not binding_checks:
            return False, ("nothing from this failure could be probed",)
        modules = [*modules, *_READOPT_PROBE_MODULES]
    result = (run_probe or _run)(modules, binding_checks=binding_checks)
    return bool(result.ok), tuple(result.failures)


def _storm_decision(episode_id: str | None, *, now: float | None = None) -> Any:
    from sase.agent.auto_restart import ledger as ledger_mod
    from sase.agent.auto_restart import storm as storm_mod
    from sase.config._settings_system import (
        get_agent_auto_restart_storm_max_per_30m,
        get_agent_auto_restart_storm_max_per_episode,
    )

    paused, _ = storm_mod.is_paused()
    if paused:
        from sase.agent.auto_restart.storm import StormDecision

        return StormDecision(allowed=False, reason="auto-restart is paused")
    return storm_mod.storm_check(
        ledger_mod.iter_ledger_records(),
        episode_id=episode_id,
        max_per_episode=get_agent_auto_restart_storm_max_per_episode(),
        max_per_30m=get_agent_auto_restart_storm_max_per_30m(),
        now=now,
    )


def _store_verdict(stored: Any, verdict: Any, assembled: Any, *, dry_run: bool) -> Any:
    """Persist the verdict and return the record that later writes must extend."""
    if dry_run:
        return stored
    from sase.agent.auto_restart import ledger as ledger_mod
    from sase.core.agent_auto_restart_wire import (
        auto_restart_witnesses_to_dict,
        recovery_verdict_to_dict,
    )

    try:
        verdict_dict = recovery_verdict_to_dict(verdict)
    except Exception:
        verdict_dict = {"signature": getattr(verdict, "signature", None)}
    try:
        witnesses_dict = auto_restart_witnesses_to_dict(assembled.witnesses)
    except Exception:
        witnesses_dict = {}
    with contextlib.suppress(Exception):
        return ledger_mod.store_ledger_record(
            stored,
            extra={
                "python_verdict": verdict_dict,
                "python_witnesses": witnesses_dict,
            },
        )
    return stored


__all__ = [
    "heal_claimed",
]
