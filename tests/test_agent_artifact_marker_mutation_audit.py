"""Audit mutation sites for Tier 1-projected agent markers.

Fail-closed AST audit for functions that contain a tracked marker filename
literal and a direct mutation call. Every reviewed entry must declare exactly
one coverage shape: direct lifecycle calls, batched lifecycle coverage,
delegation to another reviewed context, or an exemption.

Lifecycle helpers are exported by
``src/sase/core/agent_artifact_index_lifecycle.py`` and are the only authorized
way to keep the Tier 1 SQLite index in sync with a marker mutation:

- ``update_agent_artifact_index_for_marker_mutation``
- ``upsert_agent_artifact_index_artifacts``
- ``delete_agent_artifact_index_artifacts``
- ``sync_dismissed_agent_artifact_index``
"""

from __future__ import annotations

import pytest

from tests._agent_artifact_marker_audit_helpers import (
    _DELETE_INDEX,
    _DELETE_INDEX_BOUNDED,
    _UPDATE_INDEX,
    _UPSERT_INDEX,
    BatchedCoverage,
    ContextInfo,
    DelegatedCoverage,
    Review,
    _context_call_names,
    _has_lifecycle_coverage,
    _marker_mutation_contexts,
)

_REVIEWED_MARKER_MUTATION_CONTEXTS: dict[str, Review] = {
    (
        "src/sase/ace/tui/actions/agents/_directive_persistence_update.py:"
        "_patch_agent_meta"
    ): Review(
        mutation_calls=("write_json_file",),
        lifecycle_calls=(_UPDATE_INDEX,),
    ),
    (
        "src/sase/ace/tui/actions/agents/_directive_persistence_update.py:"
        "_write_waiting_marker"
    ): Review(
        mutation_calls=("write_json_file",),
        lifecycle_calls=(_UPDATE_INDEX,),
    ),
    (
        "src/sase/ace/tui/actions/agents/_directive_persistence_urgency.py:_save_level"
    ): Review(
        mutation_calls=("write_json_file",),
        batched_by=(
            BatchedCoverage(
                caller_context=(
                    "src/sase/ace/tui/actions/agents/"
                    "_directive_persistence_urgency.py:pick_turn_urgency"
                ),
                helper_call="_save_level",
                lifecycle_call=_UPDATE_INDEX,
            ),
        ),
    ),
    (
        "src/sase/ace/tui/actions/agents/_directive_persistence_urgency.py:"
        "_mark_queued_turn"
    ): Review(
        mutation_calls=("write_json_file",),
        batched_by=(
            BatchedCoverage(
                caller_context=(
                    "src/sase/ace/tui/actions/agents/"
                    "_directive_persistence_urgency.py:pick_turn_urgency"
                ),
                helper_call="_mark_queued_turn",
                lifecycle_call=_UPDATE_INDEX,
            ),
        ),
    ),
    "src/sase/ace/tui/actions/agents/_directive_persistence_autonomy.py:persist_autonomy_toggle": Review(
        mutation_calls=("write_json_file",),
        lifecycle_calls=(_UPDATE_INDEX,),
    ),
    "src/sase/ace/tui/actions/agents/_killing_utils.py:delete_agent_artifacts": Review(
        mutation_calls=("unlink",),
        lifecycle_calls=(_DELETE_INDEX, _DELETE_INDEX_BOUNDED),
    ),
    (
        "src/sase/ace/tui/actions/agents/_killing_utils.py:"
        "_resolve_waiters_before_artifact_delete"
    ): Review(
        mutation_calls=("open", "dump", "open", "dump"),
        lifecycle_calls=(_UPDATE_INDEX,),
    ),
    (
        "src/sase/ace/tui/actions/agents/_notification_plan_persistence.py:"
        "persist_plan_approved"
    ): Review(
        mutation_calls=("open", "dump"),
        lifecycle_calls=(_UPDATE_INDEX,),
    ),
    (
        "src/sase/ace/tui/actions/agents/_revive_artifacts.py:_restore_agent_artifacts"
    ): Review(
        mutation_calls=("write_text", "write_text", "write_text", "write_text"),
        batched_by=(
            BatchedCoverage(
                caller_context=(
                    "src/sase/ace/tui/actions/agents/"
                    "_revive_execution.py:_do_revive_agent"
                ),
                helper_call="_restore_agent_artifacts",
                lifecycle_call=_UPSERT_INDEX,
            ),
            BatchedCoverage(
                caller_context=(
                    "src/sase/ace/tui/actions/agents/"
                    "_revive_execution.py:_do_revive_agents"
                ),
                helper_call="_restore_agent_artifacts",
                lifecycle_call=_UPSERT_INDEX,
            ),
        ),
    ),
    "src/sase/ace/tui/actions/agents/_revive_artifacts.py:_restore_agent_meta": Review(
        mutation_calls=("write_text",),
        delegated=DelegatedCoverage(
            caller_context=(
                "src/sase/ace/tui/actions/agents/_revive_artifacts.py:"
                "_restore_agent_artifacts"
            ),
            helper_call="_restore_agent_meta",
            coverage_context=(
                "src/sase/ace/tui/actions/agents/_revive_artifacts.py:"
                "_restore_agent_artifacts"
            ),
        ),
    ),
    (
        "src/sase/ace/tui/models/_loaders/_running_loaders.py:"
        "_release_stale_running_home_marker"
    ): Review(
        mutation_calls=("unlink",),
        lifecycle_calls=(_UPDATE_INDEX,),
    ),
    (
        "src/sase/ace/tui/models/_loaders/_compact_running_loaders.py:"
        "_release_stale_compact_running_home_marker"
    ): Review(
        mutation_calls=("unlink",),
        lifecycle_calls=(_UPDATE_INDEX,),
    ),
    "src/sase/agent/ending_marker.py:keep_ending": Review(
        mutation_calls=("write_json_marker_atomic",),
        exemption=(
            "Writes run_ending.json, which the Tier 1 scan does not project; "
            "agent_meta.json and done.json are only read."
        ),
    ),
    "src/sase/agent/names/_migration.py:_rewrite_artifact_json_files": Review(
        mutation_calls=("_write_json_file", "_write_json_file"),
        batched_by=(
            BatchedCoverage(
                caller_context=(
                    "src/sase/agent/names/_migration.py:"
                    "run_historical_auto_name_migration"
                ),
                helper_call="_rewrite_artifact_json_files",
                lifecycle_call=_UPSERT_INDEX,
            ),
        ),
    ),
    "src/sase/agent/names/_wipe_execute.py:_release_artifact_workspace": Review(
        mutation_calls=("unlink",),
        lifecycle_calls=(_UPDATE_INDEX,),
    ),
    "src/sase/agent/_restart_recovery.py:_write_recovery_files": Review(
        mutation_calls=(
            "copy2",
            "write_text",
            "write_text",
            "write_text",
            "copy2",
            "write_text",
            "write_text",
        ),
        exemption=(
            "Writes a recovery snapshot under ~/.sase/restarts, including a "
            "copy of agent_meta.json; the live artifact tree is not rewritten "
            "and is not Tier 1 indexed from this context."
        ),
    ),
    "src/sase/agent/auto_restart/_healer_relaunch_evidence.py:write_evidence": Review(
        mutation_calls=("write_text", "write_text"),
        exemption=(
            "Copies done.json (and other evidence) into the auto-restart "
            "ledger evidence directory under ~/.sase/agent_auto_restart/; the "
            "live artifact tree is not rewritten and is not Tier 1 indexed "
            "from this context."
        ),
    ),
    "src/sase/agent/running.py:_remove_agent_state_markers": Review(
        mutation_calls=("unlink",),
        lifecycle_calls=(_UPDATE_INDEX,),
    ),
    "src/sase/axe/run_agent_directives_extract.py:extract_directives_and_write_meta": Review(
        mutation_calls=("unlink",),
        delegated=DelegatedCoverage(
            caller_context=(
                "src/sase/axe/run_agent_directives_extract.py:extract_directives_and_write_meta"
            ),
            helper_call="write_agent_meta",
            coverage_context="src/sase/axe/agent_meta.py:write_agent_meta_atomic",
        ),
    ),
    "src/sase/axe/agent_meta.py:write_agent_meta_atomic": Review(
        mutation_calls=("mkstemp", "dump", "os.replace", "unlink"),
        lifecycle_calls=(_UPDATE_INDEX,),
    ),
    "src/sase/axe/run_agent_exec_markers.py:write_done_marker_and_update_index": Review(
        mutation_calls=("write_json_marker_atomic",),
        lifecycle_calls=(_UPDATE_INDEX,),
    ),
    "src/sase/axe/run_agent_exec_markers.py:update_workflow_pdf_status": Review(
        mutation_calls=("open", "dump"),
        lifecycle_calls=(_UPDATE_INDEX,),
    ),
    "src/sase/axe/run_agent_exec_markers.py:clear_workflow_pdf_activity": Review(
        mutation_calls=("open", "dump"),
        lifecycle_calls=(_UPDATE_INDEX,),
    ),
    "src/sase/axe/run_agent_exec_plan_artifacts.py:write_plan_path_artifact": Review(
        mutation_calls=("open", "dump"),
        lifecycle_calls=(_UPDATE_INDEX,),
    ),
    "src/sase/axe/run_agent_helpers_handoff.py:normalize_handoff_interruption_state": Review(
        mutation_calls=("open", "dump", "open", "dump"),
        lifecycle_calls=(_UPDATE_INDEX,),
    ),
    "src/sase/axe/run_agent_helpers_handoff.py:finalize_handoff_artifacts_as_completed": Review(
        mutation_calls=("open", "dump", "open", "dump"),
        lifecycle_calls=(_UPDATE_INDEX,),
    ),
    "src/sase/axe/run_agent_helpers_handoff.py:update_step_marker_chat_path": Review(
        mutation_calls=("open", "dump"),
        lifecycle_calls=(_UPDATE_INDEX,),
    ),
    "src/sase/axe/run_agent_helpers_artifacts.py:create_followup_artifacts": Review(
        mutation_calls=("open", "dump"),
        lifecycle_calls=(_UPDATE_INDEX,),
    ),
    "src/sase/axe/run_agent_runner_finalize.py:write_error_done_marker": Review(
        mutation_calls=("write_json_marker_atomic",),
        lifecycle_calls=(_UPDATE_INDEX,),
    ),
    "src/sase/axe/run_agent_runner_setup_meta.py:setup_artifacts_directory": Review(
        mutation_calls=("open", "dump"),
        lifecycle_calls=(_UPDATE_INDEX,),
    ),
    "src/sase/axe/run_agent_runner_setup_meta.py:write_home_running_marker": Review(
        mutation_calls=("open", "dump"),
        lifecycle_calls=(_UPDATE_INDEX,),
    ),
    "src/sase/axe/run_agent_wait_markers.py:write_waiting_marker": Review(
        mutation_calls=("write_json_marker_atomic",),
        lifecycle_calls=(_UPDATE_INDEX,),
    ),
    "src/sase/axe/run_agent_wait_markers.py:update_waiting_marker": Review(
        mutation_calls=("write_json_marker_atomic",),
        lifecycle_calls=(_UPDATE_INDEX,),
    ),
    "src/sase/axe/run_agent_wait_markers.py:_replace_waiting_marker": Review(
        mutation_calls=("mkstemp", "dump", "os.replace", "unlink", "unlink"),
        batched_by=(
            BatchedCoverage(
                caller_context=(
                    "src/sase/axe/run_agent_wait_markers.py:"
                    "withdraw_wait_for_bead_cancel"
                ),
                helper_call="_replace_waiting_marker",
                lifecycle_call=_UPDATE_INDEX,
            ),
        ),
    ),
    "src/sase/axe/run_agent_wait_markers.py:remove_finished_wait": Review(
        mutation_calls=("unlink", "unlink"),
        lifecycle_calls=(_UPDATE_INDEX,),
    ),
    "src/sase/agent/bead_stop/settle.py:record_stopped": Review(
        mutation_calls=("unlink",),
        lifecycle_calls=(_UPDATE_INDEX,),
    ),
    "src/sase/ace/scheduler/_stale_running_cut_off.py:_settle": Review(
        mutation_calls=("unlink",),
        lifecycle_calls=(_UPDATE_INDEX,),
    ),
    "src/sase/axe/run_agent_wait_ready.py:read_ready_result": Review(
        mutation_calls=("unlink",),
        exemption=(
            "Reads waiting.json to honor hijack cancellation but only removes "
            "stale ready.json, an unprojected rendezvous marker; no indexed "
            "marker is mutated."
        ),
    ),
    "src/sase/axe/run_agent_wait_markers.py:publish_ready_marker": Review(
        mutation_calls=("mkstemp", "dump", "os.replace", "unlink"),
        exemption=(
            "Publishes the unprojected ready.json rendezvous marker via a "
            "temp file plus no-clobber os.link; the Tier 1 scan projects a "
            "fixed marker set (agent_scan_wire.py) that excludes ready.json, "
            "and waiting.json is only read, never mutated, so "
            "no index refresh is required."
        ),
    ),
    (
        "src/sase/core/wait_dependency_resolution/_epic_follow_release.py:"
        "apply_wait_epic_follow_patch"
    ): Review(
        mutation_calls=("mkstemp", "dump", "os.replace", "unlink"),
        lifecycle_calls=(_UPDATE_INDEX,),
    ),
    "src/sase/axe/run_agent_wait_markers.py:remove_waiting_marker": Review(
        mutation_calls=("unlink",),
        lifecycle_calls=(_UPDATE_INDEX,),
    ),
    "src/sase/axe/run_agent_wait.py:_remove_wait_markers": Review(
        mutation_calls=("unlink",),
        lifecycle_calls=(_UPDATE_INDEX,),
    ),
    "src/sase/axe/run_agent_wait.py:_discard_finished_wait_markers": Review(
        mutation_calls=("unlink",),
        exemption=(
            "Unlinks only ready.json, an unprojected rendezvous marker, and "
            "keeps the queue marker that it reads from waiting.json. A "
            "leftover dependency marker goes through _remove_wait_markers, "
            "which refreshes the index."
        ),
    ),
    "src/sase/axe/_run_agent_runner_killed_wait.py:restore_killed_lean_wait_state": Review(
        mutation_calls=("unlink",),
        lifecycle_calls=(_UPDATE_INDEX,),
    ),
    "src/sase/axe/runner_artifacts.py:write_done_marker": Review(
        mutation_calls=("open", "dump"),
        lifecycle_calls=(_UPDATE_INDEX,),
    ),
    "src/sase/turns/settlement.py:finalize_turn_workflow_state": Review(
        mutation_calls=("dump",),
        lifecycle_calls=(_UPDATE_INDEX,),
    ),
    "src/sase/plan_approval_actions.py:_write_plan_action_metadata": Review(
        mutation_calls=("write_text",),
        lifecycle_calls=(_UPDATE_INDEX,),
    ),
    "src/sase/macro/workflow_executor.py:_save_state": Review(
        mutation_calls=("open", "dump"),
        lifecycle_calls=(_UPDATE_INDEX,),
    ),
    "src/sase/macro/workflow_executor.py:_save_prompt_step_marker": Review(
        mutation_calls=("open", "dump"),
        lifecycle_calls=(_UPDATE_INDEX,),
    ),
    "src/sase/macro/workflow_runner_execute.py:_write_failed_workflow_state": Review(
        mutation_calls=("open", "dump"),
        lifecycle_calls=(_UPDATE_INDEX,),
    ),
}


@pytest.fixture(scope="module")
def _marker_context_snapshot() -> tuple[tuple[str, ContextInfo], ...]:
    return tuple(_marker_mutation_contexts().items())


@pytest.fixture
def marker_contexts(
    _marker_context_snapshot: tuple[tuple[str, ContextInfo], ...],
) -> dict[str, ContextInfo]:
    return dict(_marker_context_snapshot)


def test_tracked_marker_mutation_sites_are_reviewed(
    marker_contexts: dict[str, ContextInfo],
) -> None:
    assert set(marker_contexts) == set(_REVIEWED_MARKER_MUTATION_CONTEXTS)


def test_reviewed_marker_mutation_sites_match_expected_mutations(
    marker_contexts: dict[str, ContextInfo],
) -> None:
    expected = {
        context: review.mutation_calls
        for context, review in _REVIEWED_MARKER_MUTATION_CONTEXTS.items()
    }
    actual = {
        context: info.mutation_calls
        for context, info in marker_contexts.items()
        if context in _REVIEWED_MARKER_MUTATION_CONTEXTS
    }
    assert actual == expected


def test_reviewed_marker_mutation_sites_declare_lifecycle_coverage(
    marker_contexts: dict[str, ContextInfo],
) -> None:
    for context, review in _REVIEWED_MARKER_MUTATION_CONTEXTS.items():
        coverage_kinds = sum(
            bool(kind)
            for kind in (
                review.lifecycle_calls,
                review.batched_by,
                review.delegated,
                review.exemption,
            )
        )
        assert coverage_kinds == 1, context

        if review.lifecycle_calls:
            missing = set(review.lifecycle_calls) - set(
                marker_contexts[context].lifecycle_calls
            )
            assert not missing, f"{context} is missing lifecycle calls: {missing}"

        for coverage in review.batched_by:
            caller_calls = _context_call_names(coverage.caller_context)
            assert coverage.helper_call in caller_calls, coverage
            assert coverage.lifecycle_call in caller_calls, coverage

        if review.delegated is not None:
            caller_calls = _context_call_names(review.delegated.caller_context)
            assert review.delegated.helper_call in caller_calls, review.delegated
            coverage_review = _REVIEWED_MARKER_MUTATION_CONTEXTS[
                review.delegated.coverage_context
            ]
            assert _has_lifecycle_coverage(coverage_review), review.delegated

        if review.exemption:
            assert review.exemption.strip(), context
