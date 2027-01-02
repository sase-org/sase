"""Public bead detail API and human-readable rendering."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from sase.artifact_ref_models import ArtifactRefContext
from sase.bead.changes.delivery import BeadDelivery
from sase.bead.cli_detail_context import (
    artifact_reference_context,
    design_paths_are_relative,
    plan_reference_roots,
    resolve_bead_creator_url,
    resolve_bead_page_url,
)
from sase.bead.cli_detail_json import (
    issue_detail_wire_dict,
    issue_to_wire_dict,
    ref_to_wire_dict,
    render_issue_detail_json,
)
from sase.bead.cli_detail_render import render_issue_detail as _render_issue_detail
from sase.bead.cli_detail_resolution import (
    IssueDetail,
    IssueDetailIndex,
    IssueRef,
    resolve_issue_detail,
)
from sase.bead.cli_detail_style import DetailStyle
from sase.bead.followers import BeadFollowerView
from sase.core.agent_identity_facade import present_agent_name


def render_issue_detail(
    detail: IssueDetail,
    *,
    relativize_design: bool,
    plan_roots: tuple[Path, ...] = (),
    design_cwd: Path | None = None,
    reference_context: ArtifactRefContext | None = None,
    creator_url: str | None = None,
    page_url: str | None = None,
    project_label: str | None = None,
    style: DetailStyle = DetailStyle.PLAIN,
    wrap: int | None = None,
    images_mode: str = "never",
    quote_sections_as_data: bool = False,
    delivery: BeadDelivery | None = None,
    followers: BeadFollowerView | None = None,
    run_log: Mapping[str, Any] | None = None,
) -> str:
    """Render the established human-readable bead detail block.

    Styling is purely additive ANSI: for any *detail*, *style*, and *wrap*,
    stripping SGR escapes from the output reproduces the matching
    ``DetailStyle.PLAIN`` bytes exactly.
    """
    return _render_issue_detail(
        detail,
        relativize_design=relativize_design,
        plan_roots=plan_roots,
        design_cwd=design_cwd,
        reference_context=reference_context,
        creator_url=creator_url,
        page_url=page_url,
        project_label=project_label,
        style=style,
        wrap=wrap,
        present_creator=present_agent_name,
        images_mode=images_mode,
        quote_sections_as_data=quote_sections_as_data,
        delivery=delivery,
        followers=followers,
        run_log=run_log,
    )


__all__ = [
    "IssueDetail",
    "IssueDetailIndex",
    "IssueRef",
    "artifact_reference_context",
    "design_paths_are_relative",
    "issue_detail_wire_dict",
    "issue_to_wire_dict",
    "plan_reference_roots",
    "ref_to_wire_dict",
    "render_issue_detail",
    "render_issue_detail_json",
    "resolve_bead_creator_url",
    "resolve_bead_page_url",
    "resolve_issue_detail",
]
