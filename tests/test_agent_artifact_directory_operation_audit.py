"""Audit whole-directory operations that may affect agent marker files."""

from __future__ import annotations

from tests._agent_artifact_marker_audit_helpers import (
    _DELETE_INDEX,
    BatchedCoverage,
    DirOpReview,
    _artifact_directory_operation_contexts,
    _context_call_names,
)

_REVIEWED_DIR_OPERATION_CONTEXTS: dict[str, DirOpReview] = {
    "src/sase/ace/tui/bgcmd.py:dismiss_background_command": DirOpReview(
        exemption=(
            "Retired bgcmd slot directory under sase's TUI workspace, not a "
            "tracked agent artifact directory."
        ),
    ),
    "src/sase/agents/cli_artifacts_layout.py:_handle_migrate": DirOpReview(
        exemption=(
            "Moves flat ace-run artifact directories into the sharded physical "
            "layout, rewrites owned marker path fields, writes alias rows, and "
            "rebuilds the artifact index after the batch."
        ),
    ),
    "src/sase/agents/cli_artifacts_layout.py:_handle_rollback": DirOpReview(
        exemption=(
            "Moves sharded ace-run artifact directories back using a migration "
            "manifest, rewrites owned marker path fields, removes alias rows, "
            "and rebuilds the artifact index after the batch."
        ),
    ),
    "src/sase/agents_sync/_git_sync_ops_git.py:ensure_agents_clone": DirOpReview(
        exemption=(
            "Atomically publishes a freshly cloned agents sidecar checkout and "
            "removes only its temporary clone staging directory, not an agent "
            "artifact directory."
        ),
    ),
    "src/sase/agents_sync/purge_local_state.py:_apply_closure": DirOpReview(
        lifecycle_calls=(_DELETE_INDEX,),
    ),
    "src/sase/dev_update/prebuild_producer.py:produce_prebuild": DirOpReview(
        exemption=(
            "Removes only an incomplete Rust prebuild cache staging directory "
            "under SASE_HOME/cache/rust-prebuild, not an agent artifact "
            "directory."
        ),
    ),
    "src/sase/dev_update/prebuild_producer.py:_prune_completed_sets": DirOpReview(
        exemption=(
            "Prunes only completed and temporary Rust prebuild cache sets under "
            "SASE_HOME/cache/rust-prebuild, not agent artifact directories."
        ),
    ),
    "src/sase/agents_sync/v2_io.py:_cleanup_transaction_dirs": DirOpReview(
        exemption=(
            "Atomically promotes validated owner-sharded payload files inside "
            "an agents sidecar and removes only its task-owned staging and "
            "rollback directories, never a local agent artifact directory."
        ),
    ),
    "src/sase/agents_sync/publication_scratch.py:sweep_publication_scratch": DirOpReview(
        exemption=(
            "Removes only root-level .sase-v2-stage-*/.sase-v2-backup-* "
            "publisher apply scratch left in an agents sidecar by an "
            "interrupted v2 payload write, under the publisher lock after "
            "tracked payload files are restored from git; never a local "
            "agent artifact directory."
        ),
    ),
    "src/sase/agent/names/_wipe_execute.py:_remove_artifact_dirs": DirOpReview(
        batched_by=(
            BatchedCoverage(
                caller_context="src/sase/agent/names/_wipe_execute.py:_remove_verified_batch",
                helper_call="_remove_artifact_dirs",
                lifecycle_call=_DELETE_INDEX,
            ),
        ),
    ),
    "src/sase/axe/run_agent_exec_attempts.py:_move_into_tmp": DirOpReview(
        exemption=(
            "Helper for snapshot_attempt: shutil.move relocates live_reply "
            "and attempt-scoped finalizer aggregate files into "
            "attempts/<N>.tmp/. It never touches the tracked marker layer."
        ),
    ),
    "src/sase/axe/run_agent_exec_attempts.py:snapshot_attempt": DirOpReview(
        exemption=(
            "Operates on the attempts/<N>.tmp staging directory: shutil.rmtree "
            "removes a stale tmp dir, shutil.move relocates the live_reply "
            "and finalizer aggregate byproducts into it, and os.rename "
            "promotes it to attempts/<N>/. None of these touch the tracked "
            "marker layer."
        ),
    ),
    "src/sase/bead/attachments/store.py:remove": DirOpReview(
        exemption=(
            "Removes only a content-addressed attachment view directory under "
            "SASE_HOME/attachments/views, not an agent artifact directory."
        ),
    ),
    "src/sase/bead/attachments/lifecycle.py:quarantine_local_object": DirOpReview(
        exemption=(
            "Moves a corrupt content-addressed attachment object into "
            "SASE_HOME/attachments/quarantine and removes only its derived view "
            "directory under SASE_HOME/attachments/views, not an agent artifact "
            "directory."
        ),
    ),
    "src/sase/llm_provider/_plan_utils.py:move_plan_to_sase": DirOpReview(
        exemption=(
            "Moves a submitted scratch plan file into the machine-local "
            "~/.sase/plans/YYYYMM/ archive, not an agent artifact directory."
        ),
    ),
    "src/sase/llm_provider/_codex_home.py:_try_delete_shadow_home": DirOpReview(
        exemption="Shadow CODEX_HOME cache, not an agent artifact directory.",
    ),
    "src/sase/_linked_repo_workspaces.py:_remove_path": DirOpReview(
        exemption=(
            "Removes only host-scoped repository paths under sase/repos or "
            "deferred-delete entries under .sase/trash, not agent artifact "
            "directories."
        ),
    ),
    "src/sase/_linked_repo_workspaces.py:clear_workspace_repos": DirOpReview(
        exemption=(
            "Moves the launch-scoped sase/repos tree into .sase/trash for "
            "detached deletion; neither path is an agent artifact directory."
        ),
    ),
    "src/sase/_linked_repo_workspaces.py:move_aside_for_background_delete": DirOpReview(
        exemption=(
            "Renames a caller-supplied path to a unique same-parent trash sibling "
            "and deletes it in the background. Its callers pass only "
            "numbered-workspace checkouts (corrupt-checkout recovery, "
            "recreate_managed_workspace) or linked-repo clone workspaces, never "
            "an agent artifact directory."
        ),
    ),
    "src/sase/migration_kit/restore.py:_swap_into_place": DirOpReview(
        exemption=(
            "Moves a migration-kit declared source root aside (never deleting "
            "it) and swaps in a staged restore copy from the cutover backup "
            "root; operates only on the kit's declared roots and its own "
            "cutover staging tree outside SASE_HOME, never an agent artifact "
            "directory."
        ),
    ),
    "src/sase/migration_kit/atomic.py:_remove_path": DirOpReview(
        exemption=(
            "Removes only migration-kit temporary staging paths created in the "
            "destination directory for atomic writes and archive copies, not "
            "agent artifact directories."
        ),
    ),
    "src/sase/migration_kit/atomic.py:remove_path": DirOpReview(
        exemption=(
            "Removes only operation-declared residue after the migration driver "
            "has recorded a manifest, passed digest/backup gates, and promoted "
            "an archive copy; import-state artifact cleanup uses the reviewed "
            "purge-local-state path instead."
        ),
    ),
    "src/sase/main/workspace_handler_migration.py:handle_migrate": DirOpReview(
        exemption=(
            "Moves a workspace checkout directory under a managed root, not an "
            "agent artifact directory."
        ),
    ),
    "src/sase/main/workspace_handler_maintenance_cleanup.py:remove_checkout": DirOpReview(
        exemption=(
            "Removes a workspace checkout directory, not an agent artifact directory."
        ),
    ),
    "src/sase/mode_switch/execute.py:_cleanup_failed_clone": DirOpReview(
        exemption=(
            "Removes only a just-created failed dev checkout clone under "
            "update.dev_root, not an agent artifact directory."
        ),
    ),
    "src/sase/notification_gates/command_runner.py:_remove_untrusted_terminal": DirOpReview(
        exemption=(
            "Removes only an untrusted response/cancellation path created inside "
            "a SASE-owned interaction_requests bundle by its command; interaction "
            "bundles are not agent artifact directories."
        ),
    ),
    "src/sase/notification_gates/service_creation.py:_start_gate_creation": DirOpReview(
        exemption=(
            "Compensates an unpublished interaction_requests bundle after gate "
            "creation fails; interaction bundles are not agent artifact directories."
        ),
    ),
    "src/sase/notification_gates/service_creation.py:create_gate": DirOpReview(
        exemption=(
            "Repairs an initializing or failed interaction_requests bundle before "
            "retry; interaction bundles are not agent artifact directories."
        ),
    ),
    "src/sase/notification_gates/service_creation.py:reconcile_gate_creation": DirOpReview(
        exemption=(
            "Clears an interrupted, never-visible interaction_requests bundle "
            "under its creation lock so the same request id can be created "
            "afresh; interaction bundles are not agent artifact directories."
        ),
    ),
    "src/sase/procs/_migration.py:_perform_migration": DirOpReview(
        exemption=(
            "Creates ~/.sase/procs and relocates the legacy ~/.sase/tasks "
            "proc-store launch locks during the one-shot rename migration, not "
            "an agent artifact directory."
        ),
    ),
    "src/sase/procs/_migration.py:_relocate_legacy_logs": DirOpReview(
        exemption=(
            "Moves the legacy ~/.sase/tasks proc-store logs directory under "
            "~/.sase/procs during the one-shot rename migration, not an agent "
            "artifact directory."
        ),
    ),
    "src/sase/sdd/_store_adoption.py:cleanup_staging": DirOpReview(
        exemption=(
            "Removes only provider-owned SDD materialization staging and recovery "
            "paths under a workspace's .sase directory, not agent artifact "
            "directories."
        ),
    ),
    "src/sase/sdd/_bead_adoption.py:_copy_bead_state": DirOpReview(
        exemption=(
            "Replaces only matching entries while importing the plans-owned bead "
            "store into its dedicated sidecar, not agent artifact directories."
        ),
    ),
    "src/sase/sdd/_bead_adoption.py:cleanup_plans_bead_state": DirOpReview(
        exemption=(
            "Removes only the legacy plans-sidecar bead-store directory after the "
            "dedicated beads sidecar becomes authoritative, not agent artifacts."
        ),
    ),
    "src/sase/sdd/_store_clone_common.py:remove_partial_sdd_clone": DirOpReview(
        exemption=(
            "Removes only partial output between or after failed sidecar git clone "
            "attempts at the workspace-local repository target, not an agent "
            "artifact directory."
        ),
    ),
    "src/sase/sdd/_store_clone_transaction.py:_remove_clone_stage_path": DirOpReview(
        exemption=(
            "Removes only abandoned or completed SDD clone staging entries under "
            "the hidden sidecar clone staging container, not an agent artifact "
            "directory."
        ),
    ),
    "src/sase/sdd/_store_link.py:_replace_workspace_sdd_clone": DirOpReview(
        exemption=(
            "Removes only the recovery copy left after atomically replacing a "
            "workspace-local SDD sidecar clone, not an agent artifact directory."
        ),
    ),
    "src/sase/scripts/_bead_task_triage_gates.py:reap_settled_bundles": DirOpReview(
        exemption=(
            "Reaps only settled, owned interaction-request bundles under the "
            "automation gate-kind directories while holding each bundle's "
            "creation lock; these are not agent artifact directories."
        ),
    ),
    "src/sase/sudo/execution_handoff.py:cleanup_handoff": DirOpReview(
        exemption=(
            "Deletes only a user-owned sudo executor handoff directory under "
            "SASE_HOME/sudo/exec after ownership and containment checks, not "
            "an agent artifact directory."
        ),
    ),
    "src/sase/main/project_handler_lifecycle.py:delete_project_locked": DirOpReview(
        exemption=(
            "Deletes the entire SASE project state directory only after blocking "
            "live RUNNING claims and live artifact markers; project-local "
            "artifacts and indexes are removed together with the project state."
        ),
    ),
    "src/sase/main/repo_open_external.py:_remove_clone_staging_path": DirOpReview(
        exemption=(
            "Removes only a just-created external-repo clone staging path under "
            "the host workspace's sase/repos/external tree, not an agent artifact "
            "directory."
        ),
    ),
    "src/sase/workspace_provider/_git_mirror_git.py:_seed_bare_mirror": DirOpReview(
        exemption=(
            "Removes only this attempt's uniquely named bare-mirror staging "
            "directory under the per-host Git mirror cache root after a failed "
            "or alternates-bearing seed clone, not an agent artifact directory."
        ),
    ),
    "src/sase/workspace_provider/_git_mirror_git.py:create_bare_mirror": DirOpReview(
        exemption=(
            "Publishes the freshly fetched bare mirror under its cache key and "
            "removes only its unique staging directory on failure."
        ),
    ),
    "src/sase/workspace_provider/_git_mirror_git.py:serve_clone": DirOpReview(
        exemption=(
            "Removes the just-created workspace clone if Git unexpectedly "
            "configured alternates in its object store."
        ),
    ),
    "src/sase/workspace_provider/git_mirror_cache_maintenance.py:_remove_contained_mirror": DirOpReview(
        exemption=(
            "Moves a locked, contained mirror into the cache root's .evicted "
            "directory for deletion and attempts to restore it on failure."
        ),
    ),
    "src/sase/workspace_provider/_utils_checkout_clone.py:_remove_corrupt_checkout": DirOpReview(
        exemption=(
            "Rescues the sidecar clones of a corrupt numbered workspace checkout, "
            "then moves the checkout aside for background deletion, falling back "
            "to rmtree. That is a workspace checkout, not an agent artifact "
            "directory."
        ),
    ),
    "src/sase/workspace_provider/_utils_git.py:abort_in_progress_git_operations": (
        DirOpReview(
            exemption=(
                "Removes only known in-progress-operation marker paths inside "
                "the repository's own git dir (rebase-merge, MERGE_HEAD, ...) "
                "and finishes with git reset --hard HEAD; git control files, "
                "never an agent artifact directory."
            ),
        )
    ),
    "src/sase/workspace_provider/_rescue_store.py:_quarantine_directory": DirOpReview(
        exemption=(
            "Moves a sidecar clone aside into a rescue-store entry with "
            "os.rename and removes only its own freshly created entry dir "
            "when the move fails; never an agent artifact directory."
        ),
    ),
    "src/sase/workspace_provider/_rescue_store.py:_reap_rescue_entries": DirOpReview(
        exemption=(
            "Deletes only aged rescue-store entries (bundles/patches older "
            "than 30 days, quarantines older than 7 days); never an agent "
            "artifact directory."
        ),
    ),
    "src/sase/workspace_provider/_rescue_git.py:_rescue_git_repo_body": DirOpReview(
        exemption=(
            "Removes only its own freshly created, still-empty rescue entry "
            "dir when bundling finds nothing worth preserving; never an agent "
            "artifact directory."
        ),
    ),
    "src/sase/workspace_provider/_rescue_in_place.py:settle_in_place_move": DirOpReview(
        exemption=(
            "Deletes only the rescue-store entry its own preserve call created, "
            "after Git proves the bundled commits are still reachable in the "
            "checkout; never an agent artifact directory."
        ),
    ),
    "src/sase/workspace_provider/reset_replay.py:_clear_owned_paths": DirOpReview(
        exemption=(
            "Clears only caller-supplied generated paths after reset-and-replay "
            "has authorized a live leased checkout; every path is refused unless "
            "it resolves under that leased checkout, so it never clears primary "
            "or local agent artifact directories outside the lease."
        ),
    ),
    "src/sase/workspace_provider/_snapshot_restore.py:_clear_worktree": DirOpReview(
        exemption=(
            "Clears the disposable destination checkout before snapshot restore, "
            "preserving its .git entry and unlinking symlinks instead of following "
            "them. The destination is not the source checkout or an agent artifact "
            "directory."
        ),
    ),
    "src/sase/workspace_provider/_snapshot_restore.py:_restore_operation_markers": DirOpReview(
        exemption=(
            "Replaces only the allowlisted Git operation-state directories under "
            "the disposable destination's resolved git dir, then copies captured "
            "operation state there. These are Git metadata, not agent artifact "
            "directories."
        ),
    ),
    "src/sase/workspace_provider/_snapshot_capture_payload.py:_cleanup_capture_temps": DirOpReview(
        exemption=(
            "Removes only the snapshot's private object staging directory and "
            "unlinks its .tmp-* payload files; the rescue directory is uniquely "
            "allocated for this capture and is not an agent artifact directory."
        ),
    ),
    "src/sase/workspace_provider/_snapshot_capture_payload_objects.py:verify_pack": DirOpReview(
        exemption=(
            "Creates a throwaway bare Git repository inside this capture's unique "
            "rescue directory, verifies the pack there, and removes only that "
            "verification repository in finally; it never touches agent artifacts."
        ),
    ),
    "src/sase/workspace_provider/_snapshot_capture_source.py:_discard_incomplete": DirOpReview(
        exemption=(
            "Removes only rescue directories recorded as allocated by the current "
            "snapshot attempt after capture failed; successful snapshots clear the "
            "allocation list and are retained."
        ),
    ),
    "src/sase/workflows/commit/rebase_gate_execution.py:remove": DirOpReview(
        exemption=(
            "Removes only the rebase gate runner's private tempfile.mkdtemp "
            "directory containing one invocation's context and result JSON, "
            "not an agent artifact directory."
        ),
    ),
    "src/sase/gate_turn/staged_contract.py:_remove_snapshot_dir": DirOpReview(
        exemption=(
            "Removes only one staged gate snapshot directory under "
            "artifacts_dir/.sase_gate_staged_resources/<staged_id>, created "
            "by prepare_staged_gate for that stage; it never removes the "
            "agent artifact directory itself or tracked marker files."
        ),
    ),
}


def test_artifact_directory_operation_sites_are_reviewed() -> None:
    assert set(_artifact_directory_operation_contexts()) == set(
        _REVIEWED_DIR_OPERATION_CONTEXTS
    )


def test_reviewed_dir_operation_sites_declare_coverage() -> None:
    for context, review in _REVIEWED_DIR_OPERATION_CONTEXTS.items():
        kinds = sum(
            bool(kind)
            for kind in (
                review.lifecycle_calls,
                review.batched_by,
                review.delegated,
                review.exemption,
            )
        )
        assert kinds == 1, context

        for coverage in review.batched_by:
            caller_calls = _context_call_names(coverage.caller_context)
            assert coverage.helper_call in caller_calls, coverage
            assert coverage.lifecycle_call in caller_calls, coverage

        if review.delegated is not None:
            caller_calls = _context_call_names(review.delegated.caller_context)
            assert review.delegated.helper_call in caller_calls, review.delegated

        if review.exemption:
            assert review.exemption.strip(), context
