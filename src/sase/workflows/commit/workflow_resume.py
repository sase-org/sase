"""Recovery path for checkpointed commit workflows."""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING

from sase.llm_provider.commit_finalizer_git_status import (
    UnpushedCommitScan,
    git_changed_files,
    scan_unpushed_commits,
)
from sase.llm_provider.commit_finalizer_remote_baseline import (
    RemoteBaselineMissing,
    ensure_managed_remote_baseline,
    restore_managed_origin_best_effort,
)
from sase.output import print_status
from sase.telemetry.metrics import VCS_OPERATIONS
from sase.workflows.commit.checkpoint import (
    CommitCheckpoint,
    bind_checkpoint_persistence,
)
from sase.workflows.commit.runtime_tags import (
    parse_trailing_commit_tag_values,
    run_owned_commit_tags,
    update_trailing_commit_tags,
)
from sase.workflows.commit.workflow_support import resolve_head_commit_sha
from sase.workflows.commit.workflow_support import resolve_head_tree_id
from sase.workflows.commit.workflow_types import RunResult

if TYPE_CHECKING:
    from sase.workflows.commit.workflow import CommitWorkflow


def resume_commit_workflow(
    workflow_type: type[CommitWorkflow],
    *,
    bead_action: str | None = None,
    checkpoint_load: Callable[[], CommitCheckpoint | None],
    checkpoint_save: Callable[[CommitCheckpoint], str | None],
    checkpoint_delete: Callable[[], None],
    get_vcs_provider: Callable[[str], object],
    is_conflict_state: Callable[[object, str], bool],
) -> RunResult:
    """Resume a checkpoint after manual conflict resolution."""
    cp = checkpoint_load()
    if cp is None:
        print_status("No commit checkpoint found — nothing to resume", "error")
        return RunResult.FAILED
    if not _normalize_checkpoint_bead_action(cp, bead_action, checkpoint_save):
        return RunResult.FAILED

    wf = workflow_type(payload=cp.payload, method=cp.method)
    wf._base_cl_name = cp.base_cl_name
    wf._reserved_name = cp.reserved_name
    wf._parent_cl_name = cp.parent_cl_name
    wf._diff_path = cp.diff_path
    wf._cl_name = cp.cl_name
    wf._project_file = cp.project_file

    restore_managed_origin_best_effort(cp.cwd)
    provider = get_vcs_provider(cp.cwd)
    provider_name = getattr(provider, "_provider_name", "unknown")

    if is_conflict_state(provider, cp.cwd):
        print_status(
            "Conflicts are still in progress — complete the rebase/merge "
            "first, then re-run sase stitch create --resume",
            "error",
        )
        VCS_OPERATIONS.labels(
            provider=provider_name,
            operation="commit_resume",
            status="conflict",
        ).inc()
        return RunResult.CONFLICT

    expected_subject = (cp.payload.get("message", "").splitlines() or [""])[0].strip()
    actual_subject = _get_head_subject(provider, cp.cwd)
    subject_mismatch = bool(
        expected_subject
        and (actual_subject is None or actual_subject.strip() != expected_subject)
    )
    adopting_unpushed_head = False
    if cp.no_commit_dispatched or subject_mismatch:
        dirty_paths = git_changed_files(cp.cwd)
        if cp.no_commit_dispatched or not dirty_paths:
            try:
                unpushed = _unpushed_records_after_managed_baseline(cp.cwd)
            except RemoteBaselineMissing:
                print_status(
                    f"Cannot resume commit: no remote baseline for {cp.cwd}",
                    "error",
                )
                VCS_OPERATIONS.labels(
                    provider=provider_name,
                    operation="commit_resume",
                    status="failed",
                ).inc()
                return RunResult.FAILED
            if unpushed:
                adopt = _adopt_unpushed_head_if_owned(
                    cp, provider, provider_name, unpushed
                )
                if adopt is None:
                    # Restamp already reported; keep the checkpoint.
                    return RunResult.FAILED
                if not adopt:
                    # Provenance mismatch: fail closed, keep the checkpoint.
                    VCS_OPERATIONS.labels(
                        provider=provider_name,
                        operation="commit_resume",
                        status="failed",
                    ).inc()
                    return RunResult.FAILED
                adopting_unpushed_head = True
                cp.no_commit_dispatched = False
            else:
                return _finish_no_commit_resume(
                    cp,
                    checkpoint_delete,
                    provider_name,
                    dirty_paths=dirty_paths,
                )

    if subject_mismatch and not adopting_unpushed_head:
        print_status(
            "Could not find the expected commit at HEAD (subject mismatch). "
            "Re-run sase stitch create from scratch.",
            "error",
        )
        VCS_OPERATIONS.labels(
            provider=provider_name,
            operation="commit_resume",
            status="failed",
        ).inc()
        return RunResult.FAILED

    if (
        cp.method in ("create_commit", "create_pull_request")
        and "dispatch" not in cp.completed_steps
    ):
        restamp_failure = _restamp_missing_footer_tags(provider, cp, provider_name)
        if restamp_failure is not None:
            return restamp_failure
        try:
            with bind_checkpoint_persistence(cp, checkpoint_save):
                ok, err = provider.finalize_commit(  # type: ignore[attr-defined]
                    cp.payload, cp.cwd
                )
        except NotImplementedError:
            print_status(
                "finalize_commit not supported by this VCS provider; "
                "skipping push/amend and replaying tracking only.",
                "warning",
            )
        else:
            if not ok:
                from sase.workflows.commit.rebase_gate_coordinator import (
                    is_gate_blocked,
                )

                if is_gate_blocked(cp.payload):
                    # Explicit rebase gate finding on resume: keep the
                    # checkpoint and return the recoverable conflict result.
                    wf._record_unpushed_commit_marker_if_present(cp, provider, err)
                    print_status(
                        f"finalize_commit blocked by the rebase gate: {err}",
                        "warning",
                    )
                    VCS_OPERATIONS.labels(
                        provider=provider_name,
                        operation="commit_resume",
                        status="conflict",
                    ).inc()
                    return RunResult.CONFLICT
                recorded = wf._record_unpushed_commit_marker_if_present(
                    cp, provider, err
                )
                if recorded is not None:
                    print_status(
                        f"finalize_commit created local commit {cp.commit_sha} "
                        f"but failed before publishing it: {err}."
                        f"{_unpushed_persistence_detail(recorded)}",
                        "error",
                    )
                else:
                    print_status(f"finalize_commit failed: {err}", "error")
                VCS_OPERATIONS.labels(
                    provider=provider_name,
                    operation="commit_resume",
                    status="failed",
                ).inc()
                return RunResult.FAILED
        # The original dispatch never recorded a SHA when it ended in
        # CONFLICT (cp.dispatch_result stayed None), so this is the only
        # point that has the repo and the finalized HEAD in hand. Resolve
        # here, after any restamp/bead amend and the finalize push (which may
        # itself have rebased), so the run-owned ledger carries the commit
        # this resume actually finalized instead of a null result.
        cp.commit_sha = resolve_head_commit_sha(provider, cp.cwd)
        cp.commit_tree = resolve_head_tree_id(provider, cp.cwd)
        if cp.dispatch_result is None:
            cp.dispatch_result = cp.commit_sha
        cp.pushed = True
        cp.dispatch_error = None
        cp.completed_steps.append("dispatch")
        checkpoint_save(cp)

    wf._run_file_hooks(cp, provider)

    if not wf._run_after_hook(cp):
        VCS_OPERATIONS.labels(
            provider=provider_name,
            operation="commit_resume",
            status="failed",
        ).inc()
        return RunResult.FAILED

    _reconcile_patch_from_project_file(wf, cp, checkpoint_save)

    tracking_result = wf._run_tracking_steps(cp, cp.dispatch_result)
    if tracking_result != RunResult.OK:
        VCS_OPERATIONS.labels(
            provider=provider_name,
            operation="commit_resume",
            status="failed",
        ).inc()
        return tracking_result

    checkpoint_delete()
    VCS_OPERATIONS.labels(
        provider=provider_name,
        operation="commit_resume",
        status="ok",
    ).inc()
    return RunResult.OK


def _normalize_checkpoint_bead_action(
    cp: CommitCheckpoint,
    bead_action: str | None,
    checkpoint_save: Callable[[CommitCheckpoint], str | None],
) -> bool:
    payload = cp.payload if isinstance(cp.payload, dict) else {}
    bead_id = str(payload.get("bead_id") or "").strip()
    saved = payload.get("bead_action")
    if saved is not None and saved not in {"close", "keep"}:
        print_status(
            "Commit checkpoint contains an invalid bead_action. Re-run "
            "`sase stitch create --resume -B close` or `-B keep` after "
            "repairing the checkpoint.",
            "error",
        )
        return False
    if bead_action is not None and bead_action not in {"close", "keep"}:
        print_status("bead_action must be either close or keep", "error")
        return False
    if saved is not None:
        if bead_action is not None and bead_action != saved:
            print_status(
                "Commit checkpoint already saved bead_action "
                f"{saved!r}; refusing conflicting resume action {bead_action!r}.",
                "error",
            )
            return False
        payload.pop("do_not_close_bead", None)
        return True
    if not bead_id:
        if bead_action == "close":
            print_status("there is no assigned bead to close", "error")
            return False
        if bead_action == "keep":
            payload["bead_action"] = "keep"
            checkpoint_save(cp)
        payload.pop("do_not_close_bead", None)
        return True
    if bead_action is None:
        print_status(
            "This legacy commit checkpoint is associated with bead "
            f"{bead_id} but has no saved bead_action. Re-run "
            "`sase stitch create --resume -B keep` for intermediate work or "
            "`sase stitch create --resume -B close` after the bead is complete.",
            "error",
        )
        return False
    payload["bead_action"] = bead_action
    payload.pop("do_not_close_bead", None)
    checkpoint_save(cp)
    return True


def _unpushed_scan_for_resume(cwd: str, *, fetch: bool = True) -> UnpushedCommitScan:
    """Fetch and list unpushed commits; never raises.

    ``remote_missing`` is distinct from an empty ahead-set so a lost origin
    cannot look like "already upstream".
    """

    try:
        return scan_unpushed_commits(cwd, fetch=fetch)
    except Exception:
        return UnpushedCommitScan(records=(), remote_tracking_ref=None)


def _unpushed_records_after_managed_baseline(
    cwd: str, *, fetch: bool = True
) -> tuple[tuple[str, str, str], ...]:
    """Return ahead-of-upstream records after restoring a managed origin.

    A managed checkout that still has no tracking ref raises
    :class:`RemoteBaselineMissing`. Unmanaged checkouts with no remote are
    not ahead of anything, so the result is empty.
    """

    ensure_managed_remote_baseline(cwd)
    return _unpushed_scan_for_resume(cwd, fetch=fetch).records


def _tags_contain(
    current: Mapping[str, object], expected: Mapping[str, object]
) -> bool:
    return all(current.get(key) == value for key, value in expected.items())


def _format_unpushed_lines(
    records: tuple[tuple[str, str, str], ...],
) -> str:
    lines: list[str] = []
    for sha, _tree, message in records:
        subject = (message.strip().splitlines() or [""])[0].strip() or "(no subject)"
        short = sha[:12] if len(sha) >= 12 else sha
        lines.append(f"  {short} {subject}")
    return "\n".join(lines)


def _tag_label(value: object) -> str:
    label = getattr(value, "label", value)
    return str(label or "").strip()


def _is_new_style_tracked_checkpoint(cp: CommitCheckpoint) -> bool:
    """Return True for `create_commit` checkpoints with `AGENT` and no `TYPE`.

    Only these checkpoints get the stricter conflicting-provenance checks:
    old checkpoints still carry `TYPE=stitch`, agent-less commits keep the
    fallback marker, and PR checkpoints carry `PATCH` provenance of their own.
    """
    if cp.method != "create_commit":
        return False
    tags = parse_trailing_commit_tag_values(str(cp.payload.get("message") or ""))
    return bool(_tag_label(tags.get("AGENT"))) and not _tag_label(tags.get("TYPE"))


def _has_conflicting_type(message: str) -> bool:
    """Return True when *message* carries an explicit non-`stitch` `TYPE`."""
    tags = parse_trailing_commit_tag_values(message)
    type_label = _tag_label(tags.get("TYPE"))
    return bool(type_label) and type_label.casefold() != "stitch"


def _has_unexpected_patch(message: str, checkpoint_message: str) -> bool:
    """Return True for an untyped `PATCH` the checkpoint does not carry.

    `append_pr_tags` sets `PATCH`, which `run_owned_commit_tags` omits, so
    an older unpushed PR commit can otherwise pass the subset check. The
    tag is read from the full footer without becoming a restamped key.
    """
    tags = parse_trailing_commit_tag_values(message)
    if not _tag_label(tags.get("PATCH")) or _tag_label(tags.get("TYPE")):
        return False
    checkpoint_tags = parse_trailing_commit_tag_values(checkpoint_message)
    return not _tag_label(checkpoint_tags.get("PATCH"))


def _provenance_mismatch(
    unpushed: tuple[tuple[str, str, str], ...],
    example_sha: str,
    example_subject: str,
) -> None:
    print_status(
        "HEAD is ahead of its upstream with unpushed commits that do not "
        f"carry this run's SASE provenance (for example {example_sha[:12]} {example_subject}). "
        "Failing closed to avoid publishing foreign work. Unpushed commits:\n"
        + _format_unpushed_lines(unpushed)
        + "\nResolve manually and re-run sase stitch create --resume.",
        "error",
    )


def _adopt_unpushed_head_if_owned(
    cp: CommitCheckpoint,
    provider: object,
    provider_name: str,
    unpushed: tuple[tuple[str, str, str], ...],
) -> bool | None:
    """Decide whether an ahead HEAD may be adopted as the dispatched commit.

    Returns ``True`` to adopt, ``False`` for a provenance mismatch (caller
    must fail closed and keep the checkpoint), and ``None`` when
    ``_restamp_missing_footer_tags`` already failed and reported.
    """

    if cp.method not in ("create_commit", "create_pull_request"):
        print_status(
            "HEAD is ahead of its upstream with unpushed commits:\n"
            + _format_unpushed_lines(unpushed)
            + "\nThis stitch type cannot publish an unpushed HEAD. Resolve manually "
            "and re-run sase stitch create --resume.",
            "error",
        )
        return False
    if "dispatch" in cp.completed_steps:
        print_status(
            "HEAD is ahead of its upstream with unpushed commits:\n"
            + _format_unpushed_lines(unpushed)
            + "\nThe checkpoint already records a dispatch. Resolve manually "
            "and re-run sase stitch create --resume.",
            "error",
        )
        return False
    expected = run_owned_commit_tags(str(cp.payload.get("message") or ""))
    if not expected:
        print_status(
            "HEAD is ahead of its upstream with unpushed commits:\n"
            + _format_unpushed_lines(unpushed)
            + "\nThe checkpoint carries no SASE provenance tags to verify ownership. "
            "Failing closed to avoid publishing foreign work. Resolve manually "
            "and re-run sase stitch create --resume.",
            "error",
        )
        return False
    checkpoint_message = str(cp.payload.get("message") or "")
    strict = _is_new_style_tracked_checkpoint(cp)
    # Unpushed records are oldest-first; HEAD is last. Every older commit must
    # already carry this run's provenance — only HEAD may be repaired by restamp.
    *older, head = unpushed
    for sha, _tree, message in older:
        if strict and (
            _has_conflicting_type(message)
            or _has_unexpected_patch(message, checkpoint_message)
        ):
            subject = (message.strip().splitlines() or [""])[0].strip()
            _provenance_mismatch(unpushed, sha, subject)
            return False
        if not _tags_contain(run_owned_commit_tags(message), expected):
            subject = (message.strip().splitlines() or [""])[0].strip()
            print_status(
                "HEAD is ahead of its upstream with unpushed commits that do not "
                f"carry this run's SASE provenance (for example {sha[:12]} {subject}). "
                "Failing closed to avoid publishing foreign work. Unpushed commits:\n"
                + _format_unpushed_lines(unpushed)
                + "\nResolve manually and re-run sase stitch create --resume.",
                "error",
            )
            return False
    _head_sha, _head_tree, head_message = head
    if strict and _has_conflicting_type(head_message):
        subject = (head_message.strip().splitlines() or [""])[0].strip()
        _provenance_mismatch(unpushed, _head_sha, subject)
        return False
    head_tags = run_owned_commit_tags(head_message)
    if _tags_contain(head_tags, expected):
        return True
    # A HEAD that already carries different run-owned tags is foreign work:
    # fail closed without re-stamping over another run's provenance.
    for key, value in expected.items():
        if key in head_tags and head_tags.get(key) != value:
            subject = (head_message.strip().splitlines() or [""])[0].strip()
            print_status(
                "HEAD is ahead of its upstream with unpushed commits that do not "
                f"carry this run's SASE provenance (for example {_head_sha[:12]} {subject}). "
                "Failing closed to avoid publishing foreign work. Unpushed commits:\n"
                + _format_unpushed_lines(unpushed)
                + "\nResolve manually and re-run sase stitch create --resume.",
                "error",
            )
            return False
    restamp_failure = _restamp_missing_footer_tags(provider, cp, provider_name)
    if restamp_failure is not None:
        return None
    try:
        refreshed = _unpushed_records_after_managed_baseline(cp.cwd, fetch=False)
    except RemoteBaselineMissing:
        print_status(
            f"HEAD was re-stamped but no remote baseline remains for {cp.cwd}. "
            "Resolve manually.",
            "error",
        )
        VCS_OPERATIONS.labels(
            provider=provider_name,
            operation="commit_resume",
            status="failed",
        ).inc()
        return False
    if not refreshed:
        print_status(
            "HEAD was re-stamped but no unpushed commits remain. Resolve manually "
            "and re-run sase stitch create --resume.",
            "error",
        )
        return False
    _new_sha, _new_tree, new_message = refreshed[-1]
    if strict and _has_conflicting_type(new_message):
        _provenance_mismatch(
            refreshed,
            _new_sha,
            (new_message.strip().splitlines() or [""])[0].strip(),
        )
        return False
    if not _tags_contain(run_owned_commit_tags(new_message), expected):
        print_status(
            "HEAD is ahead of its upstream with unpushed commits that do not "
            "carry this run's SASE provenance, even after re-stamping. "
            "Failing closed to avoid publishing foreign work. Unpushed commits:\n"
            + _format_unpushed_lines(refreshed)
            + "\nResolve manually and re-run sase stitch create --resume.",
            "error",
        )
        return False
    for sha, _tree, message in refreshed[:-1]:
        if strict and (
            _has_conflicting_type(message)
            or _has_unexpected_patch(message, checkpoint_message)
        ):
            _provenance_mismatch(
                refreshed,
                sha,
                (message.strip().splitlines() or [""])[0].strip(),
            )
            return False
        if not _tags_contain(run_owned_commit_tags(message), expected):
            print_status(
                "HEAD is ahead of its upstream with unpushed commits that do not "
                "carry this run's SASE provenance. Failing closed. Unpushed commits:\n"
                + _format_unpushed_lines(refreshed)
                + "\nResolve manually and re-run sase stitch create --resume.",
                "error",
            )
            return False
    return True


def _finish_no_commit_resume(
    cp: CommitCheckpoint,
    checkpoint_delete: Callable[[], None],
    provider_name: str,
    *,
    dirty_paths: list[str],
) -> RunResult:
    """Complete a checkpoint whose original dispatch never produced a commit."""
    if dirty_paths:
        print_status(
            "The original stitch never created a commit, and the repository "
            "still has stageable changes: "
            + ", ".join(dirty_paths)
            + ". Re-run `sase stitch create` from scratch.",
            "error",
        )
        checkpoint_delete()
        VCS_OPERATIONS.labels(
            provider=provider_name,
            operation="commit_resume",
            status="never_committed_dirty",
        ).inc()
        return RunResult.FAILED

    print_status(
        "Checkpointed stitch has nothing to finish: no commit was created, "
        "or its changes were already upstream.",
        "success",
    )
    checkpoint_delete()
    VCS_OPERATIONS.labels(
        provider=provider_name,
        operation="commit_resume",
        status="no_commit_needed",
    ).inc()
    return RunResult.OK


def _restamp_missing_footer_tags(
    provider: object, cp: CommitCheckpoint, provider_name: str
) -> RunResult | None:
    """Re-stamp HEAD's SASE_* footer tags dropped during conflict resolution.

    Reaching here means HEAD's subject already matched the checkpointed
    payload, which conflict resolution can pass even after rewriting the
    message body and dropping its provenance tags — the dispatch response
    that would otherwise carry them was also lost to ``CONFLICT``. Re-stamp
    here, before ``finalize_commit`` pushes, so the run's own commit stays
    attributable without touching the author's rewritten body. Returns a
    terminal :class:`RunResult` when the resume must abort with HEAD left
    unpushed and recoverable, or ``None`` to continue.
    """
    expected = run_owned_commit_tags(str(cp.payload.get("message") or ""))
    if not expected:
        return None

    try:
        ok, head_message = provider.get_description(  # type: ignore[attr-defined]
            "HEAD", cp.cwd
        )
    except NotImplementedError:
        return None
    if not ok or head_message is None:
        print_status(
            "Could not read HEAD's commit message to verify SASE provenance "
            "tags before resuming. HEAD is left unpushed and recoverable — "
            "resolve manually and re-run sase stitch create --resume.",
            "error",
        )
        VCS_OPERATIONS.labels(
            provider=provider_name,
            operation="commit_resume",
            status="failed",
        ).inc()
        return RunResult.FAILED

    current = run_owned_commit_tags(head_message)
    missing = {
        key: value for key, value in expected.items() if current.get(key) != value
    }
    needs_stale_type_removal = _is_new_style_tracked_checkpoint(
        cp
    ) and _has_conflicting_type(head_message)
    if not missing and not needs_stale_type_removal:
        return None

    if needs_stale_type_removal:
        # A stale automatic TYPE (e.g. SASE_TYPE=sdd) must be cleared, not
        # replaced with stitch. `amend` would copy the deleted key back via
        # `_inherit_footer_on_amend`, so use the full-message `reword` path.
        # Ordinary missing-tag repairs below stay on `amend`.
        new_message = update_trailing_commit_tags(
            head_message, missing, remove_keys={"TYPE"}
        )
        try:
            reword_ok, reword_err = provider.reword(  # type: ignore[attr-defined]
                new_message, cp.cwd
            )
        except (NotImplementedError, AttributeError):
            reword_ok, reword_err = (
                False,
                "reword is not supported by this VCS provider",
            )
        if not reword_ok:
            print_status(
                "Could not re-stamp SASE provenance tags onto HEAD before "
                f"resuming: {reword_err}. HEAD is left unpushed and recoverable — "
                "resolve manually and re-run sase stitch create --resume.",
                "error",
            )
            VCS_OPERATIONS.labels(
                provider=provider_name,
                operation="commit_resume",
                status="failed",
            ).inc()
            return RunResult.FAILED
        print_status(
            "Re-stamped SASE provenance tags onto HEAD after conflict "
            "resolution dropped them.",
            "info",
        )
        return None

    new_message = update_trailing_commit_tags(head_message, missing)
    try:
        amend_ok, amend_err = provider.amend(  # type: ignore[attr-defined]
            new_message, cp.cwd, no_upload=True
        )
    except NotImplementedError:
        amend_ok, amend_err = False, "amend is not supported by this VCS provider"
    if not amend_ok:
        print_status(
            "Could not re-stamp SASE provenance tags onto HEAD before "
            f"resuming: {amend_err}. HEAD is left unpushed and recoverable — "
            "resolve manually and re-run sase stitch create --resume.",
            "error",
        )
        VCS_OPERATIONS.labels(
            provider=provider_name,
            operation="commit_resume",
            status="failed",
        ).inc()
        return RunResult.FAILED

    print_status(
        "Re-stamped SASE provenance tags onto HEAD after conflict "
        "resolution dropped them.",
        "info",
    )
    return None


def _get_head_subject(provider: object, cwd: str) -> str | None:
    """Return the subject line of the HEAD commit, or None if unavailable."""
    try:
        ok, desc = provider.get_description(  # type: ignore[attr-defined]
            "HEAD", cwd, short=True
        )
    except NotImplementedError:
        return None
    except Exception:
        return None
    if not ok or not desc:
        return None
    return desc.strip().splitlines()[0] if desc.strip() else ""


def _reconcile_patch_from_project_file(
    wf: CommitWorkflow,
    cp: CommitCheckpoint,
    checkpoint_save: Callable[[CommitCheckpoint], str | None],
) -> None:
    """Checkpoint a Patch already recorded by a prior attempt."""
    if wf._method != "create_pull_request":
        return
    if "create_patch" in cp.completed_steps:
        return
    candidate = cp.cs_name or wf._reserved_name
    if not candidate or not wf._project_file:
        return
    if _changespec_name_in_project_file(wf._project_file, candidate):
        cp.cs_name = candidate
        cp.completed_steps.append("create_patch")
        checkpoint_save(cp)


def _changespec_name_in_project_file(project_file: str, cl_name: str) -> bool:
    if not os.path.isfile(project_file):
        return False
    try:
        with open(project_file, encoding="utf-8") as f:
            for line in f:
                if line.startswith("NAME: ") and line[6:].strip() == cl_name:
                    return True
    except OSError:
        return False
    return False


def _unpushed_persistence_detail(recorded: object) -> str:
    durable = bool(getattr(recorded, "durable", False))
    failures = [str(item) for item in getattr(recorded, "failure_details", [])]
    if durable:
        if not failures:
            return " Run `sase stitch create --resume` to retry the push."
        return (
            " Recovery evidence was partially recorded; "
            + "; ".join(failures)
            + ". Run `sase stitch create --resume` to retry from the durable "
            "checkpoint or marker."
        )
    detail = "; ".join(failures) or "unknown persistence failure"
    return (
        " Automatic recovery evidence could not be recorded: "
        + detail
        + ". The local commit remains in the repository; inspect it manually "
        "before retrying."
    )
