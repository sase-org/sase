"""Reviewed marker path-passing sites in the turn runtime, scheduler, and scripts."""

from __future__ import annotations

from tests._agent_artifact_marker_audit_helpers import PathPassingReview

REVIEWED_RUNTIME_CONTEXTS: dict[str, PathPassingReview] = {
    "src/sase/turns/member.py:create_agent_session_turn_member": PathPassingReview(
        lifecycle_coverage=(
            "Reads the freshly created turn member metadata, then rewrites "
            "agent_meta.json through write_agent_meta_atomic with the Tier 1 "
            "artifact index mutation updater for the same artifacts directory."
        ),
    ),
    "src/sase/axe/run_agent_wait_markers.py:remove_waiting_marker": PathPassingReview(
        lifecycle_coverage=(
            "Deletes waiting.json and immediately refreshes the Tier 1 artifact "
            "index for the same artifacts directory."
        ),
    ),
    "src/sase/axe/run_agent_wait_markers.py:write_waiting_marker": PathPassingReview(
        lifecycle_coverage=(
            "Writes waiting.json through write_json_marker_atomic and immediately "
            "refreshes the Tier 1 artifact index for the same artifacts directory."
        ),
    ),
    "src/sase/axe/run_agent_runner_finalize.py:write_error_done_marker": PathPassingReview(
        lifecycle_coverage=(
            "Writes done.json through write_json_marker_atomic and immediately "
            "refreshes the Tier 1 artifact index for the same artifacts directory."
        ),
    ),
    "src/sase/reboot/records.py:read_turn_records": PathPassingReview(
        exemption=(
            "Read-only: the recovery after a restart reads agent_meta.json and "
            "running.json to learn which process ran the turn."
        ),
    ),
    "src/sase/reboot/_turn_files.py:finished": PathPassingReview(
        exemption=(
            "Reboot recovery only reads the outcome in done.json to distinguish "
            "a completed turn from a hijack during a pause."
        ),
    ),
    "src/sase/reboot/_turn_files.py:recorded_stops": PathPassingReview(
        exemption=(
            "Read-only: waiting.json and done.json are read to learn whether "
            "somebody stopped or hijacked the turn."
        ),
    ),
    "src/sase/reboot/_turn_files.py:saved_start": PathPassingReview(
        exemption=(
            "Read-only: waiting.json is read to learn whether it is damaged, so "
            "that a wait nobody can read is not started again."
        ),
    ),
    "src/sase/reboot/_pause_stop.py:_check_marker": PathPassingReview(
        exemption=(
            "Reads done.json to verify that the pending hijack belongs to this "
            "restart before publishing custody."
        ),
    ),
    "src/sase/reboot/_pause_stop.py:_finished_first": PathPassingReview(
        exemption=(
            "Reads done.json to detect a turn that finished first and leaves "
            "its result untouched."
        ),
    ),
    "src/sase/llm_provider/_claude_bead_change_hook.py:_tracked_bead": PathPassingReview(
        exemption=(
            "Read-only hook check: agent_meta.json is read only to learn which "
            "bead the running agent is assigned."
        ),
    ),
    "src/sase/continuation_capture/agent_delta.py:_parent_node_ids": PathPassingReview(
        exemption=(
            "Read-only continuation capture ancestry merge: agent_meta.json is "
            "inspected only to recover already-persisted parent node IDs before "
            "the caller writes a new continuation record."
        ),
    ),
    "src/sase/axe/_chop_lifecycle_completion.py:agent_completion": PathPassingReview(
        exemption=(
            "Read-only chop action finalization: done.json is inspected only "
            "to classify the terminal outcome of a registry-linked agent."
        ),
    ),
    "src/sase/scripts/_escalation_chop_successor.py:_followup_attempt_is_live": (
        PathPassingReview(
            exemption=(
                "Read-only chop liveness probe: agent_meta.json is inspected only "
                "to see whether a gate is retrying its follow-up launch."
            ),
        )
    ),
    "src/sase/scripts/_escalation_chop_successor.py:_named_from_artifacts": (
        PathPassingReview(
            exemption=(
                "Read-only chain-head lookup: agent_meta.json and done.json are "
                "inspected only to recover a member's name and outcome."
            ),
        )
    ),
    "src/sase/scripts/_agent_chat_from_name_common.py:completed_response_path": (
        PathPassingReview(
            exemption=(
                "Read-only named-agent chat lookup: done.json is inspected only to "
                "recover response_path, with dismissed-archive fallback metadata "
                "used only to locate an existing transcript."
            ),
        )
    ),
    "src/sase/scripts/_agent_chat_from_name_common.py:resolve_done_response_path": (
        PathPassingReview(
            exemption=(
                "Read-only resume lookup: done.json is inspected only to recover "
                "the terminal response_path for the resolved named agent."
            ),
        )
    ),
    "src/sase/scripts/_agent_chat_from_name_common.py:resolve_meta_chat_path": (
        PathPassingReview(
            exemption=(
                "Read-only resume fallback: agent_meta.json is inspected only to "
                "recover the saved chat_path for the resolved named agent."
            ),
        )
    ),
    (
        "src/sase/scripts/_agent_chat_from_name_agent_session.py:"
        "_resolve_agent_session_member_shell"
    ): PathPassingReview(
        exemption=(
            "Read-only agent-session fork classification: agent_meta.json and done.json "
            "are inspected only to choose the member-owned transcript, failure "
            "record, or exclusion reason."
        ),
    ),
    (
        "src/sase/scripts/_agent_chat_from_name_failure.py:"
        "_resolve_failed_agent_transcript"
    ): PathPassingReview(
        exemption=(
            "Read-only failed-agent transcript recovery: done.json and "
            "agent_meta.json are inspected only to find the first readable "
            "transcript candidate before falling back to timestamp lookup."
        ),
    ),
    (
        "src/sase/scripts/_agent_chat_from_name_resume.py:"
        "_resolve_agent_session_member_resume_transcript"
    ): PathPassingReview(
        exemption=(
            "Read-only agent-session-member resume lookup: agent_meta.json and done.json "
            "are inspected only to resolve the member-owned transcript path, "
            "with archived completion metadata as a read-only fallback."
        ),
    ),
    "src/sase/monitor/start_metadata.py:read_start_meta": PathPassingReview(
        exemption=(
            "Read-only monitor-start helper: agent_meta.json is read only to "
            "recover the lane's newest member metadata (or, on teardown, the "
            "half-created monitor member's own metadata) before any mutation "
            "goes through write_agent_meta_atomic separately."
        ),
    ),
    "src/sase/monitor/supervise_run.py:_read_meta": PathPassingReview(
        exemption=(
            "Read-only supervisor bootstrap: agent_meta.json is read only to "
            "recover the monitored command's configuration before running it; "
            "the terminal marker write goes through write_agent_meta_atomic "
            "separately."
        ),
    ),
    "src/sase/gate_turn/handoff_launch.py:_read_meta": PathPassingReview(
        exemption=(
            "Read-only gate-shell handoff recovery bootstrap: agent_meta.json "
            "is inspected to merge follow-up fields written during successor "
            "preparation before marker writes go through the atomic metadata "
            "and done-marker helpers."
        ),
    ),
    "src/sase/gate_turn/_settlement_support.py:read_meta": PathPassingReview(
        exemption=(
            "Read-only gate-shell settlement bootstrap and post-settlement "
            "refresh: agent_meta.json is inspected to recover gate metadata "
            "before all marker writes go through the existing atomic metadata "
            "and done-marker helpers."
        ),
    ),
    "src/sase/gate_turn/_transaction_creator.py:_read_meta": PathPassingReview(
        exemption=(
            "Read-only gate-shell creation lookup: agent_meta.json is read only "
            "to recover the creator lane, workspace claim, and replay metadata "
            "before any gate-shell member mutation uses the dedicated creation "
            "and claim helpers."
        ),
    ),
    "src/sase/gate_turn/_handoff_reconcile.py:_read_reclaim_meta": PathPassingReview(
        exemption=(
            "Read-only gate-turn recovery lookup: agent_meta.json is loaded to "
            "inspect selected options and attempt markers; later metadata writes "
            "use write_agent_meta_atomic and refresh the Tier 1 artifact index."
        ),
    ),
    "src/sase/scripts/_chop_wait_checks_run.py:_run": PathPassingReview(
        exemption=(
            "Run-scoped agent_meta.json read cache: marker paths are dict "
            "keys for reusing already-loaded metadata in the confirmation "
            "rescan; no marker is written here."
        ),
    ),
    "src/sase/axe/run_agent_wait_deps.py:_scoped_project_rows": PathPassingReview(
        exemption=(
            "Read-only runner scope selection: agent_meta.json is read through "
            "the read_meta callback only on a scope-key cache miss, then again "
            "for each selected row; the runner never writes the scope-key "
            "cache or any marker."
        ),
    ),
    "src/sase/finalizers/cli_status.py:_target_for_dir": PathPassingReview(
        exemption=(
            "Read-only final-status target assembly: done.json is inspected "
            "only to set turn_terminal via an existence check, and "
            "agent_meta.json is read in _artifacts_dir_kind only to classify "
            "monitor vs agent; no marker is written."
        ),
    ),
    "src/sase/axe/run_agent_directive_metadata_preserved.py:session_root_tab": PathPassingReview(
        exemption=(
            "Read-only session-tab inheritance: agent_meta.json is opened "
            "only to recover the session root's stored agent_tab before the "
            "child copies that value into its own in-memory meta."
        ),
    ),
    "src/sase/axe/run_agent_successor_delivery.py:_successor_destination_observation": PathPassingReview(
        exemption=(
            "Read-only detached-successor ownership probe: agent_meta.json "
            "and done.json are inspected only to prove the persisted child "
            "identity and its live or terminal state; no marker is written."
        ),
    ),
    "src/sase/axe/run_agent_successor_staged.py:_continue_as_staged_successor": PathPassingReview(
        exemption=(
            "Read-only staged-successor replay check: agent_meta.json is inspected "
            "only to validate an existing child identity. New child metadata is "
            "created through create_followup_artifacts, and model updates use the "
            "artifact-index-aware metadata writer."
        ),
    ),
    "src/sase/axe/run_agent_successor_staged_identity.py:restore_staged_successor_in_loop": PathPassingReview(
        exemption=(
            "Read-only staged-successor restore check: agent_meta.json is inspected "
            "only to validate an already-created child before restoring in-memory "
            "loop state; no marker is written."
        ),
    ),
    "src/sase/axe/run_agent_successor_delivery.py:deliver_staged_successor_detached": PathPassingReview(
        lifecycle_coverage=(
            "Creates a missing child through create_followup_artifacts, which "
            "refreshes the new artifacts directory index; the spawned runner "
            "owns subsequent atomic marker writes and index refreshes. Existing "
            "agent_meta.json and done.json observations are read-only."
        ),
    ),
    "src/sase/axe/run_agent_exec_pipe_staged.py:prepare_staged_pipe_successor": PathPassingReview(
        exemption=(
            "Read-only pipe-successor identity check: agent_meta.json is "
            "inspected only to validate an already-created destination; the "
            "other paths written here are staged handoff state and prompt "
            "files, not tracked artifact markers."
        ),
    ),
    "src/sase/axe/run_agent_exec_pipe_handoff.py:_restore_staged_pipe_loop_state": PathPassingReview(
        exemption=(
            "Read-only adopted-pipe identity check: agent_meta.json is "
            "inspected only to prove the saved successor destination before "
            "restoring loop state; no marker is written."
        ),
    ),
}
