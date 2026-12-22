"""Ownership checks for adopting an unpushed HEAD during commit resume.

This is an already-private (``_``-prefixed) module, so the public names it
defines are implementation details of the ``workflow_resume`` split, not new
public API.
"""

from __future__ import annotations

from collections.abc import Mapping

from sase.llm_provider.commit_finalizer_git_status import (
    UnpushedCommitScan,
    scan_unpushed_commits,
)
from sase.llm_provider.commit_finalizer_remote_baseline import (
    RemoteBaselineMissing,
    ensure_managed_remote_baseline,
)
from sase.output import print_status
from sase.telemetry.metrics import VCS_OPERATIONS
from sase.workflows.commit._workflow_resume_provenance import (
    has_conflicting_type,
    is_new_style_tracked_checkpoint,
    restamp_missing_footer_tags,
    tag_label,
)
from sase.workflows.commit.checkpoint import CommitCheckpoint
from sase.workflows.commit.runtime_tags import (
    parse_trailing_commit_tag_values,
    run_owned_commit_tags,
)


def _unpushed_scan_for_resume(cwd: str, *, fetch: bool = True) -> UnpushedCommitScan:
    """Fetch and list unpushed commits; never raises.

    ``remote_missing`` is distinct from an empty ahead-set so a lost origin
    cannot look like "already upstream".
    """

    try:
        return scan_unpushed_commits(cwd, fetch=fetch)
    except Exception:
        return UnpushedCommitScan(records=(), remote_tracking_ref=None)


def unpushed_records_after_managed_baseline(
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


def _has_unexpected_patch(message: str, checkpoint_message: str) -> bool:
    """Return True for an untyped `PATCH` the checkpoint does not carry.

    `append_pr_tags` sets `PATCH`, which `run_owned_commit_tags` omits, so
    an older unpushed PR commit can otherwise pass the subset check. The
    tag is read from the full footer without becoming a restamped key.
    """
    tags = parse_trailing_commit_tag_values(message)
    if not tag_label(tags.get("PATCH")) or tag_label(tags.get("TYPE")):
        return False
    checkpoint_tags = parse_trailing_commit_tag_values(checkpoint_message)
    return not tag_label(checkpoint_tags.get("PATCH"))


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


def adopt_unpushed_head_if_owned(
    cp: CommitCheckpoint,
    provider: object,
    provider_name: str,
    unpushed: tuple[tuple[str, str, str], ...],
) -> bool | None:
    """Decide whether an ahead HEAD may be adopted as the dispatched commit.

    Returns ``True`` to adopt, ``False`` for a provenance mismatch (caller
    must fail closed and keep the checkpoint), and ``None`` when
    ``restamp_missing_footer_tags`` already failed and reported.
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
    strict = is_new_style_tracked_checkpoint(cp)
    # Unpushed records are oldest-first; HEAD is last. Every older commit must
    # already carry this run's provenance — only HEAD may be repaired by restamp.
    *older, head = unpushed
    for sha, _tree, message in older:
        if strict and (
            has_conflicting_type(message)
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
    if strict and has_conflicting_type(head_message):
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
    restamp_failure = restamp_missing_footer_tags(provider, cp, provider_name)
    if restamp_failure is not None:
        return None
    try:
        refreshed = unpushed_records_after_managed_baseline(cp.cwd, fetch=False)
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
    if strict and has_conflicting_type(new_message):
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
            has_conflicting_type(message)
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
