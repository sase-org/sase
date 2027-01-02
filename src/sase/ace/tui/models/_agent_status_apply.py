"""Status override orchestration for TUI agents."""

from collections.abc import Callable, Iterable
from datetime import datetime

from sase.agent.status_buckets import (
    CANCELED_STATUS,
    aggregate_agent_group_bucket,
    aggregate_agent_group_effective_status,
    agent_status_bucket,
    is_pending_plan_review_status,
)
from sase.gate_turn.state import gate_ended_session
from sase.plan_chain import canonical_plan_chain_suffix

from ._agent_status_diff import classify_diff_badges as classify_persisted_diff_badges
from ._agent_status_agent_session import (
    active_approved_plan_handoff_status,
    append_unique_timestamps,
    approved_followup_planner_status,
    child_launch_time,
    children_by_parent_timestamp,
    copy_missing_display_metadata,
    copy_missing_plan_metadata,
    done_handoff_status,
    is_answered_continuation_asker,
    is_answered_root_asker_step,
    is_completed_epic_followup_child,
    is_completed_plan_handoff_child,
    is_agent_session_child,
    is_main_workflow_agent_step,
    is_root_plan_workflow,
    mark_derived_plan_agent_session_roots,
    merge_feedback_plan_paths,
    pull_plan_metadata_from_agent_session_members,
    root_child_suffix,
)
from ._agent_status_roles import agent_session_role, is_coder_agent, is_feedback_agent
from .agent import Agent, AgentType
from .agent_status import HIJACK_SETTLED_STATUSES, STOPPED_STATUS
from .agent_session_members import (
    agent_row_is_in_flight,
    agent_session_member_headline_index,
    row_is_agent_session_turn,
    row_is_not_adopted_handoff,
)
from .failure_focus import failure_focus_for_agent
from .finalizer_row_state import row_status_is_finalizing
from .stopped_turn import (
    settle_killed_main_steps,
    show_own_stop,
    turn_was_canceled,
)


DiffBadgeClassifier = Callable[[list[Agent]], None]


def _mirror_root_from_child(parent: Agent, child: Agent) -> None:
    """Copy the visible root status/metadata from a selected logical child.

    A mirrored settled monitor keeps its label but contributes its lane
    (handoff) bucket, so a failed check with a launched or pending
    continuation never files the session as failed. A monitor that finished
    successfully, or a custom gate that was answered, with no follow-up ended
    the session, so the container reads ``DONE`` while the turn's own row keeps
    its authored label.
    """
    parent.status = child.status
    parent.status_bucket = child.status_bucket
    parent.stop_reason = child.stop_reason
    parent.recovery_state = child.recovery_state
    parent.recovery_reason = child.recovery_reason
    parent.recovery_reason_text = child.recovery_reason_text
    parent.recovery_episode_id = child.recovery_episode_id
    parent.recovery_requested_at = child.recovery_requested_at
    parent.recovery_updated_at = child.recovery_updated_at
    parent.recovery_stale_pending = child.recovery_stale_pending
    copy_missing_display_metadata(parent, child)
    if child.is_monitor:
        from ._agent_settled_turns import mirror_monitor_turn

        mirror_monitor_turn(parent, child)
    elif child.is_gate:
        parent.gate_start_status = child.gate_start_status
        parent.gate_stop_status = child.gate_stop_status
        parent.gate_state = child.gate_state
        parent.gate_accent = child.gate_accent
        parent.gate_execution_active = child.gate_execution_active
        parent.gate_finalize_proc_id = child.gate_finalize_proc_id
        if gate_ended_session(
            gate_kind=child.gate_kind,
            gate_state=child.gate_state,
            followup_requested=child.gate_followup_requested,
            followup_outcome=child.gate_followup_outcome,
            followup_agent=child.gate_followup_agent,
            followup_error=child.gate_followup_error,
        ):
            parent.status = "DONE"
            parent.status_bucket = "Done"
        parent.monitor_start_status = None
        parent.monitor_stop_status = None
        parent.monitor_state = None
        parent.monitor_settling = False
    else:
        # A later non-turn child must not keep a previously mirrored pair
        # on the container; agents-tab styling keys off status matching a
        # half of that pair.
        parent.monitor_start_status = None
        parent.monitor_stop_status = None
        parent.monitor_state = None
        parent.monitor_settling = False
        parent.gate_start_status = None
        parent.gate_stop_status = None
        parent.gate_state = None
        parent.gate_execution_active = False
        parent.gate_finalize_proc_id = None
    parent.hijack_record = child.hijack_record
    parent.hijack_overlay = child.hijack_overlay
    parent.hijack_diff_summary = child.hijack_diff_summary
    parent.hijack_id = child.hijack_id
    parent.hijack_stop_failed = child.hijack_stop_failed
    parent.hijack_expired = child.hijack_expired
    parent.paused_for_reboot = child.paused_for_reboot
    if parent.paused_for_reboot:
        parent.pid = None
        parent.runner_is_live = False


def mirror_hijack_overlays_to_containers(agents: Iterable[Agent]) -> None:
    """Copy durable hijack presentation from occupying members onto containers.

    Status mirroring runs before the ledger projection, so collapsed session
    and clan rows would otherwise keep a stale overlay. Prefer a pending
    latch over other hijack overlays so the container shows the durable
    pending record rather than process liveness.
    """
    for agent in agents:
        is_container = getattr(
            agent, "is_agent_session_container_row", False
        ) or getattr(agent, "is_clan_container", False)
        if not is_container:
            continue
        members = tuple(agent.followup_agents or ())
        if not members:
            continue
        source = next(
            (
                child
                for child in members
                if getattr(child, "hijack_overlay", None) == "pending"
            ),
            None,
        )
        if source is None:
            source = next(
                (
                    child
                    for child in members
                    if getattr(child, "hijack_overlay", None)
                    or getattr(child, "hijack_record", None)
                ),
                None,
            )
        if source is None:
            continue
        agent.hijack_record = source.hijack_record
        agent.hijack_overlay = source.hijack_overlay
        agent.hijack_diff_summary = source.hijack_diff_summary
        agent.hijack_id = source.hijack_id
        agent.hijack_stop_failed = source.hijack_stop_failed
        agent.hijack_expired = source.hijack_expired


def _is_active_root_mirror_candidate(parent: Agent, agent: Agent) -> bool:
    """Return whether *agent* represents active work for root mirroring."""
    if not agent_row_is_in_flight(agent):
        return False
    if (
        agent is not parent
        and agent.raw_suffix is None
        and canonical_plan_chain_suffix(agent.role_suffix) == root_child_suffix(parent)
    ):
        return False
    return True


def _descendant_agent_session_turns(
    roots: list[Agent],
    children_by_parent: dict[str, list[Agent]],
) -> list[Agent]:
    """Return non-agent turn rows beneath *roots*, walking parent links.

    ``Agent`` is mutable and unhashable, so traversal cycle-guards on
    ``id(row)`` while the collected list dedupes by ``row.identity``.
    """
    found: list[Agent] = []
    seen_ids: set[int] = set()
    seen_identities: set[tuple[AgentType, str, str | None]] = set()

    # Depth-first preorder with an explicit stack (children pushed reversed so
    # they pop in link order): a self-recursive local function would close a
    # cell cycle that pins every visited row until the cyclic collector runs.
    pending: list[Agent] = []
    for root in reversed(roots):
        suffix = root.raw_suffix
        if suffix:
            pending.extend(reversed(children_by_parent.get(suffix, ())))
    while pending:
        row = pending.pop()
        if id(row) in seen_ids:
            continue
        seen_ids.add(id(row))
        if (
            row_is_agent_session_turn(row)
            and not row_is_not_adopted_handoff(row)
            and row.identity not in seen_identities
        ):
            seen_identities.add(row.identity)
            found.append(row)
        suffix = row.raw_suffix
        if suffix:
            pending.extend(reversed(children_by_parent.get(suffix, ())))
    return found


def _is_markerless_done(agent: Agent) -> bool:
    """Return whether *agent*'s ``DONE`` came from workflow markers, not ``done.json``.

    ``done.json`` loaders stamp ``AgentType.RUNNING``; workflow-state loaders
    stamp ``AgentType.WORKFLOW``. A completed plan-handoff child is relabeled
    to ``TALE DONE`` / ``PLAN DONE`` before this check runs, so those rows
    are not markerless ``DONE``.
    """
    return agent.status == "DONE" and agent.agent_type == AgentType.WORKFLOW


def _is_done_json_backed(agent: Agent) -> bool:
    """Return whether *agent* is a ``done.json``-backed terminal row."""
    return agent.status == "DONE" and agent.agent_type == AgentType.RUNNING


def _live_handoff_frontier(parent: Agent, children: list[Agent]) -> Agent:
    """Return the newest non-turn row among *parent* and its session members.

    Gate and monitor turn rows do not count. The root's ``main`` workflow-step
    child represents the root's own run and is already in *children* via
    :func:`is_agent_session_child`.
    """
    pool = [parent]
    for child in children:
        if not row_is_agent_session_turn(child):
            pool.append(child)
    return max(pool, key=child_launch_time)


def _frontier_runner_is_live(parent: Agent, frontier: Agent) -> bool:
    """Return whether the frontier's runner is live, including the root's own run."""
    if frontier.runner_is_live:
        return True
    return (
        frontier is not parent
        and is_main_workflow_agent_step(frontier)
        and parent.runner_is_live
    )


def _override_live_handoff_done_status(
    parent_by_suffix: dict[str, Agent],
    children_by_parent: dict[str, list[Agent]],
) -> None:
    """Keep a live markerless handoff from presenting its session node as ``DONE``."""
    for parent in parent_by_suffix.values():
        if not parent.raw_suffix:
            continue
        if agent_status_bucket(parent) != "Done":
            continue
        children = [
            child
            for child in children_by_parent.get(parent.raw_suffix, [])
            if child is not parent
            and is_agent_session_child(child, parent)
            and not row_is_not_adopted_handoff(child)
        ]
        frontier = _live_handoff_frontier(parent, children)
        if _is_done_json_backed(parent) or _is_done_json_backed(frontier):
            continue
        if not _is_markerless_done(frontier):
            continue
        if not _frontier_runner_is_live(parent, frontier):
            continue
        if row_status_is_finalizing(frontier):
            continue
        parent.status = "RUNNING"
        parent.status_bucket = "Running"


def apply_status_overrides(
    agents: list[Agent],
    workflow_agent_steps: list[Agent] | None = None,
    *,
    classify_diff_badges: bool = True,
    diff_badge_classifier: DiffBadgeClassifier | None = None,
) -> None:
    """Normalize agent session presentation state based on concrete child rows.

    Agent-session roots act as containers: their visible status mirrors the
    active, waiting, or newest concrete child/turn row.  This pass propagates
    child timestamps, plan metadata, diff paths, and meta_* fields back to the
    root for detail panels, labels concrete post-gate handoff rows, and leaves
    pending plan/question status publication to gate-turn rows.  A mirrored
    settled monitor contributes its lane (handoff) bucket, and its label too
    unless it successfully ended the session.
    """
    from ._agent_settled_turns import row_shows_settled_turn_label

    all_agents = [*agents, *(workflow_agent_steps or [])]
    # Cached rows come through here again. A root that showed a waiting member has
    # that member's status and is not a waiter itself, however early it started.
    mirrored_waiter_roots = {
        id(agent) for agent in all_agents if agent.wait_display_source is not None
    }
    for agent in all_agents:
        agent.followup_agents.clear()
        agent.wait_display_source = None
        agent.failure_focus = None

    completed_statuses = {
        "DONE",
        "FAILED",
        "FAILED (RETRIED)",
        "PLAN REJECTED",
        "HIJACKED",
        "ESCALATED",
        "CONTINUED",
        STOPPED_STATUS,
        CANCELED_STATUS,
    }

    # Before anything reads a step: the kill that stopped a turn also left its
    # ``main`` step failed or running, and the turn's done marker outranks that.
    settle_killed_main_steps(all_agents)

    parent_by_suffix: dict[str, Agent] = {}
    for agent in all_agents:
        if agent.raw_suffix and not agent.is_child_row:
            parent_by_suffix[agent.raw_suffix] = agent

    children_by_parent = children_by_parent_timestamp(all_agents)
    mark_derived_plan_agent_session_roots(children_by_parent, parent_by_suffix)
    pull_plan_metadata_from_agent_session_members(children_by_parent, parent_by_suffix)
    for parent_timestamp, children in children_by_parent.items():
        parent = parent_by_suffix.get(parent_timestamp)
        if parent is None:
            continue
        for child in children:
            copy_missing_plan_metadata(child, parent)

    # Propagate timestamps from feedback round children (.2, .3, ...) to parent
    # so the metadata panel shows one entry per proposal/feedback/question round.
    for agent in all_agents:
        if (
            agent.is_agent_session_member_child
            and agent.parent_timestamp is not None
            and is_feedback_agent(agent)
        ):
            parent = parent_by_suffix.get(agent.parent_timestamp)
            if parent:
                if agent.plan_times:
                    append_unique_timestamps(parent.plan_times, agent.plan_times)
                if agent.feedback_times:
                    append_unique_timestamps(
                        parent.feedback_times, agent.feedback_times
                    )
                    merge_feedback_plan_paths(parent, agent)
                if agent.questions_times:
                    append_unique_timestamps(
                        parent.questions_times, agent.questions_times
                    )
                if agent.question_request_path:
                    parent.question_request_path = agent.question_request_path
                if agent.question_response_path:
                    parent.question_response_path = agent.question_response_path
                if agent.question_answered:
                    parent.question_answered = True
                if agent.question_session_id:
                    parent.question_session_id = agent.question_session_id

    # Active workflow step child -> parent is running a step, not planning.
    for agent in all_agents:
        if agent.is_workflow_step_child and agent.parent_timestamp:
            parent = parent_by_suffix.get(agent.parent_timestamp)
            if parent and agent.status not in completed_statuses:
                if is_pending_plan_review_status(parent.status):
                    parent.status = "RUNNING"

    # Legacy concrete follow-up planner rows keep their post-approval status
    # even when loaded without the session root that accepted their plan. Gate-
    # turn creator rows are excluded because the gate turn now publishes the
    # decision status for both pending and settled states.
    for agent in all_agents:
        if agent.status in {"DONE", "QUESTION"}:
            approved_status = approved_followup_planner_status(agent)
            if approved_status is not None:
                agent.status = approved_status

    for agent in all_agents:
        if agent.is_agent_session_member_child and agent.parent_timestamp is not None:
            parent = parent_by_suffix.get(agent.parent_timestamp)
            if parent:
                role = agent_session_role(agent)
                # Propagate meta_* fields from follow-up child to parent
                # so the metadata panel shows dynamic variables (e.g. Commit
                # Message) on the main workflow entry too.
                if agent.step_output and isinstance(agent.step_output, dict):
                    meta_fields = {
                        k: v
                        for k, v in agent.step_output.items()
                        if k.startswith("meta_") and v
                    }
                    if meta_fields:
                        if parent.step_output is None:
                            parent.step_output = {}
                        parent.step_output.update(meta_fields)

                # Propagate code_time from coder follow-up to parent so
                # the metadata panel shows when the coder was launched.
                if is_coder_agent(agent):
                    parent.code_time = agent.run_start_time or agent.start_time
                if role == "epic":
                    parent.epic_time = (
                        agent.epic_time or agent.run_start_time or agent.start_time
                    )

                # Propagate diff_path from follow-up child to parent so the
                # file panel can display the code diff (more relevant than the
                # planner's own diff). Planner rows only fill a missing parent
                # diff, preserving coder diffs propagated earlier in the pass.
                if agent.diff_path and (role != "plan" or not parent.diff_path):
                    parent.diff_path = agent.diff_path

    # A completed question continuation with a persisted response and a newer
    # sibling already handed off to the next continuation.
    for agent in all_agents:
        if is_answered_continuation_asker(
            agent, children_by_parent
        ) or is_answered_root_asker_step(agent, parent_by_suffix, children_by_parent):
            agent.status = "ANSWERED"
            agent.stop_time = max(agent.questions_times)

    # Active agent session code handoff rows display the coder-specific working state
    # while the implementation agent runs. Normalize before root mirroring so
    # the session root mirrors WORKING PLAN / WORKING TALE instead of raw RUNNING.
    for agent in all_agents:
        if not agent.is_agent_session_member_child or agent.parent_timestamp is None:
            continue
        parent = parent_by_suffix.get(agent.parent_timestamp)
        if parent and is_root_plan_workflow(parent):
            handoff_status = active_approved_plan_handoff_status(parent, agent)
            if handoff_status:
                agent.status = handoff_status

    # Completed agent session handoff rows are semantic terminal states rather than
    # plain DONE. Do this after QUESTION normalization so unanswered rows keep
    # their blocked status, and before root mirroring so the root sees it.
    for agent in all_agents:
        if not agent.is_agent_session_member_child or agent.parent_timestamp is None:
            continue
        parent = parent_by_suffix.get(agent.parent_timestamp)
        if not (parent and is_root_plan_workflow(parent)):
            continue
        if is_completed_epic_followup_child(agent):
            if parent.plan_action == "legend" or parent.status in {
                "LEGEND APPROVED",
                "LEGEND CREATED",
            }:
                agent.status = "LEGEND CREATED"
            else:
                agent.status = "EPIC CREATED"
        elif is_completed_plan_handoff_child(agent):
            agent.status = done_handoff_status(parent, agent)

    # Attach all follow-up agents to their parent's followup_agents list.
    for agent in all_agents:
        if agent.is_agent_session_member_child and agent.parent_timestamp is not None:
            parent = parent_by_suffix.get(agent.parent_timestamp)
            if parent:
                parent.followup_agents.append(agent)

    # Sort follow-up agents chronologically (oldest first).
    for agent in all_agents:
        if agent.followup_agents:
            agent.followup_agents.sort(key=lambda a: a.start_time or datetime.min)

    # Agent-session roots summarize live child activity first. Plan-workflow
    # roots keep the historical newest-child fallback when no child is active
    # or queued. Plain-agent roots keep their own terminal status in that case
    # unless the newest turn is a monitor, which they then mirror.
    for parent in parent_by_suffix.values():
        if not parent.raw_suffix:
            continue
        children = [
            child
            for child in children_by_parent.get(parent.raw_suffix, [])
            if child is not parent
            and is_agent_session_child(child, parent)
            and not row_is_not_adopted_handoff(child)
        ]
        if not children:
            continue

        parallel_members = [child for child in children if child.agent_session_parallel]
        if parallel_members:
            aggregate_entries = tuple(
                (member.status, agent_status_bucket(member))
                for member in (parent, *parallel_members)
            )
            aggregate_status = aggregate_agent_group_effective_status(aggregate_entries)
            if aggregate_status is not None:
                held = [
                    member
                    for member in (parent, *parallel_members)
                    if member.status == "HIJACKED"
                ]
                parent.status = aggregate_status
                parent.status_bucket = aggregate_agent_group_bucket(aggregate_entries)
                parent.paused_for_reboot = aggregate_status == "HIJACKED" and all(
                    member.paused_for_reboot for member in held
                )
                if parent.paused_for_reboot:
                    parent.pid = None
                    parent.runner_is_live = False
                    if len(held) == 1 and held[0] is not parent:
                        _mirror_root_from_child(parent, held[0])
                if aggregate_status == CANCELED_STATUS:
                    parent.stop_reason = next(
                        (
                            member.stop_settled_reason
                            for member in (parent, *parallel_members)
                            if member.stop_settled_reason
                        ),
                        None,
                    )
            if parent.status in {"WAITING", "QUEUED"}:
                waiting_members = [
                    member
                    for member in parallel_members
                    if member.status in {"WAITING", "QUEUED"}
                ]
                if waiting_members:
                    next_waiting = min(waiting_members, key=child_launch_time)
                    parent.wait_display_source = next_waiting
                    copy_missing_display_metadata(parent, next_waiting)
            continue

        # A live outer runner waiting in provider backoff outranks the failed
        # serial child attempt that it is about to retry. Keep the child
        # evidence intact while ensuring repeated normalization (including
        # after an artifact-delta merge) cannot overwrite the root projection.
        if parent.runner_is_live and parent.retry_status == "retrying":
            parent.status = "RETRYING"
            continue

        is_plan_root = is_root_plan_workflow(parent)
        has_concrete_planner_step = any(
            is_main_workflow_agent_step(child) for child in children
        )
        plan_root_is_fallback_starter = is_plan_root and not has_concrete_planner_step
        descendant_turns = _descendant_agent_session_turns(children, children_by_parent)
        candidates = list(children)
        if (
            not is_plan_root or plan_root_is_fallback_starter
        ) and parent.agent_type == AgentType.RUNNING:
            candidates.append(parent)

        active = [
            agent
            for agent in candidates
            if _is_active_root_mirror_candidate(parent, agent)
        ]
        settled_turn_time: datetime | None = None
        settled_descendant_turns = [
            turn for turn in descendant_turns if not agent_row_is_in_flight(turn)
        ]
        if settled_descendant_turns:
            newest_settled_turn = max(
                settled_descendant_turns,
                key=child_launch_time,
            )
            settled_turn_time = child_launch_time(newest_settled_turn)
            active = [
                agent
                for agent in active
                if not row_is_agent_session_turn(agent)
                or child_launch_time(agent) > settled_turn_time
            ]
        for turn in descendant_turns:
            if (
                settled_turn_time is not None
                and child_launch_time(turn) <= settled_turn_time
            ):
                continue
            if turn not in active and _is_active_root_mirror_candidate(parent, turn):
                active.append(turn)
        if active:
            newest_active = max(active, key=child_launch_time)
            if newest_active is not parent:
                _mirror_root_from_child(parent, newest_active)
            continue

        waiting = [
            agent
            for agent in candidates
            if agent.status in {"WAITING", "QUEUED"}
            and not row_shows_settled_turn_label(agent)
            and not (agent is parent and id(parent) in mirrored_waiter_roots)
        ]
        if waiting:
            next_waiting = min(waiting, key=child_launch_time)
            if next_waiting is not parent:
                parent.status = next_waiting.status
                parent.status_bucket = next_waiting.status_bucket
                parent.wait_display_source = next_waiting
                copy_missing_display_metadata(parent, next_waiting)
            continue

        newest_pool: list[Agent] = []
        seen_newest_ids: set[int] = set()
        for row in (*children, *descendant_turns):
            if id(row) in seen_newest_ids:
                continue
            seen_newest_ids.add(id(row))
            newest_pool.append(row)
        if not newest_pool:
            continue
        # Existing max() selected the first row on equal timestamps. Reverse
        # that stable order so the shared selector's final index preserves the
        # same tie behavior.
        newest_pool = [
            row
            for _index, row in sorted(
                enumerate(newest_pool),
                key=lambda item: (child_launch_time(item[1]), -item[0]),
            )
        ]
        headline_rows = list(newest_pool)
        if (
            (not is_plan_root and parent.agent_type == AgentType.RUNNING)
            or plan_root_is_fallback_starter
        ) and id(parent) not in seen_newest_ids:
            # Plain roots and plan roots without a loaded concrete main step
            # are compatibility starters for attached monitors. Keep them
            # available to the shared headline selector without changing the
            # existing newest-child order when no monitor is demoted.
            headline_rows.insert(0, parent)
        headline_index = agent_session_member_headline_index(headline_rows)
        if headline_index is None:
            continue
        newest = headline_rows[headline_index]
        newest_is_own_step = is_main_workflow_agent_step(newest)
        if newest_is_own_step and parent.stop_settled_status is not None:
            # No later turn ran, so the turn's own marker describes the session,
            # even when its ``main`` step finished before the stop.
            show_own_stop(parent)
            continue
        newest_bucket = agent_status_bucket(newest)
        newest_is_failure_frontier = (
            parent.status not in HIJACK_SETTLED_STATUSES
            and newest_bucket == "Failed"
            and newest.retried_as_timestamp is None
            and not row_is_not_adopted_handoff(newest)
        )
        if (
            is_plan_root
            or row_is_agent_session_turn(newest)
            or newest.paused_for_reboot
            or newest_is_failure_frontier
            or turn_was_canceled(newest)
            or (
                (
                    agent_status_bucket(parent) == "Failed"
                    or parent.status == CANCELED_STATUS
                )
                and child_launch_time(newest) > child_launch_time(parent)
            )
        ):
            _mirror_root_from_child(parent, newest)

    _override_live_handoff_done_status(parent_by_suffix, children_by_parent)

    # Cached rows come through here again, so a session that has moved on must
    # not keep the reason for an earlier stop.
    for agent in all_agents:
        if agent.status not in {STOPPED_STATUS, CANCELED_STATUS}:
            agent.stop_reason = None

    for parent in parent_by_suffix.values():
        if (
            parent.is_agent_session_root_entry
            and agent_status_bucket(parent) == "Failed"
        ):
            parent.failure_focus = failure_focus_for_agent(parent)

    # Spawn-on-retry: build the retry-chain linkage. Each retry child has a
    # backward pointer (retry_of_timestamp) to its immediate parent; we
    # reverse-index that into the parent's retry_chain_siblings list so the
    # TUI can render the chain from either direction.
    by_suffix: dict[str, Agent] = {}
    for agent in all_agents:
        if agent.raw_suffix and not agent.is_child_row:
            by_suffix[agent.raw_suffix] = agent
    for agent in all_agents:
        if agent.retry_of_timestamp:
            parent = by_suffix.get(agent.retry_of_timestamp)
            if parent is not None:
                parent.retry_chain_siblings.append(agent)
    for agent in all_agents:
        if agent.retry_chain_siblings:
            agent.retry_chain_siblings.sort(
                key=lambda a: a.retry_attempt or 0,
            )

    from sase.core.agent_identity_facade import AgentIdentitySnapshot

    machine_identity = AgentIdentitySnapshot.current()
    for agent in all_agents:
        agent.refresh_presented_agent_name(machine_identity)

    if classify_diff_badges:
        classifier = diff_badge_classifier or classify_persisted_diff_badges
        classifier(all_agents)
