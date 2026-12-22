"""SASE footer provenance for resumed commit workflows.

This is an already-private (``_``-prefixed) module, so the public names it
defines are implementation details of the ``workflow_resume`` split, not new
public API. The resume and HEAD-adoption legs share these footer-tag checks and
the restamp repair without importing any ``_``-prefixed name across modules.
"""

from __future__ import annotations

from sase.output import print_status
from sase.telemetry.metrics import VCS_OPERATIONS
from sase.workflows.commit.checkpoint import CommitCheckpoint
from sase.workflows.commit.runtime_tags import (
    parse_trailing_commit_tag_values,
    run_owned_commit_tags,
    update_trailing_commit_tags,
)
from sase.workflows.commit.workflow_types import RunResult


def tag_label(value: object) -> str:
    label = getattr(value, "label", value)
    return str(label or "").strip()


def is_new_style_tracked_checkpoint(cp: CommitCheckpoint) -> bool:
    """Return True for `create_commit` checkpoints with `AGENT` and no `TYPE`.

    Only these checkpoints get the stricter conflicting-provenance checks:
    old checkpoints still carry `TYPE=stitch`, agent-less commits keep the
    fallback marker, and PR checkpoints carry `PATCH` provenance of their own.
    """
    if cp.method != "create_commit":
        return False
    tags = parse_trailing_commit_tag_values(str(cp.payload.get("message") or ""))
    return bool(tag_label(tags.get("AGENT"))) and not tag_label(tags.get("TYPE"))


def has_conflicting_type(message: str) -> bool:
    """Return True when *message* carries an explicit non-`stitch` `TYPE`."""
    tags = parse_trailing_commit_tag_values(message)
    type_label = tag_label(tags.get("TYPE"))
    return bool(type_label) and type_label.casefold() != "stitch"


def restamp_missing_footer_tags(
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
    needs_stale_type_removal = is_new_style_tracked_checkpoint(
        cp
    ) and has_conflicting_type(head_message)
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
