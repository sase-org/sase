"""LINKS and REFERENCED BY sections for human-readable bead detail rendering."""

from __future__ import annotations

from sase.bead._cli_detail_sections_prose import prose_lines
from sase.bead.cli_detail_links import BeadLinkView, uses_label
from sase.bead.cli_detail_style import DetailPalette, DetailStyle


def render_artifact_link_section_lines(
    views: tuple[BeadLinkView, ...],
    *,
    palette: DetailPalette,
    style: DetailStyle,
    wrap: int | None,
) -> list[str]:
    """Render LINKS and REFERENCED BY from one projected neighborhood."""

    links = tuple(view for view in views if view.section == "links")
    referenced = tuple(view for view in views if view.section == "referenced_by")
    lines: list[str] = []
    if links:
        lines.extend(["", palette.section(f"LINKS ({len(links)})")])
        for view in links:
            lines.extend(
                _render_artifact_link_entry(
                    view, palette=palette, style=style, wrap=wrap
                )
            )
    if referenced:
        lines.extend(["", palette.section(f"REFERENCED BY ({len(referenced)})")])
        for view in referenced:
            lines.extend(
                _render_artifact_link_entry(
                    view, palette=palette, style=style, wrap=wrap
                )
            )
    return lines


def _render_artifact_link_entry(
    view: BeadLinkView,
    *,
    palette: DetailPalette,
    style: DetailStyle,
    wrap: int | None,
) -> list[str]:
    lines = [
        f"  {palette.separator(view.glyph)} {palette.label(view.displayed_relation)} "
        f"{palette.separator('·')} {palette.path(view.counterpart_ref)}"
    ]
    if view.reason:
        lines.extend(prose_lines(view.reason, style=style, wrap=wrap, indent="    "))
    added = view.timestamp if view.timestamp.strip() else None
    actor = view.actor if view.actor.strip() else None
    added_text = added if added is not None else palette.placeholder("(unknown)")
    actor_text = actor if actor is not None else palette.placeholder("(unknown)")
    origin_text = view.origin_label or palette.placeholder("(unknown)")
    provenance = [origin_text]
    if view.section == "referenced_by":
        provenance.append(uses_label(view.uses))
    if not (view.origin == "derived" and added == "1970-01-01T00:00:00Z"):
        provenance.append(f"added {added_text} by {actor_text}")
    lines.append(f"    {palette.separator(' · '.join(provenance))}")
    return lines
