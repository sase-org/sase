"""Nesting-ban enforcement for ``tier: legend`` plan proposals.

Legends coordinate multiple child epics, so they are never nested: a
legend proposal is rejected when the proposing agent's active bead (or
the plan's explicit ``parent_bead`` frontmatter) resolves to a ``phase``
or ``plan`` bead. Top-level proposals and task-bead parents stay allowed.
Unresolvable beads fail open — the ban fires only on a positively
identified phase or plan bead.
"""

from __future__ import annotations

from pathlib import Path

#: Diagnostic code surfaced when a legend proposal is nested.
NESTED_LEGEND_CODE = "legend-nested-not-allowed"


def nested_legend_proposal_error(
    *,
    target_tier: str,
    active_bead: str,
    parent_bead: str | None,
    cwd: Path | None = None,
) -> str | None:
    """Return the nesting-ban refusal for a legend proposal, if nested.

    *active_bead* is the proposing agent's phase/epic/agent bead
    association and *parent_bead* the plan's explicit frontmatter parent.
    Either resolving to a ``phase`` or ``plan`` bead refuses the proposal.
    """
    if target_tier != "legend":
        return None
    for bead_id, origin in (
        (active_bead.strip(), "active bead"),
        ((parent_bead or "").strip(), "parent_bead"),
    ):
        if not bead_id:
            continue
        issue_type = _bead_issue_type(bead_id, cwd)
        if issue_type is None:
            continue
        if issue_type in {"phase", "plan"}:
            return (
                f"tier: legend plans cannot be proposed from a {issue_type} "
                f"bead ({origin} {bead_id!r}); propose top-level or from a "
                "task bead instead"
            )
    return None


def _bead_issue_type(bead_id: str, cwd: Path | None) -> str | None:
    """Return the normalized issue type for *bead_id*, or ``None``.

    Any store failure (no reachable bead store, unknown id) returns
    ``None`` so the ban fails open instead of blocking legitimate
    top-level proposals.
    """
    try:
        from sase.bead.cli_common import get_read_view

        view = get_read_view(cwd=cwd)
        issue = view.show(bead_id)
    except Exception:  # noqa: BLE001 - unresolvable beads fail open.
        return None
    issue_type = getattr(issue, "issue_type", None)
    value = getattr(issue_type, "value", issue_type)
    if isinstance(value, str) and value.strip():
        return value.strip().lower()
    return None


__all__ = ["NESTED_LEGEND_CODE", "nested_legend_proposal_error"]
