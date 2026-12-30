"""Post-admission launch phase for ``run_agent_runner``.

Runs once the agent has cleared dependency and runner-slot admission: claims
the real workspace, prepares repos and markers, then drives the execution loop
in ``axe.run_agent_exec``.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

from sase.agent.bead_cancel import CANCELED_START_OUTCOME
from sase.agent.bead_takeover import consume_bead_takeover_permission
from sase.axe.agent_meta import overlay_live_auto_keys
from sase.axe.runner_lifecycle_phase import mark_lifecycle_phase
from sase.axe.clan_summary_script import (
    POST_WORKSPACE_PREPARATION_ATTEMPT_LABEL,
    resolve_clan_summary_script,
)
from sase.axe.run_agent_directive_clans import metadata_text
from sase.axe.run_agent_directive_metadata import (
    epic_work_environment_from_metadata,
)
from sase.axe.run_agent_exec import AgentExecContext, run_execution_loop
from sase.axe.run_agent_phases import (
    claim_deferred_workspace,
    last_wait_resolution_or_chats,
    persist_refreshed_clan_summary,
    resolve_agent_refs_in_prompt,
    resolve_wait_chat_paths,
)
from sase.axe.run_agent_runner_bead import (
    claim_bead_for_agent_launch,
    closed_bead_launch_notice,
)
from sase.axe.run_agent_runner_bootstrap import RunnerBootstrap
from sase.axe.run_agent_runner_canceled import end_canceled_start
from sase.axe.run_agent_runner_finalize import classify_exec_success
from sase.axe.runner_workspace import WorkspacePreparationError
from sase.axe.run_agent_runner_setup import (
    build_output_variable_namespaces,
    capture_launch_evidence,
    capture_sdd_base_sha,
    prepare_linked_repo_workspaces_if_needed,
    prepare_workspace_if_needed,
    refresh_linked_repos_for_workspace,
    write_agent_meta,
    write_home_running_marker,
)
from sase.axe.run_agent_runner_state import RunnerRunState
from sase.axe.run_agent_runner_strand import (
    StrandRecoveryNotNeededError,
    stand_down,
    strand_recovery,
)
from sase.axe.source_skew import preload_post_gate_modules
from sase.bead.claims import clear_bead_claim_marker
from sase.bead.takeover_messages import takeover_notice
from sase.dev_update.code_swap_lock import code_swap_advisory_reader_lock
from sase.history.multi_agent_prompt import MULTI_AGENT_PROMPT_FILE_ENV
from sase.sdd.store import SddTransientMaterializationError


SETUP_MATERIALIZATION_FAILED_OUTCOME = "setup_materialization_failed"

#: Final workspace-preparation failures (after self-heal and one
#: re-creation attempt) tag the run with this outcome instead of holding the
#: workspace: the agent never ran and anything valuable was rescued, so the
#: workspace is released rather than held as a visible failed run.
SETUP_WORKSPACE_FAILED_OUTCOME = "setup_workspace_failed"


def _prepare_workspace_and_repos(
    state: RunnerRunState,
    bootstrap: RunnerBootstrap,
) -> None:
    """Claim the real workspace (if deferred) and materialize its repos."""
    deferred = bootstrap.deferred_workspace and not state.is_home_mode
    if deferred:
        state.workspace_num, state.workspace_dir = claim_deferred_workspace(
            state.project_file,
            state.project_name,
            state.workflow_name,
            state.cl_name,
            state.artifacts_timestamp,
        )
        bootstrap.agent_meta.update(
            {
                "workspace_dir": state.workspace_dir,
                "workspace_num": state.workspace_num,
            }
        )
        # A toggle made between bootstrap and this claim must survive: the
        # live on-disk auto keys win over this stale in-memory copy.
        overlay_live_auto_keys(state.artifacts_dir, bootstrap.agent_meta)
        write_agent_meta(state.artifacts_dir, bootstrap.agent_meta)

    fresh_sidecar_paths = prepare_workspace_if_needed(
        workspace_dir=state.workspace_dir,
        workspace_num=state.workspace_num,
        cl_name=state.cl_name,
        update_target=state.update_target,
        project_name=state.project_name,
        project_file=state.project_file,
        workflow_name=state.workflow_name,
        artifacts_timestamp=state.artifacts_timestamp,
        is_home_mode=state.is_home_mode,
        retry_handoff=bootstrap.retry_handoff,
    )

    # A deferred claim always rebinds linked repos to the workspace it just
    # took; a direct claim only needs the refresh when it is about to prepare
    # sidecar workspaces for an update target.
    prepares_sidecars = bool(state.update_target) and bootstrap.retry_handoff is None
    needs_refresh = deferred or (prepares_sidecars and not state.is_home_mode)
    if not needs_refresh:
        return

    linked_repo_resolution = refresh_linked_repos_for_workspace(
        project_file=state.project_file,
        workspace_dir=state.workspace_dir,
        workspace_num=state.workspace_num,
        artifacts_dir=state.artifacts_dir,
        agent_meta=bootstrap.agent_meta,
    )
    if prepares_sidecars:
        prepare_linked_repo_workspaces_if_needed(
            resolution=linked_repo_resolution,
            cl_name=state.cl_name,
            primary_workspace_dir=state.workspace_dir,
            workspace_num=state.workspace_num,
            project_name=state.project_name,
            project_file=state.project_file,
            workflow_name=state.workflow_name,
            artifacts_timestamp=state.artifacts_timestamp,
            fresh_sidecar_paths=fresh_sidecar_paths,
        )


def _bind_commit_finalizer_baseline_to_workspace(
    state: RunnerRunState,
    bootstrap: RunnerBootstrap,
) -> None:
    """Rebind the run-start baseline to the checkout the agent will use.

    Deferred imports avoid a module-load cycle between ``sase.axe`` and
    ``sase.llm_provider``. Best-effort: the helper never raises.
    """
    from sase.llm_provider.commit_finalizer_baseline import (
        bind_run_start_baseline_to_workspace,
    )
    from sase.llm_provider.commit_finalizer_config import (
        resolve_finalizer_project_dir,
    )

    bind_run_start_baseline_to_workspace(
        resolve_finalizer_project_dir(),
        state.artifacts_dir,
        inherited=bootstrap.inherited_commit_finalizer_baseline,
    )


def _is_transient_materialization_failure(exc: BaseException) -> bool:
    current: BaseException | None = exc
    while current is not None:
        if isinstance(current, SddTransientMaterializationError):
            return True
        current = current.__cause__ or current.__context__
    return False


def _is_workspace_preparation_failure(exc: BaseException) -> bool:
    """Whether *exc* chains to a ``WorkspacePreparationError``.

    Preparation wraps the error in ``RuntimeError`` (and linked-repo setup
    wraps it again), so walk the chain. A match means self-heal already ran
    and the one re-creation attempt already failed or was ineligible: this is
    a final setup failure, and the workspace must be released, not held.
    """
    current: BaseException | None = exc
    while current is not None:
        if isinstance(current, WorkspacePreparationError):
            return True
        current = current.__cause__ or current.__context__
    return False


def _refresh_clan_summary(
    state: RunnerRunState,
    bootstrap: RunnerBootstrap,
) -> None:
    """Re-resolve the clan summary now that the workspace is prepared."""
    resolution = bootstrap.info.clan_summary_resolution
    if resolution is None:
        return

    summary_environment = {
        **os.environ,
        **epic_work_environment_from_metadata(bootstrap.agent_meta),
    }
    refreshed_clan_summary = resolve_clan_summary_script(
        resolution.script,
        workspace_dir=state.workspace_dir,
        clan_name=resolution.clan_name,
        clan_generation=resolution.clan_generation,
        clan_tribe=resolution.clan_tribe,
        agent_log_path=state.output_path,
        artifacts_dir=state.artifacts_dir,
        attempt_label=POST_WORKSPACE_PREPARATION_ATTEMPT_LABEL,
        environment=summary_environment,
        saved_summary=metadata_text(bootstrap.agent_meta, "clan_summary"),
    )
    if refreshed_clan_summary:
        persist_refreshed_clan_summary(
            state.artifacts_dir,
            bootstrap.agent_meta,
            refreshed_clan_summary,
        )
        try:
            from sase.core.agent_clan_record import (
                clan_attribute_update,
                record_clan_attributes,
            )

            record_clan_attributes(
                {
                    "clan": resolution.clan_name,
                    "generation": resolution.clan_generation,
                    "summary": clan_attribute_update(
                        refreshed_clan_summary,
                        "script",
                        source_identity=state.artifacts_dir,
                    ),
                }
            )
        except Exception:  # noqa: BLE001 - refresh recording is best-effort.
            import logging

            logging.getLogger(__name__).warning(
                "Skipping clan record write for %r after summary refresh",
                resolution.clan_name,
            )


def _promote_bead_claim(
    state: RunnerRunState,
    bootstrap: RunnerBootstrap,
) -> None:
    """Promote this run's bead from a waiting claim to a launched claim."""
    bead_id = bootstrap.info.bead_id
    if bead_id is None:
        return
    if state.agent_name is None:
        raise RuntimeError(
            f"Cannot claim bead '{bead_id}' without a resolved agent name"
        )
    submitted_at = bootstrap.agent_meta.get("launch_submitted_at")
    if not isinstance(submitted_at, str):
        submitted_at = None
    run_id = state.artifacts_timestamp
    from sase.plan_chain import agent_session_value

    raw_session_owner = agent_session_value(bootstrap.agent_meta)
    session_owner = (
        raw_session_owner.strip()
        if isinstance(raw_session_owner, str) and raw_session_owner.strip()
        else None
    )
    lineage = bootstrap.agent_meta.get("escalation_lineage")
    strand_escalation_incident_id = None
    if isinstance(lineage, Mapping) and lineage.get("trigger") == "strand":
        raw_incident_id = lineage.get("incident_id")
        if isinstance(raw_incident_id, str) and raw_incident_id.strip():
            strand_escalation_incident_id = raw_incident_id.strip()
    association = bootstrap.force_reuse_bead_association
    notices: list[str] = []
    issue = claim_bead_for_agent_launch(
        agent_name=state.agent_name,
        bead_id=bead_id,
        workspace_dir=state.workspace_dir,
        workspace_num=state.workspace_num,
        artifacts_dir=state.artifacts_dir,
        project_name=state.project_name,
        force_reuse_prior_owner=(
            None if association is None else association.owner_name
        ),
        session_owner=session_owner,
        strand_escalation_incident_id=strand_escalation_incident_id,
        recovery=strand_recovery(state, bootstrap),
        takeover=consume_bead_takeover_permission(os.environ, bead_id),
        on_takeover=lambda check: notices.append(takeover_notice(check)),
        submitted_at=submitted_at,
        run_id=run_id,
    )
    for notice in notices:
        state.prompt = f"{notice}\n\n{state.prompt}"
    if issue.status.value == "closed":
        bootstrap.agent_meta["bead_launch_disposition"] = "closed_attached"
        bootstrap.agent_meta["bead_launch_prior_closed_at"] = issue.closed_at
        bootstrap.agent_meta["bead_launch_prior_resolution"] = (
            issue.resolution.value if issue.resolution is not None else None
        )
        notice = closed_bead_launch_notice(issue)
        if not state.prompt.startswith(notice):
            state.prompt = f"{notice}\n\n{state.prompt}"
    bootstrap.agent_meta["bead_claim_promoted"] = True
    # The bead-claim promotion must not resurrect auto state an ``A``
    # toggle already stripped from disk.
    overlay_live_auto_keys(state.artifacts_dir, bootstrap.agent_meta)
    write_agent_meta(state.artifacts_dir, bootstrap.agent_meta)
    clear_bead_claim_marker(state.artifacts_dir)
    state.held_bead_claim = None


def _build_exec_context(
    state: RunnerRunState,
    bootstrap: RunnerBootstrap,
    *,
    vcs_tag: str | None,
    wait_chats: list[str],
    wait_context: Any,
    output_variable_namespaces: dict[str, Any],
) -> AgentExecContext:
    return AgentExecContext(
        cl_name=state.cl_name,
        project_file=state.project_file,
        workspace_dir=state.workspace_dir,
        output_path=state.output_path,
        workspace_num=state.workspace_num,
        timestamp=state.timestamp,
        workflow_name=state.workflow_name,
        update_target=state.update_target,
        project_name=state.project_name,
        is_home_mode=state.is_home_mode,
        artifacts_dir=state.artifacts_dir,
        artifacts_timestamp=state.artifacts_timestamp,
        vcs_tag=vcs_tag,
        agent_name=state.agent_name,
        agent_model=state.agent_model,
        agent_llm_provider=state.agent_llm_provider,
        agent_vcs_provider=state.agent_vcs_provider,
        agent_hidden=state.agent_hidden,
        agent_meta=bootstrap.agent_meta,
        local_macros=bootstrap.info.local_macros,
        authored_local_request=state.authored_local_request,
        launch_continuation_segments=tuple(state.launch_continuation_segments),
        multi_agent_prompt_file=os.environ.get(MULTI_AGENT_PROMPT_FILE_ENV),
        wait_chats=wait_chats,
        wait_context=wait_context,
        output_variable_namespaces=output_variable_namespaces,
    )


def launch_agent_run(state: RunnerRunState, bootstrap: RunnerBootstrap) -> None:
    """Prepare the claimed workspace and run the agent execution loop."""
    mark_lifecycle_phase(state.artifacts_dir, "preparing")
    info = bootstrap.info
    try:
        _prepare_workspace_and_repos(state, bootstrap)
    except Exception as exc:
        if _is_transient_materialization_failure(exc):
            state.exec_outcome = SETUP_MATERIALIZATION_FAILED_OUTCOME
        elif _is_workspace_preparation_failure(exc):
            state.exec_outcome = SETUP_WORKSPACE_FAILED_OUTCOME
        raise
    if not state.is_home_mode:
        _bind_commit_finalizer_baseline_to_workspace(state, bootstrap)
    _refresh_clan_summary(state, bootstrap)

    if state.is_home_mode:
        state.running_marker_path = write_home_running_marker(
            artifacts_dir=state.artifacts_dir,
            cl_name=state.cl_name,
            timestamp=state.timestamp,
            prompt=state.prompt,
            agent_model=state.agent_model,
            agent_llm_provider=state.agent_llm_provider,
            agent_vcs_provider=state.agent_vcs_provider,
            workspace_dir=state.workspace_dir,
        )

    wait_chats: list[str] = []
    if bootstrap.has_dependency_wait and info.wait_names:
        wait_chats = resolve_wait_chat_paths(info.wait_names)
    wait_context = last_wait_resolution_or_chats(info.wait_names, wait_chats)

    state.prompt, vcs_tag = resolve_agent_refs_in_prompt(state.prompt)

    output_variable_namespaces = build_output_variable_namespaces(info.wait_names)

    try:
        _promote_bead_claim(state, bootstrap)
    except StrandRecoveryNotNeededError as refusal:
        # The claim read a newer store than the checks before the queue.
        if not end_canceled_start(state, bootstrap, beads_dir=refusal.beads_dir):
            stand_down(state, bootstrap, refusal.reason)
        return

    sdd_base_sha = capture_sdd_base_sha(state.workspace_dir, state.workspace_num)
    if sdd_base_sha:
        bootstrap.agent_meta["sdd_base_sha"] = sdd_base_sha
        # Stale in-memory auto keys must not undo an ``A`` toggle here.
        overlay_live_auto_keys(state.artifacts_dir, bootstrap.agent_meta)
        write_agent_meta(state.artifacts_dir, bootstrap.agent_meta)

    try:
        before_keys = set(bootstrap.agent_meta)
        capture_launch_evidence(state.workspace_dir, bootstrap.agent_meta)
        if set(bootstrap.agent_meta) - before_keys:
            # Launch-evidence capture must not resurrect toggled-off auto.
            overlay_live_auto_keys(state.artifacts_dir, bootstrap.agent_meta)
            write_agent_meta(state.artifacts_dir, bootstrap.agent_meta)
    except Exception:  # noqa: BLE001 - launch evidence is fail-open.
        import logging

        logging.getLogger(__name__).warning(
            "launch evidence capture failed; continuing without it",
            exc_info=True,
        )

    # Everything the post-gate path (accepted plans, commits, notifications)
    # would otherwise import lazily is imported here, before the agent CLI
    # blocks on its first turn. A `sase dev update` landing mid-run then cannot
    # tear a deferred import against modules cached from the old revision.
    preload_post_gate_modules()

    # Advisory only: this never blocks `sase dev update` or the ACE update
    # preview, it just lets both name this runner as live while a swap could
    # still tear a deferred import underneath it.
    advisory_command = (state.agent_name,) if state.agent_name else ()
    with code_swap_advisory_reader_lock(op="agent.runner", command=advisory_command):
        exec_result = run_execution_loop(
            _build_exec_context(
                state,
                bootstrap,
                vcs_tag=vcs_tag,
                wait_chats=wait_chats,
                wait_context=wait_context,
                output_variable_namespaces=output_variable_namespaces,
            ),
            state.prompt,
        )
    state.exec_outcome = exec_result.outcome
    state.success = classify_exec_success(
        success=exec_result.success,
        outcome=state.exec_outcome,
    )
    state.keep_unsaved_work = (
        state.exec_outcome == CANCELED_START_OUTCOME and not state.is_home_mode
    )
    state.saved_path = exec_result.saved_path
    state.diff_path = exec_result.diff_path
    state.markdown_pdf_paths = exec_result.markdown_pdf_paths
    state.markdown_source_count = exec_result.markdown_source_count
    state.image_paths = exec_result.image_paths
    state.video_paths = exec_result.video_paths
    state.current_artifacts_dir = exec_result.current_artifacts_dir
    state.step_output = exec_result.step_output
    exec_workspace_dir = getattr(exec_result, "workspace_dir", None)
    if exec_workspace_dir is not None:
        state.workspace_dir = exec_workspace_dir
    exec_workspace_num = getattr(exec_result, "workspace_num", None)
    if exec_workspace_num is not None:
        state.workspace_num = exec_workspace_num
