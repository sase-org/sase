"""Execution of preflighted multi-prompt agent launch segments."""

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from sase.agent.batch_predecessor import (
    SASE_AGENT_PREDECESSOR_CONTEXT_ENV,
    batch_predecessor_context,
    encode_batch_predecessor_context,
)
from sase.agent.clan_membership import CLAN_MEMBERSHIP_ENV, ClanMembershipPlan
from sase.agent.launch_executor_types import (
    LaunchNameReservationEvidence,
    LaunchSpawnRequest,
)
from sase.agent.launch_types import AgentLaunchResult
from sase.agent.multi_prompt_launch_plan import (
    assign_missing_slot_timestamps,
    empty_clan_prepass,
    future_agent_artifacts_dir,
    plan_segment_fanout,
    prepare_clan_launches,
)
from sase.agent.multi_prompt_references import (
    _GENERATED_AGENT_NAME_ENV,
    _PLANNED_AGENT_NAME_ENV,
    PlannedNameAllocator,
    extract_static_name_directive,
    has_bare_resume_reference,
    has_bare_wait_directive,
    rewrite_bare_resume_references,
    rewrite_bare_wait_directives,
)
from sase.agent.multi_prompt_vcs import resolve_segment_vcs_context
from sase.agent.multi_prompt_macros import (
    local_macros_for_segment,
    serialize_local_macros,
)
from sase.agent.output_variable_context import (
    SASE_AGENT_VAR_UPSTREAMS_ENV,
    build_agent_var_upstream_record,
    encode_agent_var_upstreams,
)
from sase.core.agent_launch_facade import LaunchTimestampBatchAllocator
from sase.core.agent_launch_wire import (
    BatchPredecessorContextWire,
    LaunchFanoutPlanWire,
)
from sase.history.multi_agent_prompt import (
    MULTI_AGENT_PROMPT_FILE_ENV,
    save_multi_agent_prompt_file,
)
from sase.macro.models import Macro


def spawn_segments_into(
    *,
    segments: list[str],
    local_macros: dict[str, Macro],
    cl_name: str,
    project_file: str,
    project_name: str,
    is_home_mode: bool,
    vcs_ref: tuple[str, str] | None,
    on_agent_spawned: Callable[[], None] | None,
    extra_env: dict[str, str] | None,
    segment_extra_env: Sequence[dict[str, str] | None] | None,
    segment_template_groups: Sequence[str | None] | None,
    segment_swarm_macros: Sequence[Sequence[str]] | None,
    preplanned_fanout_plans: Sequence[LaunchFanoutPlanWire | None] | None,
    allow_reserved_agent_session_separator_names: bool,
    default_bare_segments_to_home: bool,
    multi_agent_prompt_text: str | None,
    timestamp_allocator: LaunchTimestampBatchAllocator,
    results: list[AgentLaunchResult],
    wait_for_agent_naming: Callable[[str], str | None],
    segment_project_splits: Sequence[tuple[tuple[str, int], ...]] | None = None,
    name_reservation_evidence: Sequence[LaunchNameReservationEvidence | None]
    | None = None,
    on_agent_plan_prepared: Callable[[int, int, str, ClanMembershipPlan | None], None]
    | None = None,
    before_agent_spawn: Callable[
        [int, int, LaunchSpawnRequest, ClanMembershipPlan | None], None
    ]
    | None = None,
    on_agent_launch_recorded: Callable[[int, int, Any, ClanMembershipPlan | None], None]
    | None = None,
    pause_requested_fn: Callable[[], bool] | None = None,
    on_launch_paused: Callable[[], None] | None = None,
) -> bool:
    from sase.agent.launch_executor import (
        LaunchExecutionContext,
        LaunchExecutionRecord,
        execute_launch_plan,
    )
    from sase.agent.launch_timing import LaunchTimingRecorder
    from sase.artifacts import create_artifacts_directory
    from sase.project_aliases import canonicalize_project_aliases_in_prompt
    from sase.macro._parsing import normalize_default_vcs_workflow_segment
    from sase.macro.directives import has_deferred_start_directive

    timer = LaunchTimingRecorder(
        "agent_launch_multi_prompt",
        {
            "segment_count": len(segments),
            "project_name": project_name,
            "home_mode": is_home_mode,
        },
    )
    if segment_extra_env is not None and len(segment_extra_env) != len(segments):
        raise ValueError(
            "segment_extra_env must have one entry per multi-prompt segment"
        )
    if preplanned_fanout_plans is not None and len(preplanned_fanout_plans) != len(
        segments
    ):
        raise ValueError(
            "preplanned_fanout_plans must have one entry per multi-prompt segment"
        )
    if segment_template_groups is not None and len(segment_template_groups) != len(
        segments
    ):
        raise ValueError(
            "segment_template_groups must have one entry per multi-prompt segment"
        )
    if segment_swarm_macros is not None and len(segment_swarm_macros) != len(segments):
        raise ValueError(
            "segment_swarm_macros must have one entry per multi-prompt segment"
        )
    if segment_project_splits is not None and len(segment_project_splits) != len(
        segments
    ):
        raise ValueError(
            "segment_project_splits must have one entry per multi-prompt segment"
        )
    if name_reservation_evidence is not None and len(name_reservation_evidence) != len(
        segments
    ):
        raise ValueError(
            "name_reservation_evidence must have one entry per multi-prompt segment"
        )
    name_allocator = PlannedNameAllocator()
    if name_reservation_evidence is not None:
        name_allocator.track_planned_reservations(
            [evidence for evidence in name_reservation_evidence if evidence is not None]
        )
    clan_prepass = empty_clan_prepass()
    try:
        clan_prepass = prepare_clan_launches(
            segments=segments,
            local_macros=local_macros,
            cl_name=cl_name,
            project_file=project_file,
            project_name=project_name,
            is_home_mode=is_home_mode,
            vcs_ref=vcs_ref,
            segment_template_groups=segment_template_groups,
            segment_swarm_macros=segment_swarm_macros,
            preplanned_fanout_plans=preplanned_fanout_plans,
            default_bare_segments_to_home=default_bare_segments_to_home,
            timestamp_allocator=timestamp_allocator,
            name_allocator=name_allocator,
        )
        if _reservation_evidence_covers_segments(segments, name_reservation_evidence):
            from sase.agent.launch_validation import preflight_launch_name_requests

            preflight_launch_name_requests(
                segments,
                allow_reserved_agent_session_separator_names=(
                    allow_reserved_agent_session_separator_names
                ),
            )
        else:
            from sase.agent.launch_validation import validate_launch_name_requests

            validate_launch_name_requests(
                segments,
                allow_reserved_agent_session_separator_names=(
                    allow_reserved_agent_session_separator_names
                ),
            )
        if on_agent_plan_prepared is not None:
            for segment_index, fanout_plan in clan_prepass.plans_by_segment.items():
                membership = clan_prepass.membership_by_segment.get(segment_index)
                for slot in fanout_plan.slots:
                    slot_key = (segment_index, slot.slot_index)
                    planned_name = clan_prepass.planned_names_by_slot.get(slot_key)
                    if planned_name is None:
                        raise RuntimeError(
                            "clan preflight did not produce a concrete member name "
                            f"for segment {segment_index}, slot {slot.slot_index}"
                        )
                    on_agent_plan_prepared(
                        segment_index,
                        int(slot.slot_index),
                        planned_name,
                        membership,
                    )
    except Exception:
        clan_prepass.release_uncommitted_clan_reservations()
        name_allocator.release_uncommitted_template_reservations()
        raise
    paused = False
    previous_resume_name: str | None = None
    previous_wait_contexts: list[BatchPredecessorContextWire] = []
    split_group_contexts: dict[str, list[BatchPredecessorContextWire]] = {}
    prev_split_path: tuple[tuple[str, int], ...] = ()
    upstreams: list[dict[str, Any]] = []
    pending_agent_session_parents: list[Any] = []
    multi_agent_prompt_file: str | None = None
    for i, segment in enumerate(segments):
        segment = canonicalize_project_aliases_in_prompt(segment)
        segment_template_group = (
            None if segment_template_groups is None else segment_template_groups[i]
        )
        segment_env = (
            dict(segment_extra_env[i] or {}) if segment_extra_env is not None else {}
        )
        curr_split_path: tuple[tuple[str, int], ...] = (
            () if segment_project_splits is None else segment_project_splits[i]
        )
        inherited_predecessor_contexts = _effective_predecessor_contexts(
            previous_wait_contexts=previous_wait_contexts,
            split_group_contexts=split_group_contexts,
            prev_split_path=prev_split_path,
            curr_split_path=curr_split_path,
        )
        segment_swarm_names = (
            () if segment_swarm_macros is None else segment_swarm_macros[i]
        )
        upstreams_json = encode_agent_var_upstreams(upstreams) if upstreams else None
        if default_bare_segments_to_home:
            with timer.stage("prompt_normalize", segment_index=i):
                segment = normalize_default_vcs_workflow_segment(segment)
        with timer.stage("wait_resume_rewrite", segment_index=i):
            segment = name_allocator.rewrite_template_references(segment)
            segment_has_bare_wait = has_bare_wait_directive(segment)
            segment_has_bare_resume = has_bare_resume_reference(segment)
            if segment_has_bare_wait and inherited_predecessor_contexts:
                known_wait_names = [
                    ctx.name for ctx in inherited_predecessor_contexts if ctx.name
                ]
                if len(known_wait_names) == len(inherited_predecessor_contexts):
                    segment = rewrite_bare_wait_directives(segment, known_wait_names)
            if segment_has_bare_resume and previous_resume_name:
                segment = rewrite_bare_resume_references(segment, previous_resume_name)
        segment_explicit_name = extract_static_name_directive(segment)
        with timer.stage("prompt_parse", segment_index=i):
            has_wait = has_deferred_start_directive(segment)
            segment_local_macros = local_macros_for_segment(segment, local_macros)
        next_step_needs_wait_names = _segment_predecessors_needed_for_bare_wait(
            segments,
            i,
            segment_project_splits,
        )
        next_segment_needs_resume_name = i < len(
            segments
        ) - 1 and has_bare_resume_reference(segments[i + 1])

        # Check for launch fan-out directives (e.g.,
        # %{%m:opus | %m:sonnet}, %alt(a,b), or %{a | b}).
        # Try the raw segment first; if no match and the segment contains
        # macro references, expand them and re-check.
        preplanned_fanout_plan = (
            None if preplanned_fanout_plans is None else preplanned_fanout_plans[i]
        )
        with timer.stage("fanout_plan", segment_index=i, fanout_kind="prompt"):
            prepass_plan = clan_prepass.plans_by_segment.get(i)
            if prepass_plan is not None:
                plan = prepass_plan
                is_fanout = len(plan.slots) > 1
            else:
                plan, is_fanout = plan_segment_fanout(
                    segment,
                    segment_local_macros=segment_local_macros,
                    preplanned_fanout_plan=preplanned_fanout_plan,
                )
        plan = assign_missing_slot_timestamps(plan, timestamp_allocator)
        if (
            multi_agent_prompt_text is not None
            and multi_agent_prompt_file is None
            and plan.slots
        ):
            assert plan.slots[0].timestamp is not None
            multi_agent_prompt_file = save_multi_agent_prompt_file(
                multi_agent_prompt_text,
                cl_name=cl_name,
                timestamp=plan.slots[0].timestamp,
            )

        slot_contexts: dict[int, LaunchExecutionContext] = {}
        slot_artifacts_dirs: dict[int, Path] = {}
        slot_planned_env: dict[int, dict[str, str]] = {}
        slot_local_macros_files: dict[int, str | None] = {}
        planned_names: dict[int, str | None] = {}
        planned_env_names: dict[int, str | None] = {}
        for slot in plan.slots:
            key = (i, slot.slot_index)
            if key in clan_prepass.planned_names_by_slot:
                planned_names[slot.slot_index] = clan_prepass.planned_names_by_slot[key]
                planned_env_names[slot.slot_index] = (
                    clan_prepass.planned_env_names_by_slot[key]
                )
        explicit_templates: dict[int, str | None] = {}
        try:
            for slot in plan.slots:
                j = slot.slot_index
                sub_prompt = slot.prompt
                assert slot.timestamp is not None
                with timer.stage("vcs_resolution", segment_index=i, slot_index=j):
                    segment_ctx = clan_prepass.contexts_by_slot.get((i, j))
                    if segment_ctx is None:
                        segment_ctx = resolve_segment_vcs_context(
                            prompt=sub_prompt,
                            fallback_cl_name=cl_name,
                            fallback_project_file=project_file,
                            fallback_project_name=project_name,
                            fallback_is_home_mode=is_home_mode,
                            fallback_vcs_ref=vcs_ref,
                            has_wait=has_wait,
                        )
                    slot_contexts[j] = LaunchExecutionContext(
                        cl_name=segment_ctx.cl_name,
                        project_file=segment_ctx.project_file,
                        update_target=segment_ctx.update_target,
                        project_name=segment_ctx.project_name,
                        history_sort_key=segment_ctx.history_sort_key,
                        is_home_mode=segment_ctx.is_home_mode,
                        vcs_ref=segment_ctx.vcs_ref,
                        deferred_workspace=has_wait,
                        workspace_num=segment_ctx.workspace_num,
                        workspace_dir=segment_ctx.workspace_dir,
                        use_preallocated_workspace=False,
                    )
                    slot_artifacts_dirs[j] = future_agent_artifacts_dir(
                        project_name=segment_ctx.project_name,
                        timestamp=slot.timestamp,
                    )

                # Each sub-prompt gets its own copy of the local macros file
                # (the agent runner deletes it after reading).
                with timer.stage(
                    "local_macros_serialize", segment_index=i, slot_index=j
                ):
                    slot_local_macros_files[j] = (
                        serialize_local_macros(segment_local_macros)
                        if segment_local_macros
                        else None
                    )

                explicit_templates[j] = extract_static_name_directive(sub_prompt)

            from sase.agent.names import is_agent_name_template

            grouped_template_slots: list[tuple[int, str]] = []
            if is_fanout and len(plan.slots) > 1:
                for slot in plan.slots:
                    template = explicit_templates.get(slot.slot_index)
                    if template and is_agent_name_template(template):
                        grouped_template_slots.append((slot.slot_index, template))

            if len(grouped_template_slots) > 1:
                with timer.stage("name_plan", segment_index=i, slot_index=-1):
                    template_names = [
                        template for _, template in grouped_template_slots
                    ]
                    artifacts_dirs = [
                        slot_artifacts_dirs[slot_index]
                        for slot_index, _ in grouped_template_slots
                    ]
                    grouped_names = name_allocator.planned_names_for_template_group(
                        template_names,
                        artifacts_dirs=artifacts_dirs,
                        template_group=segment_template_group or f"fanout:{i}",
                    )
                for (slot_index, _), planned_name in zip(
                    grouped_template_slots,
                    grouped_names,
                    strict=True,
                ):
                    planned_names[slot_index] = planned_name
                    planned_env_names[slot_index] = planned_name

            for slot in plan.slots:
                j = slot.slot_index
                if j not in planned_names:
                    sub_prompt = slot.prompt
                    with timer.stage("name_plan", segment_index=i, slot_index=j):
                        slot_planned_name, slot_planned_env_name = (
                            name_allocator.planned_name_for_prompt(
                                sub_prompt,
                                artifacts_dir=slot_artifacts_dirs[j],
                                template_group=segment_template_group,
                            )
                        )
                    planned_names[j] = slot_planned_name
                    planned_env_names[j] = slot_planned_env_name

                # Inject SASE_AGENT_PLANNED_NAME whenever a planned name is
                # known so the launch result carries it synchronously and
                # template-originated names can use the parent allocation.
                slot_planned_name = planned_names[j]
                slot_planned_env_name = planned_env_names.get(j)
                env_name_to_inject = (
                    slot_planned_env_name
                    if slot_planned_env_name is not None
                    else slot_planned_name
                )
                slot_env = dict(segment_env)
                if inherited_predecessor_contexts:
                    slot_env[SASE_AGENT_PREDECESSOR_CONTEXT_ENV] = (
                        encode_batch_predecessor_context(inherited_predecessor_contexts)
                    )
                if upstreams_json is not None:
                    slot_env[SASE_AGENT_VAR_UPSTREAMS_ENV] = upstreams_json
                if env_name_to_inject is not None:
                    slot_env[_PLANNED_AGENT_NAME_ENV] = env_name_to_inject
                if slot.name_generated:
                    slot_env[_GENERATED_AGENT_NAME_ENV] = "1"
                if multi_agent_prompt_file is not None:
                    slot_env[MULTI_AGENT_PROMPT_FILE_ENV] = multi_agent_prompt_file
                if segment_swarm_names:
                    from sase.macro.used_macros import launch_swarm_env_entries

                    slot_env.update(launch_swarm_env_entries(segment_swarm_names))
                clan_payload = clan_prepass.membership_env_by_segment.get(i)
                if clan_payload is not None:
                    slot_env[CLAN_MEMBERSHIP_ENV] = clan_payload
                slot_planned_env[j] = slot_env

            with timer.stage(
                "execute_launch_plan",
                segment_index=i,
                slot_count=len(plan.slots),
            ):

                def _slot_context(
                    slot: object,
                    _context: LaunchExecutionContext,
                    contexts: dict[int, LaunchExecutionContext] = slot_contexts,
                ) -> LaunchExecutionContext:
                    return contexts[slot.slot_index]  # type: ignore[attr-defined]

                def _slot_extra_env(
                    slot: object,
                    env_by_slot: dict[int, dict[str, str]] = slot_planned_env,
                ) -> dict[str, str]:
                    return env_by_slot[slot.slot_index]  # type: ignore[attr-defined]

                def _slot_local_macros_file(
                    slot: object,
                    files_by_slot: dict[int, str | None] = slot_local_macros_files,
                ) -> str | None:
                    return files_by_slot[slot.slot_index]  # type: ignore[attr-defined]

                def _slot_name_reservation(
                    slot: object,
                    evidence: LaunchNameReservationEvidence | None = (
                        None
                        if name_reservation_evidence is None
                        else name_reservation_evidence[i]
                    ),
                ) -> LaunchNameReservationEvidence | None:
                    if getattr(slot, "slot_index", None) != 0:
                        return None
                    return evidence

                def _on_slot_executed(
                    record: LaunchExecutionRecord,
                    planned_names_by_slot: dict[int, str | None] = planned_names,
                    artifact_dirs_by_slot: dict[int, Path] = slot_artifacts_dirs,
                    segment_index: int = i,
                ) -> None:
                    slot_index = record.slot.slot_index
                    name_allocator.mark_template_reservation_committed(
                        planned_names_by_slot.get(slot_index),
                        artifact_dirs_by_slot.get(slot_index),
                    )
                    membership = clan_prepass.membership_by_segment.get(segment_index)
                    if membership is not None:
                        from sase.agent.names import claim_registered_clan_name

                        claim_registered_clan_name(
                            membership.clan_name,
                            membership.generation,
                            artifact_dirs_by_slot[slot_index],
                        )
                    if on_agent_launch_recorded is not None:
                        on_agent_launch_recorded(
                            segment_index,
                            slot_index,
                            record,
                            membership,
                        )
                    if on_agent_spawned is not None:
                        on_agent_spawned()

                def _before_spawn(
                    slot: Any,
                    request: LaunchSpawnRequest,
                    segment_index: int = i,
                ) -> None:
                    if before_agent_spawn is not None:
                        before_agent_spawn(
                            segment_index,
                            int(slot.slot_index),
                            request,
                            clan_prepass.membership_by_segment.get(segment_index),
                        )

                execution = execute_launch_plan(
                    plan,
                    slot_contexts[0],
                    slot_context=_slot_context,
                    slot_extra_env=_slot_extra_env,
                    slot_local_macros_file=_slot_local_macros_file,
                    slot_name_reservation=_slot_name_reservation,
                    extra_env=extra_env,
                    timestamp_allocator=timestamp_allocator,
                    on_slot_executed=_on_slot_executed,
                    before_spawn=(
                        _before_spawn if before_agent_spawn is not None else None
                    ),
                    stop_requested=pause_requested_fn,
                    allow_reserved_agent_session_separator_names=(
                        allow_reserved_agent_session_separator_names
                    ),
                    pending_agent_session_parents=pending_agent_session_parents,
                )
        except Exception:
            clan_prepass.release_uncommitted_clan_reservations()
            name_allocator.release_uncommitted_template_reservations()
            raise

        results.extend(execution.results)
        for record in execution.records:
            record_planned_name = planned_names.get(record.slot.slot_index)
            explicit_template = explicit_templates.get(record.slot.slot_index)
            if (
                record_planned_name is None
                or explicit_template is None
                or segment_explicit_name is None
            ):
                continue
            from sase.agent.names import is_agent_name_template

            upstreams.append(
                build_agent_var_upstream_record(
                    agent_name=record_planned_name,
                    agent_name_template=(
                        explicit_template
                        if is_agent_name_template(explicit_template)
                        else None
                    ),
                    project_name=record.request.project_name,
                    workflow_timestamp=record.request.timestamp,
                )
            )
        if not execution.records:
            if getattr(execution, "paused", False):
                paused = True
                break
            continue
        step_contexts: list[BatchPredecessorContextWire] = []
        last_record_index = len(execution.records) - 1
        for record_index, record in enumerate(execution.records):
            rec_timestamp = record.request.timestamp
            rec_project_name = record.request.project_name
            rec_artifacts_dir = slot_artifacts_dirs[record.slot.slot_index]
            rec_name = planned_names.get(record.slot.slot_index)
            is_last_record = record_index == last_record_index
            # Fall back to the legacy naming poll only when a later bare %wait
            # needs this predecessor's name (or a bare #fork needs the last
            # predecessor's name) and it could not be planned.
            if rec_name is None and (
                next_step_needs_wait_names
                or (next_segment_needs_resume_name and is_last_record)
            ):
                assert rec_timestamp is not None
                assert rec_project_name is not None
                artifacts_dir = create_artifacts_directory(
                    "ace-run",
                    project_name=rec_project_name,
                    timestamp=rec_timestamp,
                )
                # The artifacts dir is already created by the runner; we just
                # need the path to poll agent_meta.json.
                with timer.stage("multi_prompt_naming_wait", segment_index=i):
                    agent_name = wait_for_agent_naming(artifacts_dir)
                if agent_name:
                    rec_name = agent_name
                    print(f"  Agent {i + 1}/{len(segments)} named '{agent_name}'")
                else:
                    print(
                        f"  Agent {i + 1}/{len(segments)} naming timed out, continuing"
                    )
            step_contexts.append(
                batch_predecessor_context(
                    project_name=rec_project_name,
                    timestamp=rec_timestamp,
                    artifact_dir=str(rec_artifacts_dir),
                    name=rec_name,
                )
            )
        previous_resume_name = step_contexts[-1].name
        previous_wait_contexts = step_contexts
        for group_id, _branch in curr_split_path:
            split_group_contexts.setdefault(group_id, []).extend(step_contexts)
        prev_split_path = curr_split_path
        if getattr(execution, "paused", False):
            paused = True
            break
    if paused and on_launch_paused is not None:
        on_launch_paused()
    timer.finish(outcome="paused" if paused else "ok", launched=len(results))
    return paused


def _effective_predecessor_contexts(
    *,
    previous_wait_contexts: Sequence[BatchPredecessorContextWire],
    split_group_contexts: dict[str, list[BatchPredecessorContextWire]],
    prev_split_path: tuple[tuple[str, int], ...],
    curr_split_path: tuple[tuple[str, int], ...],
) -> list[BatchPredecessorContextWire]:
    if prev_split_path == curr_split_path:
        return list(previous_wait_contexts)
    common = 0
    while (
        common < len(prev_split_path)
        and common < len(curr_split_path)
        and prev_split_path[common] == curr_split_path[common]
    ):
        common += 1
    if common < len(prev_split_path):
        exited_group = prev_split_path[common][0]
        if common < len(curr_split_path) and curr_split_path[common][0] == exited_group:
            # Entering a sibling project branch of the same split: never bind to
            # an earlier project's agents.
            return []
        return list(split_group_contexts.get(exited_group, ()))
    return list(previous_wait_contexts)


def _segment_predecessors_needed_for_bare_wait(
    segments: Sequence[str],
    index: int,
    segment_project_splits: Sequence[tuple[tuple[str, int], ...]] | None,
) -> bool:
    curr_path: tuple[tuple[str, int], ...] = (
        () if segment_project_splits is None else segment_project_splits[index]
    )
    if index + 1 < len(segments):
        next_path: tuple[tuple[str, int], ...] = (
            () if segment_project_splits is None else segment_project_splits[index + 1]
        )
        if next_path == curr_path and has_bare_wait_directive(segments[index + 1]):
            return True
    if not curr_path or segment_project_splits is None:
        return False
    for group_id, _branch in curr_path:
        for future_index in range(index + 1, len(segments)):
            future_groups = {gid for gid, _ in segment_project_splits[future_index]}
            if group_id not in future_groups:
                if has_bare_wait_directive(segments[future_index]):
                    return True
                break
    return False


def _reservation_evidence_covers_segments(
    segments: Sequence[str],
    evidence: Sequence[LaunchNameReservationEvidence | None] | None,
) -> bool:
    if evidence is None or len(evidence) != len(segments):
        return False

    from sase.agent.multi_prompt_references import extract_static_name_directive
    from sase.core.agent_identity_facade import (
        AgentIdentitySnapshot,
        normalize_owned_agent_name,
    )

    identity = AgentIdentitySnapshot.current()
    for segment, item in zip(segments, evidence, strict=True):
        if item is None:
            return False
        explicit_name = extract_static_name_directive(segment)
        if explicit_name is None:
            return False
        if normalize_owned_agent_name(explicit_name, identity) != (
            normalize_owned_agent_name(item.agent_name, identity)
        ):
            return False
    return True
