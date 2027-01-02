"""Plan-file orchestration for ``sase bead work``."""

from __future__ import annotations

from contextlib import ExitStack
from pathlib import Path
from typing import TYPE_CHECKING, Any

from rich.console import Console

from sase.bead.cli_work_from_plan_helpers import (
    error_with_resume as _error_with_resume,
    is_plan_file_target,
    linked_bead_id_if_present as _linked_bead_id_if_present,
    linked_epic_belongs_to_other_plan as _linked_epic_belongs_to_other_plan,
    neutral_gate_destination_name as _neutral_gate_destination_name,
    preview_waves as _preview_waves,
    require_matching_plan_identity as _require_matching_plan_identity,
    require_parent_override_matches_linked as _require_parent_override_matches_linked,
    resolve_linked_epic as _resolve_linked_epic,
    same_path as _same_path,
)
from sase.bead._cli_work_from_plan_support import launch_project_key
from sase.bead.cli_work_from_plan_hooks import (
    PlanFileWorkLaunchHooks as _PlanFileWorkLaunchHooks,
)
from sase.bead.cli_work_from_plan_launch import (
    checkpoint_and_publish_graph as _checkpoint_and_publish_graph_impl,
    work_from_plan_file_locked as _work_from_plan_file_locked_impl,
)
from sase.bead.cli_work_from_plan_render import (
    render_parent_preview as _render_parent_preview,
    render_plan_preview as _render_plan_preview,
    render_stale_link_replacement as _render_stale_link_replacement,
    render_validation_failure as _render_validation_failure,
)
from sase.bead.cli_work_from_plan_store import (
    commit_plan_file as _commit_plan_file,
    epic_launch_lock_anchor as _epic_launch_lock_anchor,
    epic_plan_launch_lock as _epic_plan_launch_lock,
    publish_epic_graph_before_launch_result as _publish_epic_graph_before_launch,
    publish_epic_rollback as _publish_epic_rollback,
    push_store_after_launch as _push_store_after_launch,
    require_epic_launch_store_health,
    require_plan_store_health as _require_plan_store_health,
    resolve_plan_file_context as _resolve_context,
    write_and_commit_plan_file as _write_and_commit_plan_file,
)
from sase.bead.cli_work_from_plan_types import (
    EpicSponsorCanceledError,
    PlanFileWorkError,
    PlanFileWorkResult as _PlanFileWorkResult,
)
from sase.bead.project import BeadProject
from sase.sdd.store import SddStore

if TYPE_CHECKING:
    from sase.core.runner_slots.queue_roles import QueueRoles
    from sase.macro.queue_directive import QueueCapacity
    from sase.agent.launch_timing import LaunchTimingRecorder
    from sase.bead.operation_context import BeadOperationContext
    from sase.macro.directive_edit import PromptWaitDirective


def work_from_plan_file(
    target: str,
    *,
    dry_run: bool,
    yes: bool,
    no_push: bool,
    yes_to_all: bool = False,
    parent: str | None = None,
    render: bool = True,
    expect_prompt_snapshot: bool = False,
    timer: LaunchTimingRecorder | None = None,
    extra_waits: PromptWaitDirective | None = None,
    capacity: QueueCapacity | None = None,
    weight: float | None = None,
    queue_roles: QueueRoles | None = None,
    urgency: int | None = None,
    creator_artifacts_dir: Path | str | None = None,
    creator_via: str | None = None,
) -> _PlanFileWorkResult:
    """Validate, archive, materialize, link, and launch one epic plan."""
    if timer is None:
        from sase.bead.cli_work_handler import make_bead_work_timer

        owned_timer = make_bead_work_timer(target, dry_run=dry_run)
        with owned_timer:
            return work_from_plan_file(
                target,
                dry_run=dry_run,
                yes=yes,
                no_push=no_push,
                yes_to_all=yes_to_all,
                parent=parent,
                render=render,
                expect_prompt_snapshot=expect_prompt_snapshot,
                timer=owned_timer,
                extra_waits=extra_waits,
                capacity=capacity,
                weight=weight,
                queue_roles=queue_roles,
                urgency=urgency,
                creator_artifacts_dir=creator_artifacts_dir,
                creator_via=creator_via,
            )

    from sase.bead.cli_work_tale_lookup import missing_plan_message
    from sase.sdd.plan_archive import plan_archive_destination
    from sase.sdd.plan_tiers import read_plan_tier
    from sase.sdd.plan_validate import validate_plan_file

    source_path = Path(target).expanduser().resolve(strict=False)
    timer.fields["plan_path"] = str(source_path)
    if not source_path.is_file():
        raise PlanFileWorkError(missing_plan_message(target))
    destination_name = _neutral_gate_destination_name(source_path)
    authored_tier = read_plan_tier(source_path)
    if authored_tier not in {"epic", "legend"}:
        raise PlanFileWorkError(
            f"plan-file bead work requires tier: tale, epic, or legend: {source_path}"
        )
    with timer.stage("plan_validation"):
        validation = validate_plan_file(source_path, authored_tier, mode="launch")
    if not validation.ok or validation.plan is None:
        if render:
            _render_validation_failure(source_path, validation, tier=authored_tier)
        raise PlanFileWorkError(
            f"{authored_tier} plan validation failed: {source_path}",
            validation=validation,
        )
    from sase.bead.cli_work_from_plan_project import (
        render_project_and_store,
        resolve_plan_file_parent_context,
        resolve_plan_file_project_route,
        with_plan_project,
    )

    project_route = resolve_plan_file_project_route(
        source_path,
        dry_run=dry_run,
        no_push=no_push,
        parent=parent,
        capacity=capacity,
        weight=weight,
        queue_roles=queue_roles,
        urgency=urgency,
    )
    _stamp_bead_work_decisions(
        source_path, validation, tier=authored_tier, dry_run=dry_run
    )

    with ExitStack() as stack:
        plan = validation.plan
        phase_ids = tuple(phase.id for phase in plan.phases)
        waves = _preview_waves(plan)
        dependency_count = sum(len(phase.depends_on) for phase in plan.phases)
        if render:
            plan_label = "Legend plan" if authored_tier == "legend" else "Epic plan"
            Console().print(f"[bold]{plan_label}[/bold]  {source_path}")
            Console().print(
                "[green]✓[/green] Validated       "
                f"tier: {authored_tier} · {len(plan.phases)} phases · "
                f"{dependency_count} dependency edges"
            )

        from sase.bead.epic_from_plan import (
            preview_parented_epic_id,
            require_epic_parent,
            selected_epic_parent_id,
        )

        parent_id = selected_epic_parent_id(plan.parent_bead, parent)
        routed_context = None if project_route is None else project_route.context
        parent_bead_context = resolve_plan_file_parent_context(
            parent_id,
            source_path=source_path,
            dry_run=dry_run,
            no_push=no_push,
            parent=parent,
            capacity=capacity,
            weight=weight,
            queue_roles=queue_roles,
            urgency=urgency,
            cwd=None if routed_context is None else routed_context.primary_workspace,
            expected_context=routed_context,
            frontmatter_label=(None if project_route is None else project_route.label),
        )
        bead_context = routed_context or parent_bead_context
        if not dry_run:
            with timer.stage("plan_launch_lock"):
                stack.enter_context(
                    _epic_plan_launch_lock(
                        _plan_file_launch_lock_anchor(bead_context),
                        plan_file=source_path,
                    )
                )
                # Gate-driven launches already have an answer. A manual launch
                # must recheck after waiting for concurrent held-plan recovery.
                if not expect_prompt_snapshot:
                    from sase.agent.held_plan import approval_lock, open_plan_gate

                    stack.enter_context(approval_lock(source_path))
                    pending = open_plan_gate(source_path)
                    if pending:
                        raise _error_with_resume(
                            f"Answer the open plan gate {pending} before launching.",
                            source_path,
                            no_push=no_push,
                            parent_override=parent,
                            capacity=capacity,
                            weight=weight,
                            queue_roles=queue_roles,
                            urgency=urgency,
                        )
        try:
            with timer.stage("store_context"):
                location, store, workspace_dir = _resolve_plan_file_context(
                    dry_run=dry_run,
                    bead_context=bead_context,
                )
                if dry_run:
                    _require_plan_store_health(store)
                archive_destination = plan_archive_destination(
                    source_path,
                    store,
                    destination_name=destination_name,
                )
        except Exception as exc:
            raise _error_with_resume(
                f"could not resolve the SDD and bead stores: {exc}",
                source_path,
                no_push=no_push,
                parent_override=parent,
                capacity=capacity,
                weight=weight,
                queue_roles=queue_roles,
                urgency=urgency,
            ) from exc
        if render:
            render_project_and_store(
                project_route,
                store=store,
                location=location,
            )

        queue_lines = _checked_queue_lines(
            capacity,
            weight,
            queue_roles,
            urgency,
            project=launch_project_key(store, bead_context, workspace_dir),
        )

        preview_epic_id: str | None = None
        if dry_run and parent_id is not None:
            try:
                with ExitStack() as preview_stack:
                    with timer.stage("bead_project_open"):
                        project = preview_stack.enter_context(
                            BeadProject(
                                location.root,
                                beads_dirname=location.beads_dirname,
                            )
                        )
                    parent_issue = require_epic_parent(
                        project, parent_id, plan_path=source_path
                    )
                    if parent_issue is not None:
                        parent_id = parent_issue.id
                    preview_epic_id = preview_parented_epic_id(project, parent_id)
            except Exception as exc:
                raise _error_with_resume(
                    str(exc),
                    source_path,
                    no_push=no_push,
                    parent_override=parent,
                    capacity=capacity,
                    weight=weight,
                    queue_roles=queue_roles,
                    urgency=urgency,
                ) from exc

        if dry_run:
            if archive_destination.is_file() and not _same_path(
                source_path, archive_destination
            ):
                _require_matching_plan_identity(
                    source_path,
                    source_title=plan.title,
                    source_tier=authored_tier,
                    archived_path=archive_destination,
                    no_push=no_push,
                    capacity=capacity,
                    weight=weight,
                    queue_roles=queue_roles,
                    urgency=urgency,
                )
            linked_epic_id = _linked_bead_id_if_present(archive_destination)
            existing_epic_id: str | None = None
            stale_epic_id: str | None = None
            foreign_title: str | None = None
            foreign_plan_ref: str | None = None
            if linked_epic_id is not None:
                linked_issue = _resolve_linked_epic(
                    location, linked_epic_id, archive_destination
                )
                if linked_issue is None:
                    stale_epic_id = linked_epic_id
                elif _linked_epic_belongs_to_other_plan(
                    linked_issue,
                    archived_path=archive_destination,
                    store=store,
                    workspace_dir=workspace_dir,
                ):
                    stale_epic_id = linked_epic_id
                    foreign_title = linked_issue.title
                    foreign_plan_ref = linked_issue.design.strip() or None
                else:
                    existing_epic_id = linked_issue.id
                    _require_parent_override_matches_linked(
                        linked_issue,
                        parent_id,
                        parent_override=parent,
                        plan_path=archive_destination,
                    )
                    parent_id = linked_issue.parent_id
                    preview_epic_id = linked_issue.id
            if render:
                Console().print(
                    "[green]✓[/green] Archived        "
                    f"{archive_destination} (preview; no files written)"
                )
                if stale_epic_id is not None:
                    _render_stale_link_replacement(
                        stale_epic_id,
                        archive_destination,
                        dry_run=True,
                        foreign_title=foreign_title,
                        foreign_plan_ref=foreign_plan_ref,
                    )
                _render_plan_preview(plan, waves)
                for line in queue_lines:
                    print(line)
                _render_parent_preview(
                    parent_id,
                    preview_epic_id,
                    overridden=parent is not None,
                )
                Console().print("\nDry run complete; no beads or files were changed.")
                preview_label = (
                    existing_epic_id
                    or preview_epic_id
                    or ("new epic" if stale_epic_id is not None else "dry-run")
                )
                stale_suffix = (
                    f" (replaces stale {stale_epic_id})"
                    if stale_epic_id is not None
                    else ""
                )
                Console().print(f"Epic: {preview_label}{stale_suffix}")
            return with_plan_project(
                _PlanFileWorkResult(
                    archived_plan_path=archive_destination,
                    authored_phase_ids=phase_ids,
                    dry_run=True,
                    epic_id=existing_epic_id,
                    parent_id=parent_id,
                    preview_epic_id=preview_epic_id,
                    replaced_stale_epic_id=stale_epic_id,
                    resumed=existing_epic_id is not None,
                    waves=waves,
                    capacity=capacity,
                    weight=weight,
                    queue_roles=queue_roles,
                    urgency=urgency,
                ),
                project_route,
            )

        return with_plan_project(
            _work_from_plan_file_locked(
                location=location,
                store=store,
                workspace_dir=workspace_dir,
                source_path=source_path,
                destination_name=destination_name,
                tier=authored_tier,
                plan=plan,
                phase_ids=phase_ids,
                waves=waves,
                parent_id=parent_id,
                parent=parent,
                bead_context=bead_context,
                yes=yes,
                yes_to_all=yes_to_all,
                no_push=no_push,
                render=render,
                expect_prompt_snapshot=expect_prompt_snapshot,
                timer=timer,
                extra_waits=extra_waits,
                capacity=capacity,
                weight=weight,
                queue_roles=queue_roles,
                urgency=urgency,
                creator_artifacts_dir=creator_artifacts_dir,
                creator_via=creator_via,
            ),
            project_route,
        )


def _checked_queue_lines(
    capacity: QueueCapacity | None,
    weight: float | None,
    queue_roles: QueueRoles | None,
    urgency: int | None,
    *,
    project: str | None,
) -> list[str]:
    """Return the preview of *queue_roles* and *urgency*, or refuse an unknown role.

    This runs before the plan is archived and its beads exist.
    """
    if not queue_roles and urgency is None:
        return []
    from sase.bead.work_queue_capacity import read_machine_limit
    from sase.bead.work_queue_flags import (
        epic_prompt_queue_roles,
        queue_role_summaries,
        urgency_summaries,
    )
    from sase.macro.directives import DirectiveError
    from sase.macro.role_directive import require_project_queue_roles

    try:
        require_project_queue_roles(queue_roles or {}, project)
    except DirectiveError as exc:
        raise PlanFileWorkError(str(exc)) from exc
    machine_limit = read_machine_limit()
    return [
        *urgency_summaries(urgency, machine_limit),
        *(
            queue_role_summaries(
                epic_prompt_queue_roles(capacity, weight, queue_roles), machine_limit
            )
            if queue_roles
            else ()
        ),
    ]


def _has_acceptance_stamp(frontmatter: dict[str, object], had: bool) -> bool:
    """Return whether frontmatter already carries an acceptance stamp."""
    if not had:
        return False
    if frontmatter.get("decided_by") is not None:
        return True
    raw = frontmatter.get("decisions")
    if isinstance(raw, dict) and any(
        isinstance(value, dict) and "answer" in value for value in raw.values()
    ):
        return True
    return False


def _stamp_bead_work_decisions(
    source_path: Path, validation: object, *, tier: str, dry_run: bool
) -> None:
    """Stamp effective defaults for a gateless epic approval, once.

    Uses the fail-closed turn classifier (a human turn stamps
    ``reviewer`` via ``cli``; an agent turn stamps ``agent`` via ``cli``).
    Resolution and stamp failures propagate instead of being swallowed.
    Dry run resolves and validates but never stamps. Already stamped plans
    reuse their accepted answers without live resolution; partial or
    conflicting stamps raise.
    """
    from sase.bead.cli_work_from_plan_types import PlanFileWorkError
    from sase.sdd.frontmatter import parse_frontmatter

    try:
        frontmatter, _body, had = parse_frontmatter(
            source_path.read_text(encoding="utf-8")
        )
    except (OSError, UnicodeError) as exc:
        raise PlanFileWorkError(f"cannot read plan for stamping: {exc}") from exc
    if not had:
        return
    plan = getattr(validation, "plan", None)
    if plan is None or not getattr(plan, "decisions", ()):
        return
    if _has_acceptance_stamp(frontmatter, had):
        _reuse_stamped_bead_work_answers(
            source_path, frontmatter, validation, tier=tier
        )
        return
    from sase.main.plan_decide import caller_for_decide

    caller = caller_for_decide()
    decided_by = "reviewer" if caller == "human" else "agent"
    from sase.sdd.plan_decisions import resolve_plan_decisions_for_direct_approval

    try:
        resolved = resolve_plan_decisions_for_direct_approval(validation, {}, caller)
    except Exception as exc:
        raise PlanFileWorkError(f"plan decisions failed to resolve: {exc}") from exc
    errors = resolved.get("errors") if isinstance(resolved, dict) else []
    if errors:
        raise PlanFileWorkError(f"plan decisions failed to resolve: {errors}")
    if dry_run:
        return
    values = resolved.get("values") if isinstance(resolved, dict) else {}
    if not isinstance(values, dict) or not values:
        return
    raw_definitions = (
        resolved.get("definitions") if isinstance(resolved, dict) else None
    )
    definitions = (
        [dict(item) for item in raw_definitions]
        if isinstance(raw_definitions, list)
        else None
    )
    from sase.plan_gate_stamp import stamp_direct_file

    try:
        stamp_direct_file(
            source_path,
            dict(values),
            decided_by=decided_by,
            decided_via="cli",
            definitions=definitions,
        )
    except Exception as exc:
        raise PlanFileWorkError(f"plan decisions failed to stamp: {exc}") from exc


def _reuse_stamped_bead_work_answers(
    source_path: Path,
    frontmatter: dict[str, object],
    validation: object,
    *,
    tier: str,
) -> None:
    """Reuse an already-stamped plan's accepted answers without resolution.

    Validates stamp completeness and attribution through the Rust archived
    validation path, then reads the accepted vector through
    ``load_stamped_decisions``. Never calls ``build_definitions``, the
    decision resolver, quote verification, or caller classification, and
    never fills missing answers from defaults or the reader's environment.
    """
    from sase.bead.cli_work_from_plan_types import PlanFileWorkError

    raw = frontmatter.get("decisions")
    if not isinstance(raw, dict):
        raise PlanFileWorkError("stamped plan has no decisions map")
    plan = getattr(validation, "plan", None)
    authored_ids = (
        [str(decision.id) for decision in getattr(plan, "decisions", ())]
        if plan is not None
        else [str(key) for key in raw]
    )
    answered = {
        str(decision_id)
        for decision_id, entry in raw.items()
        if isinstance(entry, dict) and "answer" in entry
    }
    missing = [key for key in authored_ids if key not in answered]
    if missing:
        raise PlanFileWorkError(
            f"stamped plan is missing accepted answers for: {', '.join(missing)}"
        )
    decided_by = frontmatter.get("decided_by")
    decided_via = frontmatter.get("decided_via")
    if not isinstance(decided_by, str) or decided_by not in (
        "reviewer",
        "agent",
        "auto",
    ):
        raise PlanFileWorkError(
            f"stamped plan has invalid acceptance attribution: {decided_by!r}"
        )
    if decided_via is not None and (
        not isinstance(decided_via, str)
        or decided_via not in ("cli", "tui", "telegram", "mobile", "auto_resolution")
    ):
        raise PlanFileWorkError(
            f"stamped plan has invalid acceptance surface: {decided_via!r}"
        )
    try:
        from sase.sdd.plan_validate import validate_plan_file

        archived = validate_plan_file(source_path, tier, mode="archived")
    except Exception as exc:
        raise PlanFileWorkError(
            f"stamped plan failed archived validation: {exc}"
        ) from exc
    if not getattr(archived, "ok", False):
        details = getattr(archived, "diagnostics", [])
        raise PlanFileWorkError(f"stamped plan failed archived validation: {details}")
    try:
        from sase.sdd.plan_decision_handoff import load_stamped_decisions
    except Exception as exc:
        raise PlanFileWorkError(
            f"stamped plan answers failed validation: {exc}"
        ) from exc
    try:
        stamped = load_stamped_decisions(source_path, tier)
    except Exception as exc:
        raise PlanFileWorkError(
            f"stamped plan answers failed validation: {exc}"
        ) from exc
    if stamped is None or getattr(stamped, "decided_by", None) is None:
        raise PlanFileWorkError("stamped plan has no accepted answers")
    values = dict(getattr(stamped, "values", {}) or {})
    uncovered = [key for key in authored_ids if key not in values]
    if uncovered:
        raise PlanFileWorkError(
            f"stamped plan is missing accepted answers for: {', '.join(uncovered)}"
        )
    for decision_id in authored_ids:
        front_answer = raw.get(decision_id)
        front_value = (
            front_answer.get("answer") if isinstance(front_answer, dict) else None
        )
        if values.get(decision_id) != front_value:
            raise PlanFileWorkError(
                f"stamped plan answer for {decision_id!r} conflicts with "
                "accepted answers"
            )


def _launch_hooks() -> _PlanFileWorkLaunchHooks:
    return _PlanFileWorkLaunchHooks(
        commit_plan_file=_commit_plan_file,
        write_and_commit_plan_file=_write_and_commit_plan_file,
        checkpoint_and_publish_graph=_checkpoint_and_publish_graph,
        publish_epic_graph_before_launch=_publish_epic_graph_before_launch,
        publish_epic_rollback=_publish_epic_rollback,
        push_store_after_launch=_push_store_after_launch,
        require_plan_store_health=_require_plan_store_health,
    )


def _work_from_plan_file_locked(
    *,
    location: Any,
    store: SddStore,
    workspace_dir: Path,
    source_path: Path,
    destination_name: str | None,
    tier: str,
    plan: Any,
    phase_ids: tuple[str, ...],
    waves: tuple[tuple[str, ...], ...],
    parent_id: str | None,
    parent: str | None,
    bead_context: BeadOperationContext | None,
    yes: bool,
    yes_to_all: bool,
    no_push: bool,
    render: bool,
    expect_prompt_snapshot: bool = False,
    timer: LaunchTimingRecorder,
    extra_waits: PromptWaitDirective | None = None,
    capacity: QueueCapacity | None = None,
    weight: float | None = None,
    queue_roles: QueueRoles | None = None,
    urgency: int | None = None,
    creator_artifacts_dir: Path | str | None = None,
    creator_via: str | None = None,
) -> _PlanFileWorkResult:
    result = _work_from_plan_file_locked_impl(
        hooks=_launch_hooks(),
        location=location,
        store=store,
        workspace_dir=workspace_dir,
        source_path=source_path,
        destination_name=destination_name,
        tier=tier,
        plan=plan,
        phase_ids=phase_ids,
        waves=waves,
        parent_id=parent_id,
        parent=parent,
        bead_context=bead_context,
        yes=yes,
        yes_to_all=yes_to_all,
        no_push=no_push,
        render=render,
        expect_prompt_snapshot=expect_prompt_snapshot,
        timer=timer,
        extra_waits=extra_waits,
        capacity=capacity,
        weight=weight,
        queue_roles=queue_roles,
        urgency=urgency,
        creator_artifacts_dir=creator_artifacts_dir,
        creator_via=creator_via,
    )
    if not no_push and not result.dry_run and result.parent_id:
        from sase.sdd.approved_plan_links import start_approved_plan_link

        start_approved_plan_link(
            store,
            result.archived_plan_path,
            project=bead_context.project_key if bead_context else None,
            workspace=workspace_dir,
        )
    return result


def _checkpoint_and_publish_graph(
    *,
    store: SddStore,
    project: BeadProject,
    epic_id: str,
    no_push: bool,
    render: bool,
) -> Any:
    return _checkpoint_and_publish_graph_impl(
        hooks=_launch_hooks(),
        store=store,
        project=project,
        epic_id=epic_id,
        no_push=no_push,
        render=render,
    )


def _resolve_plan_file_context(
    *,
    dry_run: bool,
    bead_context: BeadOperationContext | None,
) -> tuple[Any, SddStore, Path]:
    if bead_context is None:
        return _resolve_context(dry_run=dry_run)
    return _resolve_context(dry_run=dry_run, bead_context=bead_context)


def _plan_file_launch_lock_anchor(
    bead_context: BeadOperationContext | None,
) -> Path:
    if bead_context is None:
        return _epic_launch_lock_anchor()
    location = bead_context.location
    store = location.store
    workspace_dir = (
        location.root
        if store is None or store.is_in_tree
        else bead_context.primary_workspace or bead_context.invocation_cwd
    )
    return _epic_launch_lock_anchor(workspace_dir)


__all__ = [
    "EpicSponsorCanceledError",
    "PlanFileWorkError",
    "is_plan_file_target",
    "require_epic_launch_store_health",
    "work_from_plan_file",
]
