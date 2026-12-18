"""Publish canonical prompt documents and their captured bytes."""

from __future__ import annotations

from dataclasses import dataclass
import logging
import os
from pathlib import Path
import subprocess

from sase._interruptions import PublicationDrainTimedOut
from sase.agents_sync.git import GitRunner, run_git
from sase.agents_sync.models import ProjectTarget
from sase.agents_sync.prompt_archive.git_ops import (
    clean_prompt_archive_worktree as _clean_prompt_archive_worktree,
    commit_prompt_archive_if_dirty as _commit_prompt_archive_if_dirty,
    publish_pending_archive_objects as _publish_pending_archive_objects,
)
from sase.agents_sync.prompt_archive.preparation import (
    PreparedPromptArchive,
    hosted_resolver as _hosted_resolver,
    prepare_prompt_archive as _prepare_prompt_archive,
    repository_roots as _repository_roots,
)
from sase.agents_sync.publication_outbox import (
    AgentPublicationOutboxItem,
    enqueue_agent_publication,
)
from sase.agents_sync.publication_hoods import publication_hood
from sase.agents_sync.referenced_by_outbox import (
    ReferencedByOutboxItem,
    enqueue_referenced_by_request,
)
from sase.agents_sync.targets import resolve_sync_targets
from sase.config import require_agent_owner_identity
from sase.core.agent_identity_facade import (
    AgentIdentitySnapshot,
    globalize_owned_agent_name,
    normalize_agent_archive_name,
    normalize_owned_agent_name,
)
from sase.sase_agent import sase_agent_ref_for_turn


log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class PromptArchivePublicationOutcome:
    """Best-effort result for one archive publication attempt."""

    published: bool = False
    queued: bool = False
    prompt_path: Path | None = None
    skip_reason: str | None = None
    error: str | None = None
    protection_status: str | None = None


def publish_prompt_archive(
    agent_name: str,
    primary_revision: str,
    *,
    project: str | None = None,
    commit_cwd: Path | str,
    agent_artifacts_dir: Path | str | None = None,
    prompt_content: str | None = None,
    plan_ref: str | None = None,
    prompt_name: str | None = None,
    yyyymm: str | None = None,
    git_runner: GitRunner = run_git,
    lock_timeout_seconds: float | None = None,
    cites_event_run_id: str | None = None,
    fulfillment_scope: str | None = None,
) -> PromptArchivePublicationOutcome:
    """Publish one run's prompt without crossing the primary commit boundary."""

    try:
        return _publish_prompt_archive(
            agent_name,
            primary_revision,
            project=project,
            commit_cwd=Path(commit_cwd).resolve(strict=False),
            agent_artifacts_dir=agent_artifacts_dir,
            prompt_content=prompt_content,
            plan_ref=plan_ref,
            prompt_name=prompt_name,
            yyyymm=yyyymm,
            git_runner=git_runner,
            lock_timeout_seconds=lock_timeout_seconds,
            cites_event_run_id=cites_event_run_id,
            fulfillment_scope=fulfillment_scope,
        )
    except PublicationDrainTimedOut:
        raise
    except Exception as exc:  # noqa: BLE001 - auxiliary publication boundary.
        return PromptArchivePublicationOutcome(error=str(exc) or type(exc).__name__)


def _publish_prompt_archive(
    agent_name: str,
    primary_revision: str,
    *,
    project: str | None,
    commit_cwd: Path,
    agent_artifacts_dir: Path | str | None,
    prompt_content: str | None,
    plan_ref: str | None,
    prompt_name: str | None,
    yyyymm: str | None,
    git_runner: GitRunner,
    lock_timeout_seconds: float | None,
    cites_event_run_id: str | None,
    fulfillment_scope: str | None,
) -> PromptArchivePublicationOutcome:
    from sase.agents_sync.commit_publication import resolve_publication_project_key

    publication_scope = _resolved_fulfillment_scope(fulfillment_scope, commit_cwd)
    selector = project or resolve_publication_project_key(
        commit_cwd,
        git_runner=git_runner,
    )
    if not selector:
        return PromptArchivePublicationOutcome(
            skip_reason="repository does not map to a SASE project"
        )
    selection = resolve_sync_targets((selector,))
    if len(selection.targets) != 1:
        outcome = selection.outcomes[0] if selection.outcomes else None
        detail = (
            (outcome.skip_reason or outcome.error) if outcome is not None else None
        ) or "agents target is unavailable"
        return PromptArchivePublicationOutcome(skip_reason=detail)
    target = selection.targets[0]

    artifacts_dir = _agent_artifacts_dir(agent_artifacts_dir)
    from sase.agents_sync.prompt_archive.source import first_prompt_source_dir

    source_dir = (
        None if artifacts_dir is None else first_prompt_source_dir(artifacts_dir)
    )
    if source_dir is None:
        return PromptArchivePublicationOutcome(
            skip_reason="agent raw_prompt.md is unavailable"
        )

    owner = require_agent_owner_identity()
    identity = AgentIdentitySnapshot(owner)
    local_agent = normalize_agent_archive_name(
        normalize_owned_agent_name(agent_name, identity)
    )
    global_agent = globalize_owned_agent_name(local_agent, identity)
    agent_ref = sase_agent_ref_for_turn(local_agent, identity)
    enqueue_agent_publication(
        AgentPublicationOutboxItem(
            project_key=target.project_key,
            project=target.project,
            local_agent=agent_ref.local_name,
            global_agent=agent_ref.global_name,
            primary_revision=primary_revision,
            local_hood=publication_hood(agent_ref.local_name, identity),
            scope=publication_scope,
            commit_cwd=str(commit_cwd),
            artifacts_dir=str(artifacts_dir),
            run_id=_publication_run_id(cites_event_run_id),
        )
    )

    from sase.agents_sync import git_sync

    timeout = (
        git_sync.configured_agents_lock_timeout()
        if lock_timeout_seconds is None
        else max(lock_timeout_seconds, 0.0)
    )
    clone_error = git_sync.ensure_agents_clone(
        target,
        git_runner=git_runner,
        lock_timeout_seconds=timeout,
    )
    if clone_error is not None:
        return PromptArchivePublicationOutcome(queued=True, error=clone_error)
    lock_path = (
        git_sync.agents_git_dir(target.sidecar_path, git_runner)
        / "sase-agents-sync.lock"
    )
    prompt_outcome: PromptArchivePublicationOutcome | None = None
    prepared_archive: PreparedPromptArchive | None = None
    with git_sync.bounded_agents_lock(lock_path, timeout) as acquired:
        if not acquired:
            return PromptArchivePublicationOutcome(
                queued=True,
                error="agents sync lock is busy",
            )
        cleanup_error = _clean_prompt_archive_worktree(target.sidecar_path, git_runner)
        if cleanup_error is not None:
            return PromptArchivePublicationOutcome(queued=True, error=cleanup_error)
        from sase.agents_sync.prompt_archive.protection import (
            protection_scope_for_target,
            protection_skip_reason,
        )

        scope = protection_scope_for_target(target)
        # Commit pending objects first so an identical object the remote already
        # tracks rebases cleanly instead of blocking the pull.
        objects_error = _publish_pending_archive_objects(
            target.sidecar_path, git_runner, protection_scope=scope
        )
        if isinstance(objects_error, str):
            return PromptArchivePublicationOutcome(queued=True, error=objects_error)
        pulled = git_sync.pull_agents_rebase(
            target.sidecar_path,
            git_runner,
            "agents_sync.prompt_archive_pull",
        )
        if pulled.returncode != 0:
            cleanup = git_sync.abort_agents_rebase(target.sidecar_path, git_runner)
            return PromptArchivePublicationOutcome(
                queued=True,
                error=git_sync.agents_git_error(
                    "prompt archive git pull --rebase failed", pulled, cleanup
                ),
            )
        try:
            prepared = prepare_prompt_archive(
                target=target,
                repo=target.sidecar_path,
                agent_name=local_agent,
                global_agent=global_agent,
                primary_revision=primary_revision,
                commit_cwd=commit_cwd,
                agent_artifacts_dir=source_dir,
                prompt_content=prompt_content,
                plan_ref=plan_ref,
                prompt_name=prompt_name,
                yyyymm=yyyymm,
                git_runner=git_runner,
                protection_scope=scope,
            )
            prepared_archive = prepared
            commit_result = _commit_prompt_archive_if_dirty(
                target.sidecar_path,
                global_agent,
                git_runner,
                protection_scope=scope,
            )
            if isinstance(commit_result, str):
                return PromptArchivePublicationOutcome(
                    queued=True,
                    prompt_path=prepared.prompt_path,
                    error=commit_result,
                    protection_status=prepared.protection_status,
                )
            should_push = (
                commit_result
                or git_sync.agents_ahead_count(target.sidecar_path, git_runner) > 0
            )
            if should_push:
                pushed = git_runner(
                    target.sidecar_path,
                    ["push"],
                    network=True,
                    op="agents_sync.prompt_archive_push",
                )
                if pushed.returncode != 0:
                    push_error = _classify_prompt_archive_push_error(
                        target.sidecar_path,
                        git_runner,
                        pushed,
                        scope,
                    )
                    return PromptArchivePublicationOutcome(
                        queued=True,
                        prompt_path=prepared.prompt_path,
                        error=push_error,
                        protection_status=prepared.protection_status,
                    )
            if prepared.protection_status is not None:
                prompt_outcome = PromptArchivePublicationOutcome(
                    published=False,
                    queued=True,
                    prompt_path=prepared.prompt_path,
                    skip_reason=protection_skip_reason(prepared.protection_status),
                    protection_status=prepared.protection_status,
                )
            else:
                prompt_outcome = PromptArchivePublicationOutcome(
                    published=bool(commit_result),
                    queued=True,
                    prompt_path=prepared.prompt_path,
                )
        finally:
            # A failed attempt is regenerated from the immutable local pool.
            cleanup_error = _clean_prompt_archive_worktree(
                target.sidecar_path, git_runner
            )
            if cleanup_error is not None:
                log.warning(
                    "Could not clean prompt archive worktree in %s after "
                    "publication attempt; scratch may remain until the next "
                    "publication: %s",
                    target.sidecar_path,
                    cleanup_error,
                )
    if prompt_outcome is None:
        return PromptArchivePublicationOutcome(
            queued=True,
            error="prompt archive publication did not produce an outcome",
        )
    side_effect_error = None
    referenced_by_error = None
    if prepared_archive is not None and prompt_outcome.protection_status is None:
        side_effect_error = record_prompt_archive_side_effects(
            target,
            prepared_archive,
            global_agent=global_agent,
            publication_agent=agent_name,
            run_id=_publication_run_id(cites_event_run_id),
        )
        referenced_by_error = _drain_referenced_by_after_prompt_publish(
            target,
            git_runner=git_runner,
        )
    combined_error = "\n".join(
        part
        for part in (prompt_outcome.error, side_effect_error, referenced_by_error)
        if part
    )
    if not combined_error:
        return prompt_outcome
    return PromptArchivePublicationOutcome(
        published=prompt_outcome.published,
        queued=prompt_outcome.queued,
        prompt_path=prompt_outcome.prompt_path,
        skip_reason=prompt_outcome.skip_reason,
        error=combined_error,
        protection_status=prompt_outcome.protection_status,
    )


def prepare_prompt_archive(
    *,
    target: ProjectTarget,
    repo: Path,
    agent_name: str,
    global_agent: str,
    primary_revision: str,
    commit_cwd: Path,
    agent_artifacts_dir: Path,
    prompt_content: str | None = None,
    plan_ref: str | None = None,
    prompt_name: str | None = None,
    yyyymm: str | None = None,
    git_runner: GitRunner = run_git,
    protection_scope: object | None = None,
) -> PreparedPromptArchive:
    """Prepare one archive inside a checkout whose write lock is already held."""

    from sase.agents_sync.prompt_archive.protection import protection_scope_for_target
    from sase.agents_sync.publication_protection import PublicationProtectionScope

    scope = (
        protection_scope
        if isinstance(protection_scope, PublicationProtectionScope)
        else protection_scope_for_target(target)
    )
    return _prepare_prompt_archive(
        target=target,
        repo=repo,
        agent_name=agent_name,
        global_agent=global_agent,
        primary_revision=primary_revision,
        commit_cwd=commit_cwd,
        agent_artifacts_dir=agent_artifacts_dir,
        prompt_content=prompt_content,
        plan_ref=plan_ref,
        prompt_name=prompt_name,
        yyyymm=yyyymm,
        git_runner=git_runner,
        hosted_resolver_factory=_hosted_resolver,
        repository_roots_factory=_repository_roots,
        protection_scope=scope,
    )


def _classify_prompt_archive_push_error(
    repo: Path,
    git_runner: GitRunner,
    pushed: subprocess.CompletedProcess[str],
    scope: object,
) -> str:
    """Classify a direct prompt-archive push failure without leaking secrets.

    Secret-scanning rejections preserve sole-copy objects, record permanent
    blocks, and reset the managed clone to the fetched upstream tip; the
    queued request republishes clean units on the next drain because
    protection state withholds the blocked bytes. Divergence keeps its
    existing queued retry through the next drain's pull. The project key and
    repository identity come from the protection scope built for this target.
    """

    from sase.agents_sync.publication_recovery import (
        REJECTED_REPOSITORY_RULE,
        REJECTED_SECRET_SCAN,
        recover_publication_push,
        sanitized_push_error,
    )

    project_key = getattr(scope, "project_key", "")
    repository_identity = getattr(scope, "repository_identity", "")
    recovery = recover_publication_push(
        repo,
        git_runner,
        project_key=str(project_key),
        repository_identity=str(repository_identity),
        returncode=pushed.returncode,
        stdout=pushed.stdout or "",
        stderr=pushed.stderr or "",
    )
    if recovery.rejection.classification in (
        REJECTED_SECRET_SCAN,
        REJECTED_REPOSITORY_RULE,
    ):
        return sanitized_push_error(
            "prompt archive git push failed",
            recovery.rejection,
            blocked_paths=recovery.blocked_paths,
        )
    from sase.agents_sync import git_sync

    return git_sync.agents_git_error("prompt archive git push failed", pushed)


def _record_prompt_cites(
    target: ProjectTarget,
    requests: tuple[ReferencedByOutboxItem, ...],
    *,
    publication_agent: str,
    cites_event_run_id: str | None,
) -> str | None:
    """Persist planned cites: link events when fenced, else the legacy outbox."""

    from sase.agents_sync.referenced_by_events import (
        cites_outbox_identity,
        emit_referenced_by_cites_events,
        legacy_referenced_by_writes_fenced,
    )

    try:
        if legacy_referenced_by_writes_fenced(target):
            agent_name, run_id = cites_outbox_identity(
                agent_name=publication_agent,
                run_id=cites_event_run_id,
            )
            errors = emit_referenced_by_cites_events(
                requests,
                project_key=target.project_key,
                agent_name=agent_name,
                run_id=run_id,
            )
            return "\n".join(errors) if errors else None
        for request in requests:
            enqueue_referenced_by_request(request)
    except PublicationDrainTimedOut:
        raise
    except Exception as exc:  # noqa: BLE001 - prompt publication already succeeded.
        return f"referenced-by cites persist failed: {exc}"
    return None


def record_prompt_archive_side_effects(
    target: ProjectTarget,
    prepared: PreparedPromptArchive,
    *,
    global_agent: str,
    publication_agent: str,
    run_id: str | None,
) -> str | None:
    """Record prompt-link side effects after its archive has been verified."""

    try:
        from sase.core.artifact_ref_files_index import upsert_ref_file_versions

        upsert_ref_file_versions(
            prepared.rendered.linked_records,
            agent_name=global_agent,
            project=target.project,
            sidecar_repo=target.sidecar_path.name,
        )
    except Exception:
        log.debug("Could not update artifact ref-files index", exc_info=True)
    cites_error = _record_prompt_cites(
        target,
        prepared.referenced_by_requests,
        publication_agent=publication_agent,
        cites_event_run_id=run_id,
    )
    return cites_error


def _drain_referenced_by_after_prompt_publish(
    target: ProjectTarget,
    *,
    git_runner: GitRunner,
) -> str | None:
    try:
        from sase.agents_sync.referenced_by_publication import (
            drain_referenced_by_requests,
        )

        diagnostics = drain_referenced_by_requests(target, git_runner=git_runner)
    except PublicationDrainTimedOut:
        raise
    except Exception as exc:  # noqa: BLE001 - prompt publication already succeeded.
        return f"referenced-by write-back failed: {exc}"
    if not diagnostics:
        return None
    return "\n".join(diagnostics)


def _agent_artifacts_dir(value: Path | str | None) -> Path | None:
    raw = value if value is not None else os.environ.get("SASE_ARTIFACTS_DIR")
    if raw is None or not str(raw).strip():
        return None
    return Path(raw).expanduser().resolve(strict=False)


def _publication_run_id(value: str | None) -> str | None:
    return (value or "").strip() or None


def _resolved_fulfillment_scope(
    fulfillment_scope: str | None,
    commit_cwd: Path,
) -> str:
    from sase.agents_sync.commit_publication import fulfillment_scope_for_commit_cwd
    from sase.agents_sync.publication_outbox import (
        PUBLICATION_SCOPE_LINKED,
        PUBLICATION_SCOPE_REVISION,
    )

    if fulfillment_scope is None:
        return fulfillment_scope_for_commit_cwd(commit_cwd)
    if fulfillment_scope in (PUBLICATION_SCOPE_LINKED, PUBLICATION_SCOPE_REVISION):
        return fulfillment_scope
    raise ValueError(
        "fulfillment_scope must be "
        f"{PUBLICATION_SCOPE_LINKED!r} or {PUBLICATION_SCOPE_REVISION!r}"
    )


__all__ = [
    "PromptArchivePublicationOutcome",
    "prepare_prompt_archive",
    "publish_prompt_archive",
    "record_prompt_archive_side_effects",
]
