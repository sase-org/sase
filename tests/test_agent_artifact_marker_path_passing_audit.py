"""Audit tracked marker paths passed to non-safe callees."""

from __future__ import annotations

from tests._agent_artifact_marker_audit_helpers import (
    PathPassingReview,
    _path_passing_contexts,
)

_REVIEWED_PATH_PASSING_CONTEXTS: dict[str, PathPassingReview] = {
    "src/sase/agent/_agent_session_promotion.py:promote_agent_to_agent_session": PathPassingReview(
        lifecycle_coverage=(
            "Atomically rewrites agent_meta.json and immediately refreshes the "
            "Tier 1 artifact index for the same artifacts directory."
        ),
    ),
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
    "src/sase/agent/held_approval.py:verify_gate": PathPassingReview(
        exemption=(
            "Recovery checks for the presence of done.json to reject a finished "
            "gate. It leaves the marker untouched."
        ),
    ),
    "src/sase/agent/identity.py:require_agent_identity": PathPassingReview(
        exemption=(
            "Read-only audit attribution fallback: artifacts_dir is used only "
            "to discover an agent name from agent_meta.json."
        ),
    ),
    "src/sase/agent/runner_start.py:complete": PathPassingReview(
        exemption=(
            "Flushes agent_meta.json to the disk before the start file that "
            "relies on it is completed; its content does not change."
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
    "src/sase/agent/_restart_recovery.py:_write_recovery_files": PathPassingReview(
        exemption=(
            "Recovery-bundle snapshot: agent_meta.json is copied into "
            "~/.sase/restarts, not into a live artifact directory."
        ),
    ),
    "src/sase/agent/bead_stop/turn_facts.py:read_turn": PathPassingReview(
        exemption=(
            "Read-only look at a canceled bead's agents: the markers are read "
            "to say how a turn stands, and nothing in bead_stop writes them."
        ),
    ),
    "src/sase/agent/auto_restart/healer_claim.py:heal_one": PathPassingReview(
        exemption=(
            "Read-only healer admission: done.json and agent_meta.json are "
            "read to classify the row before any ledger claim; writes go "
            "through write_recovery."
        ),
    ),
    "src/sase/agent/auto_restart/healer_claim.py:_find_replacement_dir": PathPassingReview(
        exemption=(
            "Read-only replacement adoption: agent_meta.json is read to "
            "verify the candidate's ledger_key provenance before adopting; "
            "no done.json or marker writes occur here."
        ),
    ),
    "src/sase/agent/auto_restart/_healer_relaunch_evidence.py:_runner_log_tail": PathPassingReview(
        exemption=(
            "Read-only evidence collection: done.json and agent_meta.json are "
            "read to locate the runner log tail copied into the ledger "
            "evidence bundle."
        ),
    ),
    "src/sase/agent/auto_restart/_healer_relaunch_evidence.py:write_evidence": PathPassingReview(
        exemption=(
            "Ledger evidence snapshot: a copy of done.json is written under "
            "~/.sase/agent_auto_restart/evidence, not into a live artifact "
            "directory."
        ),
    ),
    "src/sase/agent/auto_restart/healer_readopt.py:readopt_claimed": PathPassingReview(
        exemption=(
            "Read-only skip re-check: done.json and agent_meta.json are read "
            "immediately before a held handoff is adopted again; live "
            "recovery writes go through write_recovery."
        ),
    ),
    "src/sase/agent/auto_restart/healer_relaunch_claim.py:relaunch_claimed": PathPassingReview(
        exemption=(
            "Read-only skip re-check: done.json and agent_meta.json are read "
            "immediately before relaunch; live recovery writes go through "
            "write_recovery."
        ),
    ),
    "src/sase/agent/auto_restart/healer_targets.py:_order_targets": PathPassingReview(
        exemption=(
            "Read-only topological sort: waiting.json and agent_meta.json are "
            "inspected only to order pending healer targets."
        ),
    ),
    "src/sase/agent/auto_restart/healer_target_rows.py:_row_from_record": PathPassingReview(
        exemption=(
            "Read-only candidate enumeration: done.json is read to decide "
            "whether an indexed or scanned row is a healer candidate."
        ),
    ),
    "src/sase/agent/auto_restart/healer_targets.py:_target_for_artifacts_dir": PathPassingReview(
        exemption=(
            "Read-only target construction: done.json and agent_meta.json are "
            "read to recover project and agent name for one artifacts dir."
        ),
    ),
    "src/sase/continuation_capture/agent_delta.py:_parent_node_ids": PathPassingReview(
        exemption=(
            "Read-only continuation capture ancestry merge: agent_meta.json is "
            "inspected only to recover already-persisted parent node IDs before "
            "the caller writes a new continuation record."
        ),
    ),
    "src/sase/agents_sync/_publication_state_repair_observations_markers.py:observations_from_artifact_files": PathPassingReview(
        exemption=(
            "Read-only published-state repair: agent_meta.json, done.json, "
            "waiting.json, and pending_question.json are observed to classify "
            "one selected run; no marker is written."
        ),
    ),
    "src/sase/agent/running.py:_read_cl_name_from_artifacts": PathPassingReview(
        exemption=(
            "Read-only kill attribution fallback: marker paths are used only "
            "to recover cl_name from agent metadata, waiting state, or "
            "workflow state."
        ),
    ),
    "src/sase/ace/tui/models/_loaders/_workflow_loaders.py:load_workflow_states": (
        PathPassingReview(
            exemption=(
                "Read-only workflow enrichment: agent_meta.json is read to skip "
                "dead-pid FAILED derivation for agent-session-shell members and to "
                "locate the runner output log for the TUI fallback."
            ),
        )
    ),
    "src/sase/ace/tui/models/_loaders/_meta_enrichment_filesystem_impl.py:enrich_agent_from_meta": PathPassingReview(
        exemption=(
            "Read-only model enrichment: plan_path.json and agent_meta.json are "
            "inspected only to populate display fields on an already discovered "
            "agent row."
        ),
    ),
    (
        "src/sase/ace/tui/actions/agents/_directive_persistence_update.py:"
        "_bind_new_turn_wait_records"
    ): PathPassingReview(
        exemption=(
            "Read-only bind-new-at-apply skip: agent_meta.json and waiting.json "
            "are read only to collect turn names that already have identity "
            "records; bind_wait_target builds in-memory records and live writes "
            "go through _patch_agent_meta / _write_waiting_marker."
        ),
    ),
    (
        "src/sase/ace/tui/models/_loaders/_workflow_loaders.py:"
        "_has_monitored_done_marker"
    ): PathPassingReview(
        exemption=(
            "Read-only settled agent-session-shell check: done.json is inspected only "
            "to test whether its outcome is 'monitored' or 'gated' so the "
            "workflow-state projection can skip the vestigial launch-scaffolding "
            "row."
        ),
    ),
    "src/sase/axe/_chop_lifecycle_completion.py:agent_completion": PathPassingReview(
        exemption=(
            "Read-only chop action finalization: done.json is inspected only "
            "to classify the terminal outcome of a registry-linked agent."
        ),
    ),
    "src/sase/history/chat_fork/clan.py:_format_clan_member": PathPassingReview(
        exemption=(
            "Read-only clan fork context assembly: agent_meta.json and done.json "
            "are inspected only to report member model and outcome metadata."
        ),
    ),
    "src/sase/history/chat_fork/agent_session.py:_format_agent_session_member": PathPassingReview(
        exemption=(
            "Read-only agent-session fork context assembly: agent_meta.json and done.json "
            "are inspected only to report member model and outcome metadata."
        ),
    ),
    "src/sase/history/chat_fork/continuation/_load.py:load_agent_meta": (
        PathPassingReview(
            exemption=(
                "Read-only continuation replay assembly: agent_meta.json is "
                "inspected only to recover continuation parent, intent, checkpoint, "
                "workspace, and node refs, or to decide whether a proc source must "
                "stay an opaque legacy boundary."
            ),
        )
    ),
    "src/sase/agent/names/_lookup_groups.py:_clan_members_from_selection": PathPassingReview(
        exemption=(
            "Read-only clan completion lookup: done.json presence and outcome are "
            "inspected before consulting an exact dismissed-archive fallback."
        ),
    ),
    "src/sase/agent/names/_lookup_groups.py:_session_members_from_selection": PathPassingReview(
        exemption=(
            "Read-only agent-session completion lookup: done.json presence and outcome are "
            "inspected before consulting an exact dismissed-archive fallback."
        ),
    ),
    "src/sase/agent/names/_registry_owners.py:_is_unwritten_claim": PathPassingReview(
        exemption=(
            "Read-only name lookup: agent_meta.json and done.json are inspected only "
            "to tell a claim without metadata from a directory that names an agent."
        ),
    ),
    (
        "src/sase/agent/names/_registry_scan_collectors.py:collect_inflight_claim_entries"
    ): PathPassingReview(
        exemption=(
            "Read-only registry rebuild: agent_meta.json and done.json are inspected "
            "only to decide whether a live claim still holds its name."
        ),
    ),
    (
        "src/sase/agent/names/_wipe_guard.py:session_root_removal_refusal"
    ): PathPassingReview(
        exemption=(
            "Read-only forced-reuse wipe guard: agent_meta.json and done.json are "
            "inspected only to detect an agent-session root in a wipe closure "
            "before any artifact directory is removed."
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
    "src/sase/ace/tui/widgets/artifacts/agents_detail.py:load_agent_detail": (
        PathPassingReview(
            exemption=(
                "Read-only Artifacts Agent pane detail lookup: agent_meta.json "
                "is read only to recover the chat_path shown in the lazy detail "
                "panel, off the shared ArtifactFileCache; no marker is written."
            ),
        )
    ),
    "src/sase/ace/tui/widgets/prompt_panel/_agent_model_pacing.py:queued_model_alias": PathPassingReview(
        exemption=(
            "Read-only Context card enrichment: agent_meta.json is read to learn "
            "whether a queued agent's model reservation is still provisional; no "
            "marker is written."
        ),
    ),
    "src/sase/ace/tui/widgets/decks/record/facts.py:_load_chat_path": (
        PathPassingReview(
            exemption=(
                "Read-only Record Provenance extras lookup: agent_meta.json is "
                "read only to recover the chat_path shown on the Provenance "
                "card, off the shared ArtifactFileCache on the worker thread; "
                "no marker is written."
            ),
        )
    ),
    "src/sase/ace/tui/modals/node_finder_preview_loader.py:_source_paths": (
        PathPassingReview(
            exemption=(
                "Read-only Node Finder preview freshness probe: agent_meta.json "
                "is listed only as an mtime/size source alongside live_reply, "
                "timestamp, and prompt files, stat'd only to detect a changed "
                "preview source; the loader never writes a marker."
            ),
        )
    ),
    "src/sase/core/agent_hold_facade.py:agent_armer_wire_for_artifacts": PathPassingReview(
        exemption=(
            "Read-only hold-armer identity lookup: agent_meta.json is read to "
            "recover the arming agent's name/pid/agent-session/clan, and done.json's "
            "path is only recorded on the wire record for a later existence "
            "check by the liveness prober; no marker is written here."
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
    "src/sase/main/instructions_handler.py:_latest_agent_run": PathPassingReview(
        exemption=(
            "Read-only render preview lookup: agent_meta.json is read only "
            "to return one agent's newest run record for fact derivation; "
            "no marker is written here."
        ),
    ),
    "src/sase/main/instructions_handler.py:_agent_base_facts": PathPassingReview(
        exemption=(
            "Read-only render preview facts: agent_meta.json provider fields "
            "and an optional recorded instruction manifest are read only to "
            "derive preview facts; no marker is written here."
        ),
    ),
    "src/sase/instructions/_readout_build.py:build_readout": (
        PathPassingReview(
            exemption=(
                "Read-only finalization readout: agent_meta.json is read "
                "through the readout read_json helper and done.json is only "
                "probed with is_file() to select and classify recent runs "
                "for the readout table; no marker is written."
            ),
        )
    ),
    "src/sase/instructions/_readout_classify.py:classify_artifact_dir": (
        PathPassingReview(
            exemption=(
                "Read-only readout classification: agent_meta.json is read "
                "through the readout read_json helper only when the caller "
                "supplied no meta, to classify one artifact dir's "
                "declaration and handoff evidence; no marker is written."
            ),
        )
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
    "src/sase/agent/hijack/_preview_recovery.py:_load_recovery_context": PathPassingReview(
        exemption=(
            "Read-only recovery preview: agent_meta.json and done.json are "
            "observed to resolve the predecessor's ledger record; no artifact "
            "marker is written."
        ),
    ),
    "src/sase/agent/hijack/_preview_prompt.py:build_hijack_continuation_prompt": PathPassingReview(
        exemption=(
            "Read-only continuation preparation: raw_prompt.md, agent_meta.json, "
            "the transcript, and fork history are read for prompt assembly; "
            "shadow measurement recording is disabled and no marker is written."
        ),
    ),
    "src/sase/agent/hijack/_preview_prompt.py:validate_hijack_continuation_prompt": PathPassingReview(
        exemption=(
            "Read-only held-state edit validation: agent_meta.json, the transcript, "
            "and fork history are read to validate the prepared prompt; fork-history "
            "measurement recording is disabled and no marker is written."
        ),
    ),
    "src/sase/agent/hijack/_preview_monitor.py:_compose_from_descriptor": PathPassingReview(
        exemption=(
            "Read-only monitor follow-up composition: agent_meta.json, frozen "
            "continuation records, and bounded monitor output are read to assemble "
            "the keep-work prompt; no artifact marker is written."
        ),
    ),
    "src/sase/agent/hijack/recover_subject.py:_load_predecessor_meta": PathPassingReview(
        exemption=(
            "Read-only recovery subject loading: agent_meta.json is read to recover "
            "predecessor identity and inheritance context; no marker is written."
        ),
    ),
    "src/sase/agent/hijack/recover_subject.py:read_predecessor_done_marker": PathPassingReview(
        exemption=(
            "Read-only recovery subject loading: done.json is read to observe the "
            "predecessor outcome and existing recovery state."
        ),
    ),
    "src/sase/agent/hijack/recover_settle.py:gather_recovery_inheritance": PathPassingReview(
        exemption=(
            "Read-only recovery confirmation: predecessor and child metadata, "
            "baseline fingerprints, and repository inventories are observed to "
            "validate inherited state; no marker is written."
        ),
    ),
    "src/sase/agent/hijack/recover_settle.py:_check_predecessor_outcome": PathPassingReview(
        exemption=(
            "Read-only settlement guard: done.json is checked before the ledger "
            "transition so a non-hijack outcome is never rewritten."
        ),
    ),
    "src/sase/agent/hijack/recover_settle.py:_write_predecessor_settlement": PathPassingReview(
        lifecycle_coverage=(
            "Atomically writes the recovery fields to done.json, then refreshes "
            "the Tier 1 artifact index for the same artifacts directory."
        ),
    ),
    "src/sase/agent/hijack/_recovery_successor_bootstrap_observation.py:collect_bootstrap_observation": PathPassingReview(
        exemption=(
            "Read-only child bootstrap audit: agent_meta.json, baseline fingerprints, "
            "and repository inventories are observed before provider execution; "
            "no marker is written."
        ),
    ),
    "src/sase/agent/hijack/_recover_confirm_flow.py:_read_successor_meta": PathPassingReview(
        exemption=(
            "Read-only successor identity observation: the launched child's "
            "agent_meta.json is read for its pid and process_identity token to "
            "pair with the live workspace claim before settlement; a missing or "
            "unreadable meta degrades to an empty mapping and fails closed "
            "downstream. No marker is written."
        ),
    ),
    "src/sase/agent/hijack/_recover_reconcile_observation.py:_read_meta": PathPassingReview(
        exemption=(
            "Read-only reconciliation observation: the reserved successor's "
            "agent_meta.json is read for workspace, lineage, and process "
            "identity evidence; a missing or unreadable meta yields no "
            "successor proof and reconciliation retains custody. No marker "
            "is written."
        ),
    ),
    "src/sase/agent/hijack/recover_reconcile.py:_restore_vacated_workspace_custody": PathPassingReview(
        exemption=(
            "Read-only predecessor identity lookup: done.json and "
            "agent_meta.json supply the claim workflow and cl_name before "
            "the shared custody helper restores a missing held-workspace "
            "claim; no marker is written."
        ),
    ),
    "src/sase/agent/hijack/_release_settle.py:_check_predecessor_outcome": PathPassingReview(
        exemption=(
            "Read-only release settlement guard: done.json is checked before "
            "the ledger transition so a non-hijack outcome is never rewritten."
        ),
    ),
    "src/sase/agent/hijack/recover_reconcile.py:_adopt_proven_successor": PathPassingReview(
        lifecycle_coverage=(
            "Adopts the proven successor: the successor's agent_meta.json "
            "is read only for pid and process_identity evidence, and the "
            "predecessor done.json recovery fields are written through "
            "settle_recovery, which delegates to the reviewed "
            "_write_predecessor_settlement atomic write plus Tier 1 "
            "artifact index refresh."
        ),
    ),
    "src/sase/agent/hijack/_recover_prepare.py:_promote_sessionless_predecessor": PathPassingReview(
        lifecycle_coverage=(
            "Promotes a sessionless predecessor through "
            "promote_agent_to_agent_session, which atomically rewrites "
            "agent_meta.json and refreshes the Tier 1 artifact index; the "
            "local agent_meta.json load is a read-only re-read to resolve "
            "the promoted session base, fail-closed to None so the "
            "no_session refusal is preserved."
        ),
    ),
    "src/sase/history/chat_fork/common.py:fork_source_hijack_status": PathPassingReview(
        exemption=(
            "Read-only transcript framing: done.json is inspected to classify "
            "whether the predecessor was hijacked; no marker is written."
        ),
    ),
    "src/sase/doctor/checks_agent_hijack.py:_load_agent_meta": PathPassingReview(
        exemption=(
            "Read-only doctor check: agent_meta.json is opened only to see "
            "whether the live runner stamped hijack support; no marker is "
            "written."
        ),
    ),
}


def test_tracked_marker_path_passing_sites_are_reviewed() -> None:
    assert _path_passing_contexts() == set(_REVIEWED_PATH_PASSING_CONTEXTS)


def test_reviewed_path_passing_sites_declare_coverage() -> None:
    for context, review in _REVIEWED_PATH_PASSING_CONTEXTS.items():
        kinds = sum(bool(v) for v in (review.lifecycle_coverage, review.exemption))
        assert kinds == 1, context
