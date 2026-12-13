"""Resume ordinary chop batches, replaying their accepted launch context."""

from __future__ import annotations

import inspect
from collections.abc import Callable, Mapping
from typing import Any

from . import chop_batch_store
from ._chop_batch_recovery_resume_ordinary_history import (
    backfill_launched_history_descriptors,
    merge_resumed_launches_into_run,
)
from ._chop_batch_recovery_resume_ordinary_replay import (
    replay_prompt,
    resumed_launch_descriptor,
)
from ._chop_batch_recovery_shared import (
    ChopBatchRecoveryResult,
    batch_clan,
    batch_progress_count,
    deliver_pending_batch_notices,
    emit_batch_notice,
    pending_interruption_episode,
    prepare_batch_notice,
    summarize_manifest,
)
from .chop_batch_store import ChopBatchError


def recover_ordinary_batch(
    routine: str,
    job: str,
    batch_id: str,
    manifest: Mapping[str, Any],
    *,
    launch_agents_from_cwd_fn: Callable[..., Any] | None,
    launch_agent_from_cwd_fn: Callable[..., Any] | None,
    pause_requested_fn: Callable[[], bool] | None,
) -> ChopBatchRecoveryResult:
    from .chop_batch_replay import ChopBatchReplayResult, replay_ordinary_chop_batch

    if not chop_batch_store.acquire_chop_batch_ownership(
        routine, job, batch_id, owner="ordinary-recovery"
    ):
        return ChopBatchRecoveryResult(
            routine=routine,
            job=job,
            batch_id=batch_id,
            kind="blocked",
            reason=f"batch {batch_id!r} already has a live owner",
        )

    ownership_delegated = False
    try:
        from ._chop_batch_recovery_observations import (
            collect_spawn_observations_with_completeness,
        )

        observations, observations_complete, incomplete_reason = (
            collect_spawn_observations_with_completeness(routine, job, manifest)
        )
        if not observations_complete:
            return ChopBatchRecoveryResult(
                routine=routine,
                job=job,
                batch_id=batch_id,
                kind="blocked",
                reason=(
                    "spawn evidence is incomplete; holding without dispatch: "
                    f"{incomplete_reason or 'unreadable evidence'}"
                ),
            )
        clan = batch_clan(manifest)
        initial_summary = summarize_manifest(manifest)
        baseline = batch_progress_count(manifest)
        deliver_pending_batch_notices(routine, job, batch_id)
        matched_names = {
            str(item.get("agent_name") or "")
            for item in observations
            if item.get("observation") == "matched_spawn"
        }
        matched_pending = sum(
            1
            for member in manifest.get("members", [])
            if isinstance(member, Mapping)
            and str(member.get("status") or "pending") in {"pending", "dispatching"}
            and str(member.get("agent_name") or "") in matched_names
        )
        interruption_summary = {
            "launched": initial_summary["launched"] + matched_pending,
            "remaining": max(0, initial_summary["remaining"] - matched_pending),
        }
        held_names = {
            str(item.get("agent_name") or "")
            for item in observations
            if item.get("observation") in {"foreign_conflict", "live_owner"}
        }
        open_names = [
            str(member.get("agent_name") or "")
            for member in manifest.get("members", [])
            if isinstance(member, Mapping)
            and str(member.get("status") or "pending") in {"pending", "dispatching"}
        ]
        all_open_held = bool(open_names) and all(
            name in held_names for name in open_names
        )
        paused = str(manifest.get("status") or "") == "paused"
        episode_id = pending_interruption_episode(routine, job, batch_id)
        recovery_evidence = (
            interruption_summary["launched"] > 0
            or matched_pending > 0
            or paused
            or any(
                isinstance(member, Mapping)
                and str(member.get("status") or "") == "dispatching"
                for member in manifest.get("members", [])
            )
        )
        if (
            episode_id is None
            and recovery_evidence
            and not (all_open_held and not paused)
        ):
            episode_id = emit_batch_notice(
                routine=routine,
                job=job,
                batch_id=batch_id,
                event="interrupted",
                launched=interruption_summary["launched"],
                remaining=interruption_summary["remaining"],
                clan=clan,
            )
        if episode_id is not None:
            prepare_batch_notice(
                routine=routine,
                job=job,
                batch_id=batch_id,
                event="resumed",
                launched=interruption_summary["launched"],
                remaining=interruption_summary["remaining"],
                clan=clan,
                episode_id=episode_id,
                progress_baseline=baseline,
            )
        pending_resumed_launches: list[dict[str, Any]] = []

        def dispatch_member(
            member: dict[str, Any], *, before_spawn: Any, on_spawn_recorded: Any
        ) -> Any:
            launcher = launch_agent_from_cwd_fn or launch_agents_from_cwd_fn
            if launcher is None:
                raise ChopBatchError(
                    "no launcher available for ordinary batch recovery"
                )
            prompt, wait_name, effective_ref = replay_prompt(member, manifest)
            env = _replay_env(routine, job, batch_id, member, prompt)

            def before(
                _segment: int, _slot: int, request: Any, _membership: Any | None
            ) -> None:
                before_spawn(request)

            def recorded(
                _segment: int, _slot: int, record: Any, _membership: Any | None
            ) -> None:
                merge_record = resumed_launch_descriptor(
                    member, record, wait_name, effective_ref
                )
                if merge_record is not None:
                    pending_resumed_launches.append(merge_record)
                on_spawn_recorded(record)

            kwargs: dict[str, Any] = {
                "extra_env": env,
                "before_agent_spawn": before,
                "on_agent_launch_recorded": recorded,
                "pause_requested_fn": pause_requested_fn,
            }
            if _launcher_supports_kwarg(launcher, "origin"):
                kwargs["origin"] = "generated"
            results = launcher(prompt, **kwargs)
            if isinstance(results, list):
                return results[0] if results else None
            return results

        ownership_delegated = True
        try:
            replay: ChopBatchReplayResult = replay_ordinary_chop_batch(
                routine,
                job,
                batch_id,
                observations=observations,
                observations_are_complete=True,
                dispatch_member=dispatch_member,
                pause_requested_fn=pause_requested_fn,
                ownership_acquired=True,
            )
        finally:
            # Take release duty back before the history merge and finish
            # notices: replay no longer retires a delegated batch, so the
            # outbox stays authoritative until the finish notice is delivered.
            ownership_delegated = False
        merge_resumed_launches_into_run(
            routine,
            job,
            batch_id,
            [
                *pending_resumed_launches,
                *backfill_launched_history_descriptors(
                    routine, job, batch_id, replay.already_launched
                ),
            ],
        )
        refreshed = chop_batch_store.load_chop_batch(routine, job, batch_id)
        summary = summarize_manifest(refreshed)
        cancelled = refreshed.get("status") == "cancelled"
        if episode_id is not None and batch_progress_count(refreshed) > baseline:
            emit_batch_notice(
                routine=routine,
                job=job,
                batch_id=batch_id,
                event="resumed",
                launched=summary["launched"],
                remaining=summary["remaining"],
                clan=clan,
                episode_id=episode_id,
            )
        if cancelled:
            emit_batch_notice(
                routine=routine,
                job=job,
                batch_id=batch_id,
                event="cancelled",
                launched=summary["launched"],
                remaining=summary["remaining"],
                clan=clan,
                reason="explicit clan kill",
            )
        return ChopBatchRecoveryResult(
            routine=routine,
            job=job,
            batch_id=batch_id,
            launched=tuple(replay.launched),
            already_launched=tuple(replay.already_launched),
            blocked=tuple(replay.blocked),
            paused=bool(replay.paused),
            kind="cancelled" if cancelled else "ordinary",
            reason="batch was explicitly cancelled" if cancelled else None,
        )
    except Exception as exc:
        return ChopBatchRecoveryResult(
            routine=routine,
            job=job,
            batch_id=batch_id,
            kind="blocked",
            reason=str(exc),
        )
    finally:
        if not ownership_delegated:
            chop_batch_store.release_and_retire_chop_batch(routine, job, batch_id)


def _launcher_supports_kwarg(function: Callable[..., Any], name: str) -> bool:
    try:
        signature = inspect.signature(function)
    except (TypeError, ValueError):
        return True
    parameters = signature.parameters.values()
    if any(parameter.kind is inspect.Parameter.VAR_KEYWORD for parameter in parameters):
        return True
    return name in signature.parameters


def _replay_env(
    routine: str, job: str, run_id: str, member: Mapping[str, Any], prompt: str
) -> dict[str, str]:
    from .chop_agents import build_chop_launch_env

    env = dict(member.get("env") or {})
    source_index = member.get("source_index")
    proposal_id = member.get("proposal_id")
    env.update(
        build_chop_launch_env(
            lumberjack_name=routine,
            chop_name=job,
            prompt=prompt or None,
            run_id=run_id,
            proposal_index=(
                source_index
                if isinstance(source_index, int) and not isinstance(source_index, bool)
                else None
            ),
            proposal_id=(
                proposal_id if isinstance(proposal_id, str) and proposal_id else None
            ),
        )
    )
    agent_name = str(member.get("agent_name") or "")
    if agent_name:
        env.setdefault("SASE_AGENT_PLANNED_NAME", agent_name)
    if str(member.get("launch_role") or "") in {"declare", "join"}:
        clan = member.get("clan")
        generation = member.get("clan_generation")
        if (
            isinstance(clan, str)
            and clan
            and isinstance(generation, str)
            and generation
        ):
            try:
                from sase.agent.clan_membership import (
                    CLAN_MEMBERSHIP_ENV,
                    ClanMembershipPlan,
                    encode_clan_membership_plan,
                )

                env[CLAN_MEMBERSHIP_ENV] = encode_clan_membership_plan(
                    ClanMembershipPlan(clan_name=clan, generation=generation)
                )
            except Exception:
                pass
    return env
