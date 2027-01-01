"""Reviewed marker path-passing sites in the ``sase.agent`` package."""

from __future__ import annotations

from tests._agent_artifact_marker_audit_helpers import PathPassingReview

REVIEWED_AGENT_CONTEXTS: dict[str, PathPassingReview] = {
    "src/sase/agent/_agent_session_promotion.py:promote_agent_to_agent_session": PathPassingReview(
        lifecycle_coverage=(
            "Atomically rewrites agent_meta.json and immediately refreshes the "
            "Tier 1 artifact index for the same artifacts directory."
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
    "src/sase/agent/running.py:_read_cl_name_from_artifacts": PathPassingReview(
        exemption=(
            "Read-only kill attribution fallback: marker paths are used only "
            "to recover cl_name from agent metadata, waiting state, or "
            "workflow state."
        ),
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
}
