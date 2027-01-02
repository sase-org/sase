"""Deduplication logic for loaded agents.

Handles merging duplicate agents that appear from multiple sources
(RUNNING field, Patch fields, workflow_state.json, done.json).
"""

from ._timestamps import (
    extract_timestamp_from_workflow,
    extract_timestamp_str_from_suffix,
    normalize_to_14_digit,
)
from .agent import Agent, AgentType
from .agent_status import HIJACK_SETTLED_STATUSES
from .stopped_turn import merge_own_stop

# Workflow name prefixes for axe-spawned agents (normalized: dashes → underscores)
_AXE_WORKFLOW_PREFIXES = ["axe(mentor)", "axe(fix_hook)", "axe(crs)", "mentor("]

# Done.json workflow names/prefixes for axe-spawned agents (normalized)
_DONE_AXE_WORKFLOWS = {"fix_hook", "crs", "summarize_hook"}
_DONE_AXE_PREFIXES = ["mentor_"]

# Plain workflow names from workflow_state.json / done.json for axe-spawned agents
_PLAIN_AXE_WORKFLOWS = {"fix_hook", "crs", "mentor", "summarize_hook"}
_PLAIN_AXE_PREFIXES = ("mentor_",)

_CLAIM_TERMINAL_STATUSES = (
    frozenset({"DONE", "FAILED", "FAILED (RETRIED)", "STOPPED"})
    | HIJACK_SETTLED_STATUSES
)


def _is_workspace_claim_workflow(workflow: str | None) -> bool:
    """Return whether *workflow* is a registered workspace-provider claim."""
    if not workflow:
        return False

    from sase.workspace_provider import get_workflow_names

    return any(workflow.startswith(f"{name}-") for name in get_workflow_names())


def _is_monitor_claim_workflow(workflow: str | None) -> bool:
    """Return whether *workflow* is a monitor's workspace-claim label."""
    if not workflow:
        return False

    from sase.monitor.claims import MONITOR_WORKSPACE_CLAIM_WORKFLOW

    return workflow == MONITOR_WORKSPACE_CLAIM_WORKFLOW


def _have_distinct_artifact_suffixes(first: Agent, second: Agent) -> bool:
    """Return whether both rows identify present, different artifact suffixes."""
    return bool(
        first.raw_suffix and second.raw_suffix and first.raw_suffix != second.raw_suffix
    )


def _merge_agent_fields(target: Agent, source: Agent) -> None:
    """Merge non-None fields from source agent into target agent.

    Only copies fields that are None/empty on the target but set on the source.
    This preserves metadata (workspace_num, model, etc.) from VCS workspace
    agents that are being removed as duplicates.

    Claim-projection provenance (``from_running_claim``) is never copied here:
    a WORKFLOW survivor is artifact-backed and keeps ``False`` (callers enforce
    this explicitly), while a RUNNING survivor keeps its own flag so a claim
    projection merged with Patch metadata stays a projection.
    """
    if target.workspace_num is None and source.workspace_num is not None:
        target.workspace_num = source.workspace_num
    if source.runner_is_live:
        target.runner_is_live = True
    if target.model is None and source.model is not None:
        target.model = source.model
    if target.llm_provider is None and source.llm_provider is not None:
        target.llm_provider = source.llm_provider
    if target.vcs_provider is None and source.vcs_provider is not None:
        target.vcs_provider = source.vcs_provider
    if target.agent_name is None and source.agent_name is not None:
        target.agent_name = source.agent_name
    if target.parent_timestamp is None and source.parent_timestamp is not None:
        target.parent_timestamp = source.parent_timestamp
    if target.agent_session is None and source.agent_session is not None:
        target.agent_session = source.agent_session
    if target.runner_claim_owner_key is None:
        target.runner_claim_owner_key = source.runner_claim_owner_key
    if target.agent_session_role is None and source.agent_session_role is not None:
        target.agent_session_role = source.agent_session_role
    if target.role_suffix is None and source.role_suffix is not None:
        target.role_suffix = source.role_suffix
    if not target.plan_chain_root and source.plan_chain_root:
        target.plan_chain_root = True
    if target.agent_clan is None and source.agent_clan is not None:
        target.agent_clan = source.agent_clan
    if (
        target.agent_clan_generation is None
        and source.agent_clan_generation is not None
    ):
        target.agent_clan_generation = source.agent_clan_generation
    if target.clan_tribe is None and source.clan_tribe is not None:
        target.clan_tribe = source.clan_tribe
    if target.clan_summary is None and source.clan_summary is not None:
        target.clan_summary = source.clan_summary
    if target.clan_context is None and source.clan_context is not None:
        target.clan_context = source.clan_context
    if target.tribe is None and source.tribe is not None:
        target.tribe = source.tribe
    if target.bug is None and source.bug is not None:
        target.bug = source.bug
    if target.cl_num is None and source.cl_num is not None:
        target.cl_num = source.cl_num
    if target.diff_path is None and source.diff_path is not None:
        target.diff_path = source.diff_path
    if not target.extra_files and source.extra_files:
        target.extra_files = source.extra_files
    if not target.instruction_bundle_files and source.instruction_bundle_files:
        target.instruction_bundle_files = source.instruction_bundle_files
    if target.artifacts_dir is None and source.artifacts_dir is not None:
        target.artifacts_dir = source.artifacts_dir
    if not target.waiting_for and source.waiting_for:
        target.waiting_for = source.waiting_for
    if not target.waiting_for_beads and source.waiting_for_beads:
        target.waiting_for_beads = source.waiting_for_beads
    if not target.waiting_for_hoods and source.waiting_for_hoods:
        target.waiting_for_hoods = source.waiting_for_hoods
    if not target.wait_for_epics_of and source.wait_for_epics_of:
        target.wait_for_epics_of = source.wait_for_epics_of
    if not target.wait_epic_follows and source.wait_epic_follows:
        target.wait_epic_follows = source.wait_epic_follows
    if not target.wait_turn_bindings and source.wait_turn_bindings:
        target.wait_turn_bindings = source.wait_turn_bindings
    if not target.wait_identity_targets and source.wait_identity_targets:
        target.wait_identity_targets = source.wait_identity_targets
    if target.bare_wait is None and source.bare_wait is not None:
        target.bare_wait = source.bare_wait
    if target.queue_capacity is None and target.queue_capacity_multiplier is None:
        if source.queue_capacity is not None or source.wait_runners is not None:
            target.set_queue_capacity(
                source.queue_capacity
                if source.queue_capacity is not None
                else source.wait_runners,
                explicit=source.queue_capacity_explicit or source.wait_runners_explicit,
                role=source.queue_capacity_role,
                urgency_level=source.queue_capacity_urgency,
                bounded=source.queue_capacity_bounded,
            )
        elif source.queue_capacity_multiplier is not None:
            target.set_queue_capacity(
                None,
                explicit=source.queue_capacity_explicit or source.wait_runners_explicit,
                multiplier=source.queue_capacity_multiplier,
                role=source.queue_capacity_role,
                urgency_level=source.queue_capacity_urgency,
                bounded=source.queue_capacity_bounded,
            )
    if target.wait_priority is None and source.wait_priority is not None:
        target.wait_priority = source.wait_priority
        target.wait_priority_explicit = source.wait_priority_explicit
        target.wait_priority_urgency = source.wait_priority_urgency
    if target.queue_weight is None and source.queue_weight is not None:
        target.queue_weight = source.queue_weight
        target.queue_weight_explicit = source.queue_weight_explicit
    target.agent_role = target.agent_role or source.agent_role
    target.role_grant = target.role_grant or source.role_grant
    target.queue_roles = target.queue_roles or source.queue_roles
    if target.urgency_level is None:
        target.urgency_level = source.urgency_level
        target.urgency_source = source.urgency_source
    if not target.queue_weight_invalid and source.queue_weight_invalid:
        target.queue_weight_invalid = True
        target.queue_weight_error = source.queue_weight_error
    if target.slot_requested_at is None and source.slot_requested_at is not None:
        target.slot_requested_at = source.slot_requested_at
    if target.approve is False and source.approve is True:
        target.approve = source.approve
    if target.start_time is None and source.start_time is not None:
        target.start_time = source.start_time
    if target.raw_suffix is None and source.raw_suffix is not None:
        target.raw_suffix = source.raw_suffix
    if target.retried_as_timestamp is None and source.retried_as_timestamp is not None:
        target.retried_as_timestamp = source.retried_as_timestamp
    if target.retry_of_timestamp is None and source.retry_of_timestamp is not None:
        target.retry_of_timestamp = source.retry_of_timestamp
    if (
        target.retry_chain_root_timestamp is None
        and source.retry_chain_root_timestamp is not None
    ):
        target.retry_chain_root_timestamp = source.retry_chain_root_timestamp
    if target.retry_attempt == 0 and source.retry_attempt > 0:
        target.retry_attempt = source.retry_attempt
    if not target.retry_terminal and source.retry_terminal:
        target.retry_terminal = True
    if target.retry_error_category is None and source.retry_error_category is not None:
        target.retry_error_category = source.retry_error_category
    # Patch-sourced fields (mentor, hook, CRS metadata)
    if target.mentor_profile is None and source.mentor_profile is not None:
        target.mentor_profile = source.mentor_profile
    if target.mentor_name is None and source.mentor_name is not None:
        target.mentor_name = source.mentor_name
    if target.hook_command is None and source.hook_command is not None:
        target.hook_command = source.hook_command
    if target.reviewer is None and source.reviewer is not None:
        target.reviewer = source.reviewer
    if target.stitch_id is None and source.stitch_id is not None:
        target.stitch_id = source.stitch_id
    if target.finalizer_status is None and source.finalizer_status is not None:
        target.finalizer_status = source.finalizer_status
    # The done marker owns the whole settlement, including when a stale
    # workflow row is the survivor of a PID or timestamp merge.
    if source.status in HIJACK_SETTLED_STATUSES:
        target.status = source.status
        target.status_bucket = source.status_bucket
        target.hijack_id = source.hijack_id
        target.hijack_expired = source.hijack_expired
        target.paused_for_reboot = source.paused_for_reboot
    if target.status in HIJACK_SETTLED_STATUSES:
        target.error_message = None
        target.error_traceback = None
        target.runner_is_live = False
    merge_own_stop(target, source)


def dedup_axe_spawned_agents(agents: list[Agent]) -> list[Agent]:
    """Deduplicate axe-spawned agents by timestamp.

    Axe agents appear in both RUNNING field (as RUNNING type with axe(...) workflow)
    and Patch fields (also RUNNING type, with _from_patch=True).
    Prefer the RUNNING field entry and merge type-specific metadata from Patch.
    """
    # Build index of RUNNING agents with axe(...) workflows by (cl_name, timestamp)
    running_axe_agents_by_key: dict[tuple[str, str], Agent] = {}
    for agent in agents:
        if agent.agent_type == AgentType.RUNNING:
            workflow = agent.workflow or ""
            norm_workflow = workflow.replace("-", "_")
            if any(norm_workflow.startswith(p) for p in _AXE_WORKFLOW_PREFIXES):
                ts = extract_timestamp_from_workflow(workflow)
                # Fallback: mentor( workflows don't embed timestamps in
                # their name — use raw_suffix (14-digit) converted to 13-char
                if not ts and agent.raw_suffix:
                    ts_14 = agent.raw_suffix
                    if len(ts_14) == 14 and ts_14.isdigit():
                        ts = ts_14[2:8] + "_" + ts_14[8:]
                if ts:
                    key = (agent.cl_name, ts)
                    running_axe_agents_by_key[key] = agent

    # Also index done.json RUNNING agents by (cl_name, timestamp)
    # These have workflow like "fix_hook", "crs", "mentor-*" and raw_suffix as
    # 14-digit timestamp that needs converting to 13-char format for matching
    for agent in agents:
        if (
            agent.agent_type == AgentType.RUNNING
            and agent.status in ("DONE", "FAILED")
            and agent.workflow
        ):
            norm_wf = agent.workflow.replace("-", "_")
            is_done_axe = norm_wf in _DONE_AXE_WORKFLOWS or any(
                norm_wf.startswith(p) for p in _DONE_AXE_PREFIXES
            )
            if is_done_axe and agent.raw_suffix:
                ts_14 = agent.raw_suffix
                if len(ts_14) == 14 and ts_14.isdigit():
                    # Convert YYYYmmddHHMMSS -> YYmmdd_HHMMSS for matching
                    ts_13 = ts_14[2:8] + "_" + ts_14[8:]
                    key = (agent.cl_name, ts_13)
                    running_axe_agents_by_key[key] = agent

    # Match Patch entries with RUNNING field entries — keep RUNNING field, drop Patch
    final_agents: list[Agent] = []
    for agent in agents:
        if agent._from_patch:
            ts = extract_timestamp_str_from_suffix(agent.raw_suffix)
            if ts:
                key = (agent.cl_name, ts)
                if key in running_axe_agents_by_key:
                    # Merge type-specific fields onto the RUNNING entry
                    matched = running_axe_agents_by_key[key]
                    if agent.hook_command:
                        matched.hook_command = agent.hook_command
                    if agent.mentor_profile:
                        matched.mentor_profile = agent.mentor_profile
                    if agent.mentor_name:
                        matched.mentor_name = agent.mentor_name
                    if agent.reviewer:
                        matched.reviewer = agent.reviewer
                    if agent.stitch_id:
                        matched.stitch_id = agent.stitch_id
                    if matched.start_time is None and agent.start_time is not None:
                        matched.start_time = agent.start_time
                    if matched.raw_suffix is None and agent.raw_suffix:
                        # Patch raw_suffix is full suffix
                        # (e.g. "mentor_code_quality-PID-YYmmdd_HHMMSS");
                        # extract and normalize timestamp to 14-digit format
                        cs_ts = extract_timestamp_str_from_suffix(agent.raw_suffix)
                        if cs_ts:
                            matched.raw_suffix = normalize_to_14_digit(cs_ts)
                    continue  # Drop the Patch entry
        final_agents.append(agent)

    return final_agents


def remove_vcs_workspace_claims(agents: list[Agent]) -> list[Agent]:
    """Remove embedded VCS workspace claims from axe-spawned agents.

    When an axe agent embeds a workspace workflow, that workflow claims its own
    workspace (appearing as a separate RUNNING entry like ``git-<ref>``).
    These share the same PID as the parent axe agent via os.getppid().
    We remove these entirely (not just hide) so they never appear as
    duplicate PID entries, even when hidden agents are toggled visible.
    Before removal, merge VCS agent fields (workspace_num, model, etc.)
    into the surviving axe agent so no metadata is lost.
    """
    axe_agents_by_pid: dict[int, Agent] = {}
    for agent in agents:
        if agent.pid is not None and agent.workflow:
            norm_wf = agent.workflow.replace("-", "_")
            is_axe = (
                any(norm_wf.startswith(p) for p in _AXE_WORKFLOW_PREFIXES)
                or norm_wf in _PLAIN_AXE_WORKFLOWS
                or norm_wf.startswith(_PLAIN_AXE_PREFIXES)
            )
            if is_axe:
                axe_agents_by_pid[agent.pid] = agent

    if not axe_agents_by_pid:
        return agents

    vcs_remove_ids: set[int] = set()
    for agent in agents:
        if (
            agent.agent_type == AgentType.RUNNING
            and agent.pid is not None
            and agent.pid in axe_agents_by_pid
            and _is_workspace_claim_workflow(agent.workflow)
        ):
            # Merge fields from VCS workspace into surviving axe agent
            axe_agent = axe_agents_by_pid[agent.pid]
            _merge_agent_fields(axe_agent, agent)
            vcs_remove_ids.add(id(agent))
    if vcs_remove_ids:
        agents = [a for a in agents if id(a) not in vcs_remove_ids]

    return agents


def dedup_workflow_entries(agents: list[Agent]) -> list[Agent]:
    """Deduplicate workflow entries: match by (project_file, raw_suffix).

    Prefer workflow_state.json entries (accurate status), but copy
    workspace_num and cl_name from RUNNING field entries.

    The dedup key is project-scoped — two agents are only treated as
    duplicates when they share the same project's artifact tree. A bare
    ``raw_suffix`` (timestamp dir name) is only unique within one project,
    so two unrelated projects whose runs launched in the same clock second
    would otherwise collide and cross-contaminate status/pid/cl_name.
    """
    seen_suffixes: dict[tuple[str, str], Agent] = {}
    for agent in agents:
        if agent.agent_type == AgentType.WORKFLOW and agent.raw_suffix:
            key = (agent.project_file, agent.raw_suffix)
            if key in seen_suffixes:
                existing = seen_suffixes[key]
                # Conjunctive claim provenance: an artifact-backed duplicate
                # clears the projection flag on the survivor.
                existing.from_running_claim = bool(
                    existing.from_running_claim and agent.from_running_claim
                )
                # Copy workspace_num from RUNNING field entry
                if existing.workspace_num is None and agent.workspace_num is not None:
                    existing.workspace_num = agent.workspace_num
                # Copy cl_name if existing has "unknown"
                if existing.cl_name == "unknown" and agent.cl_name != "unknown":
                    existing.cl_name = agent.cl_name
                # Prefer non-RUNNING status from workflow_state.json (accurate status)
                if existing.status == "RUNNING" and agent.status != "RUNNING":
                    existing.status = agent.status
                # Copy PID from workflow_state.json if existing has none
                if existing.pid is None and agent.pid is not None:
                    existing.pid = agent.pid
                # Copy error_traceback if existing has none
                if (
                    existing.error_traceback is None
                    and agent.error_traceback is not None
                ):
                    existing.error_traceback = agent.error_traceback
                # Copy agent_name if existing has none
                if existing.agent_name is None and agent.agent_name is not None:
                    existing.agent_name = agent.agent_name
                merge_own_stop(existing, agent)
            else:
                seen_suffixes[key] = agent

    # Filter out duplicates
    return [
        a
        for a in agents
        if a.agent_type != AgentType.WORKFLOW
        or not a.raw_suffix
        or (a.project_file, a.raw_suffix) not in seen_suffixes
        or seen_suffixes.get((a.project_file, a.raw_suffix)) is a
    ]


def dedup_running_vs_workflow(agents: list[Agent]) -> list[Agent]:
    """Deduplicate RUNNING↔WORKFLOW: ace-run RUNNING agents vs WORKFLOW agents.

    From the same artifacts directory (matching raw_suffix / timestamp).
    RUNNING field uses "ace(run)" workflow; done.json uses "ace-run" (dir name).
    Prefer WORKFLOW (has step info / appears_as_agent), merge metadata from RUNNING.

    The match key is project-scoped — a RUNNING ace-run agent only merges into
    a WORKFLOW agent from the same project's artifact tree. A bare ``raw_suffix``
    is only unique within one project, so without scoping a running agent in
    project A could be conflated with a workflow agent in project B that happened
    to launch in the same clock second.
    """
    workflow_by_suffix: dict[tuple[str, str], Agent] = {}
    for agent in agents:
        if agent.agent_type == AgentType.WORKFLOW and agent.raw_suffix:
            workflow_by_suffix[(agent.project_file, agent.raw_suffix)] = agent

    deduped_agents: list[Agent] = []
    for agent in agents:
        if (
            agent.agent_type == AgentType.RUNNING
            and agent.workflow is not None
            and (
                agent.workflow.startswith("ace(run)")
                or agent.workflow == "ace-run"
                or agent.workflow == "run"
                or _is_monitor_claim_workflow(agent.workflow)
            )
            and agent.raw_suffix
            and (agent.project_file, agent.raw_suffix) in workflow_by_suffix
        ):
            # Match found — merge metadata into the WORKFLOW agent
            matched = workflow_by_suffix[(agent.project_file, agent.raw_suffix)]
            _merge_agent_fields(matched, agent)
            # The survivor is artifact-backed: a folded claim projection must
            # not promote it to a claim projection.
            matched.from_running_claim = False
            # A monitor's workflow_state.json may still carry the creator's
            # dead pid (or none); the RUNNING claim holds the live supervisor.
            if agent.pid is not None and (matched.pid is None or agent.runner_is_live):
                if agent.pid != matched.pid or agent.process_identity is not None:
                    matched.process_identity = agent.process_identity
                matched.pid = agent.pid
            if matched.cl_name == "unknown" and agent.cl_name != "unknown":
                matched.cl_name = agent.cl_name
            if matched.workspace_num is None and agent.workspace_num is not None:
                matched.workspace_num = agent.workspace_num
            if matched.response_path is None and agent.response_path is not None:
                matched.response_path = agent.response_path
            if matched.diff_path is None and agent.diff_path is not None:
                matched.diff_path = agent.diff_path
            # Keep the survivor's own ``record_shape``: a claim is full-shaped
            # but carries none of the detail that a compact row still lacks.
            if matched.index_record_dir is None and agent.index_record_dir is not None:
                matched.index_record_dir = agent.index_record_dir
            if (
                matched.prompt_step_file_name is None
                and agent.prompt_step_file_name is not None
            ):
                matched.prompt_step_file_name = agent.prompt_step_file_name
            if matched.bug is None and agent.bug is not None:
                matched.bug = agent.bug
            if matched.cl_num is None and agent.cl_num is not None:
                matched.cl_num = agent.cl_num
            if matched.model is None and agent.model is not None:
                matched.model = agent.model
            if matched.llm_provider is None and agent.llm_provider is not None:
                matched.llm_provider = agent.llm_provider
            if matched.vcs_provider is None and agent.vcs_provider is not None:
                matched.vcs_provider = agent.vcs_provider
            # A recorded error (e.g. from done.json) beats the synthesized
            # "Runner exited without recording an error" fallback. The
            # fallback is marked with error_is_synthetic at load time, so
            # this prefers real errors without string-matching the text.
            own_stop = matched.stop_settled_status is not None
            if matched.status not in HIJACK_SETTLED_STATUSES and not own_stop:
                if agent.error_message is not None and (
                    matched.error_message is None or matched.error_is_synthetic
                ):
                    matched.error_message = agent.error_message
                    matched.error_is_synthetic = agent.error_is_synthetic
                if matched.error_traceback is None:
                    matched.error_traceback = agent.error_traceback
            if not matched.extra_files and agent.extra_files:
                matched.extra_files = agent.extra_files
            if not matched.instruction_bundle_files and agent.instruction_bundle_files:
                matched.instruction_bundle_files = agent.instruction_bundle_files
            if matched.step_output is None and agent.step_output is not None:
                matched.step_output = agent.step_output
            elif matched.step_output is not None and agent.step_output is not None:
                for k, v in agent.step_output.items():
                    if k not in matched.step_output:
                        matched.step_output[k] = v
            if matched.agent_name is None and agent.agent_name is not None:
                matched.agent_name = agent.agent_name
            # A failed anonymous workflow can still belong to a live outer
            # runner that is waiting to retry it. Keep the row live so the
            # retry-state projection can promote it to RETRYING. A terminal
            # failure has no live RUNNING claim and reaches the loader through
            # done.json instead. Hijack settlement is also terminal: the
            # occupant is SIGTERM'd, so a dead-PID FAILED workflow row must
            # not overwrite HIJACKED / ESCALATED / CONTINUED from done.json.
            if matched.status in HIJACK_SETTLED_STATUSES:
                if matched.paused_for_reboot:
                    matched.pid = None
            elif own_stop:
                # The merge already showed the stop from the done marker. The
                # killed workflow's failure and a stale claim both lose to it.
                pass
            elif agent.status in _CLAIM_TERMINAL_STATUSES:
                matched.status = agent.status
            elif matched.status == "FAILED" and agent.status == "RUNNING":
                matched.status = "RUNNING"
            # Otherwise prefer semantic non-RUNNING statuses (e.g. PLAN,
            # PLAN APPROVED, WORKING PLAN) over the raw live-process row. A
            # claim row's STARTING is a placeholder meaning "no information
            # yet", not an observation, so it must never downgrade a status
            # the artifact record has already observed.
            elif (
                matched.status == "RUNNING"
                and agent.status != "RUNNING"
                and agent.status != "STARTING"
            ):
                matched.status = agent.status
            continue  # Drop the RUNNING entry
        deduped_agents.append(agent)

    return deduped_agents


def _collapse_pid_duplicate(existing: Agent, agent: Agent) -> tuple[Agent, Agent]:
    """Merge one duplicate pair and return ``(survivor, removed)``."""
    if (
        agent.agent_type == AgentType.RUNNING
        and existing.agent_type == AgentType.WORKFLOW
    ):
        _merge_agent_fields(existing, agent)
        # WORKFLOW survivor is artifact-backed: never inherit the claim flag.
        existing.from_running_claim = False
        return existing, agent
    if (
        existing.agent_type == AgentType.RUNNING
        and agent.agent_type == AgentType.WORKFLOW
    ):
        _merge_agent_fields(agent, existing)
        # WORKFLOW survivor is artifact-backed: never inherit the claim flag.
        agent.from_running_claim = False
        return agent, existing
    _merge_agent_fields(existing, agent)
    return existing, agent


def dedup_by_pid(agents: list[Agent]) -> list[Agent]:
    """Final safety net: collapse duplicate projections that share a PID.

    PID is only a candidate key: present, different artifact suffixes identify
    distinct non-VCS runs or session phases and must both survive. Rows for the
    same artifact (or legacy rows missing a suffix) retain the established
    WORKFLOW > RUNNING preference. VCS workspace claims remain higher-priority
    duplicates and are collapsed regardless of artifact suffix. The pass
    operates on all agents, including hidden rows, so provider duplicates do
    not appear when hidden agents are toggled visible.
    """
    vcs_by_pid: dict[int, Agent] = {}
    first_non_vcs_by_pid: dict[int, Agent] = {}
    missing_suffix_by_pid: dict[int, Agent] = {}
    non_vcs_by_artifact: dict[tuple[int, str], Agent] = {}
    pid_remove_ids: set[int] = set()

    def register_non_vcs(agent: Agent) -> None:
        assert agent.pid is not None
        first_non_vcs_by_pid.setdefault(agent.pid, agent)
        if agent.raw_suffix:
            non_vcs_by_artifact[(agent.pid, agent.raw_suffix)] = agent
        else:
            missing_suffix_by_pid[agent.pid] = agent

    def replace_non_vcs(existing: Agent, agent: Agent) -> None:
        assert agent.pid is not None
        pid = agent.pid
        if first_non_vcs_by_pid.get(pid) is existing:
            first_non_vcs_by_pid[pid] = agent
        if existing.raw_suffix:
            key = (pid, existing.raw_suffix)
            if non_vcs_by_artifact.get(key) is existing:
                del non_vcs_by_artifact[key]
        elif missing_suffix_by_pid.get(pid) is existing:
            del missing_suffix_by_pid[pid]
        if agent.raw_suffix:
            non_vcs_by_artifact[(pid, agent.raw_suffix)] = agent
        else:
            missing_suffix_by_pid[pid] = agent

    for agent in agents:
        if agent.pid is None:
            continue
        pid = agent.pid
        agent_is_vcs = _is_workspace_claim_workflow(agent.workflow)
        if agent_is_vcs:
            non_vcs = first_non_vcs_by_pid.get(pid)
            if non_vcs is not None:
                _merge_agent_fields(non_vcs, agent)
                pid_remove_ids.add(id(agent))
                continue
            existing_vcs = vcs_by_pid.get(pid)
            if existing_vcs is None:
                vcs_by_pid[pid] = agent
                continue
            survivor, removed = _collapse_pid_duplicate(existing_vcs, agent)
            pid_remove_ids.add(id(removed))
            vcs_by_pid[pid] = survivor
            continue

        existing_vcs = vcs_by_pid.pop(pid, None)
        if existing_vcs is not None:
            _merge_agent_fields(agent, existing_vcs)
            pid_remove_ids.add(id(existing_vcs))

        existing: Agent | None
        missing_suffix = missing_suffix_by_pid.get(pid)
        if missing_suffix is not None:
            existing = missing_suffix
        elif agent.raw_suffix:
            existing = non_vcs_by_artifact.get((pid, agent.raw_suffix))
        else:
            existing = first_non_vcs_by_pid.get(pid)

        if existing is None:
            register_non_vcs(agent)
            continue
        if _have_distinct_artifact_suffixes(existing, agent):
            # Suffix-indexed candidates should never reach this branch, but
            # keep artifact identity ahead of the generic type preference.
            register_non_vcs(agent)
            continue

        survivor, removed = _collapse_pid_duplicate(existing, agent)
        pid_remove_ids.add(id(removed))
        if survivor is agent:
            replace_non_vcs(existing, agent)

    if pid_remove_ids:
        agents = [a for a in agents if id(a) not in pid_remove_ids]

    return agents
