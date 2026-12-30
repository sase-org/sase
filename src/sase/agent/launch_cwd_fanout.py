"""Fan-out branches for CWD-based agent launches.

Covers the three ways one submitted prompt becomes several agents: explicit
``---`` multi-prompt segments, ``%r:N`` repeat fan-out, and ``%{a | b}``
alt-split variants. Each helper either launches its slots or returns
``None`` when its fan-out does not apply.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING

from sase.agent.launch_cwd_common import (
    LaunchHistoryRecorder,
    internal_agent_name_bypass_for_launch,
)
from sase.agent.launch_types import AgentLaunchResult

if TYPE_CHECKING:
    from sase.macro.models import Macro


def launch_multi_prompt_branch(
    segments: Sequence[str],
    local_macros: dict[str, Macro],
    *,
    project_file: str,
    project_name: str,
    is_home_mode: bool,
    extra_env: dict[str, str] | None,
    segment_extra_env: Sequence[dict[str, str] | None] | None,
    segment_template_groups: Sequence[str | None],
    segment_swarm_macros: Sequence[tuple[str, ...]],
    submitted_query: str,
    recorder: LaunchHistoryRecorder,
    segment_project_splits: Sequence[tuple[tuple[str, int], ...]] | None = None,
    before_agent_spawn: Callable[[int, int, object, object | None], None] | None = None,
    on_agent_launch_recorded: Callable[[int, int, object, object | None], None]
    | None = None,
    pause_requested_fn: Callable[[], bool] | None = None,
    on_launch_paused: Callable[[], None] | None = None,
    on_agent_plan_prepared: Callable[[int, int, str, object | None], None]
    | None = None,
) -> list[AgentLaunchResult]:
    """Launch one agent per ``---`` segment."""
    from sase.agent.launch_projects import (
        enable_known_project_vcs_refs_for_launch_prompt,
    )
    from sase.macro._parsing import normalize_default_vcs_workflow_segment

    normalized_segments = [
        normalize_default_vcs_workflow_segment(segment) for segment in segments
    ]
    normalized_query = "\n---\n".join(normalized_segments)
    enable_known_project_vcs_refs_for_launch_prompt(normalized_query)

    # Determine cl_name from VCS refs (lightweight pattern check).
    from sase.macro._parsing_vcs_refs import live_ref_match
    from sase.workspace_provider import get_ref_patterns

    mp_cl_name = project_name
    mp_vcs_ref: tuple[str, str] | None = None
    for wf_name, pattern in get_ref_patterns().items():
        match = live_ref_match(pattern, normalized_query)
        if match is not None:
            ref_value = match.group(1) or match.group(2)
            if ref_value:
                mp_cl_name = ref_value
                mp_vcs_ref = (wf_name, ref_value)
                break

    try:
        from sase.agent.launch_validation import (
            AgentNameLaunchCollisionError,
            AgentNameReuseConfirmationRequiredError,
            AgentNameSyntaxError,
            validate_launch_name_requests,
        )

        validate_launch_name_requests(
            normalized_segments,
            allow_reserved_agent_session_separator_names=internal_agent_name_bypass_for_launch(
                extra_env,
                segment_extra_env,
            ),
        )
    except (
        AgentNameLaunchCollisionError,
        AgentNameReuseConfirmationRequiredError,
        AgentNameSyntaxError,
    ):
        recorder.record_failed()
        raise

    # The recorder holds the submitted invocation (not the expanded slots),
    # so a swarm records its trigger once; a user-authored `---`
    # multi-prompt still gains its own segment rows from the recorded text.
    recorder.record_submitted()
    try:
        from sase.agent.multi_prompt_launcher import launch_multi_prompt_agents

        results = launch_multi_prompt_agents(
            segments=normalized_segments,
            local_macros=local_macros,
            cl_name=mp_cl_name,
            project_file=project_file,
            project_name=project_name,
            is_home_mode=is_home_mode,
            vcs_ref=mp_vcs_ref,
            extra_env=extra_env,
            segment_extra_env=segment_extra_env,
            segment_template_groups=segment_template_groups,
            segment_swarm_macros=segment_swarm_macros,
            segment_project_splits=segment_project_splits,
            allow_reserved_agent_session_separator_names=internal_agent_name_bypass_for_launch(
                extra_env,
                segment_extra_env,
            ),
            default_bare_segments_to_home=True,
            multi_agent_prompt_text=submitted_query,
            before_agent_spawn=before_agent_spawn,
            on_agent_launch_recorded=on_agent_launch_recorded,
            pause_requested_fn=pause_requested_fn,
            on_launch_paused=on_launch_paused,
            on_agent_plan_prepared=on_agent_plan_prepared,
        )
    except Exception:
        recorder.record_failed()
        raise
    return results


def launch_repeat_branch_if_applicable(
    query: str,
    *,
    extra_env: dict[str, str] | None,
    recursive_launch: Callable[..., list[AgentLaunchResult]],
    recorder: LaunchHistoryRecorder,
) -> list[AgentLaunchResult] | None:
    """Spawn N independent agents when ``%r:N`` is present, else ``None``.

    A prompt that starts by picking several projects gets one chain per
    project, so each round waits only for the previous round of its own.
    """
    from sase.agent.project_axis import split_unit_by_project
    from sase.agent.repeat_launcher import (
        REPEAT_ITERATION_ENV,
        REPEAT_NAME_ENV,
        REPEAT_PREV_NAME_ENV,
        REPEAT_TOTAL_ENV,
        RepeatAgentSpec,
        extract_repeat_and_name,
        spawn_repeat_batch,
    )
    from sase.core.agent_launch_facade import reserve_launch_timestamp_batch

    repeat_count, _, _ = extract_repeat_and_name(query)
    if repeat_count is None or repeat_count <= 1:
        return None
    slot_results: list[AgentLaunchResult] = []
    try:
        chains = split_unit_by_project(query)
        repeat_timestamps = reserve_launch_timestamp_batch(repeat_count * len(chains))
        repeat_specs: list[RepeatAgentSpec] = []

        for index, chain in enumerate(chains):
            first_slot = index * repeat_count
            spawn_repeat_batch(
                chain,
                base_spawn_fn=repeat_specs.append,
                timestamps=repeat_timestamps[first_slot : first_slot + repeat_count],
                taken_names=[spec.name for spec in repeat_specs],
            )

        from sase.agent.launch_validation import validate_launch_name_requests

        validate_launch_name_requests(
            [spec.prompt for spec in repeat_specs],
            allow_reserved_agent_session_separator_names=internal_agent_name_bypass_for_launch(
                extra_env,
            ),
        )

        # The parent records once after validation; slots recurse as
        # generated, so `%id:<base>.k` / `%wait:` rows are never written.
        recorder.record_submitted()

        def _spawn_repeat_slot(spec: RepeatAgentSpec) -> None:
            assert spec.timestamp is not None
            slot_env = {
                REPEAT_NAME_ENV: spec.name,
                REPEAT_ITERATION_ENV: str(spec.iteration),
                REPEAT_TOTAL_ENV: str(spec.total),
            }
            if spec.prev_name is not None:
                slot_env[REPEAT_PREV_NAME_ENV] = spec.prev_name
            if extra_env:
                slot_env.update(extra_env)
            slot_results.extend(
                recursive_launch(
                    spec.prompt,
                    extra_env=slot_env,
                    timestamp=spec.timestamp,
                    origin="generated",
                )
            )

        for spec in repeat_specs:
            _spawn_repeat_slot(spec)
    except Exception:
        recorder.record_failed()
        raise
    return slot_results


def launch_alt_branch_if_applicable(
    query: str,
    *,
    local_macros: dict[str, Macro],
    project_file: str,
    project_name: str,
    is_home_mode: bool,
    extra_env: dict[str, str] | None,
    recorder: LaunchHistoryRecorder,
) -> list[AgentLaunchResult] | None:
    """Launch one agent per ``%{a | b}`` alt-split slot, else ``None``."""
    from sase.macro.directives import plan_prompt_fanout_variants
    from sase.project_tags import (
        reject_inline_macro_project_tag_clusters,
        rewrite_project_tag_clusters_for_launch,
    )

    query = rewrite_project_tag_clusters_for_launch(query)
    reject_inline_macro_project_tag_clusters(query, extra_macros=local_macros)

    alt_plan = plan_prompt_fanout_variants(query)
    if alt_plan is None and "#" in query:
        from sase.macro.processor import (
            LAUNCH_DEFERRED_MACRO_NAMES,
            process_macro_references,
            prompt_may_reference_macro,
        )

        if prompt_may_reference_macro(query):
            expanded = process_macro_references(
                query,
                defer_macro_names=LAUNCH_DEFERRED_MACRO_NAMES,
            )
            alt_plan = plan_prompt_fanout_variants(expanded)
    if alt_plan is None:
        return None

    from sase.agent.launch_projects import (
        enable_known_project_vcs_refs_for_launch_prompt,
    )
    from sase.macro._parsing_vcs_refs import live_ref_match
    from sase.workspace_provider import get_ref_patterns

    enable_known_project_vcs_refs_for_launch_prompt(
        "\n---\n".join(slot.prompt for slot in alt_plan.slots)
    )
    alt_cl_name = project_name
    alt_vcs_ref: tuple[str, str] | None = None
    for wf_name, pattern in get_ref_patterns().items():
        match = live_ref_match(pattern, query)
        if match is not None:
            ref_value = match.group(1) or match.group(2)
            if ref_value:
                alt_cl_name = ref_value
                alt_vcs_ref = (wf_name, ref_value)
                break

    try:
        from sase.agent.launch_validation import validate_launch_name_requests

        validate_launch_name_requests(
            [slot.prompt for slot in alt_plan.slots],
            allow_reserved_agent_session_separator_names=internal_agent_name_bypass_for_launch(
                extra_env,
            ),
        )
    except RuntimeError:
        recorder.record_failed()
        raise

    recorder.record_submitted()
    try:
        from sase.agent.multi_prompt_launcher import launch_multi_prompt_agents

        results = launch_multi_prompt_agents(
            segments=[query],
            local_macros=local_macros,
            cl_name=alt_cl_name,
            project_file=project_file,
            project_name=project_name,
            is_home_mode=is_home_mode,
            vcs_ref=alt_vcs_ref,
            extra_env=extra_env,
            preplanned_fanout_plans=[alt_plan],
            allow_reserved_agent_session_separator_names=internal_agent_name_bypass_for_launch(
                extra_env
            ),
            default_bare_segments_to_home=True,
        )
    except Exception:
        recorder.record_failed()
        raise
    return results
