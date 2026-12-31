"""LINKS and REFERENCED BY sections for human-readable bead detail rendering."""

from __future__ import annotations

from sase.bead._cli_detail_sections_prose import prose_lines
from sase.bead.cli_detail_links import BeadLinkView, uses_label
from sase.bead.cli_detail_style import DetailPalette, DetailStyle
from sase.bead.followers import BeadFollowerView


def render_artifact_link_section_lines(
    views: tuple[BeadLinkView, ...],
    *,
    palette: DetailPalette,
    style: DetailStyle,
    wrap: int | None,
    followers: BeadFollowerView | None = None,
) -> list[str]:
    """Render LINKS and REFERENCED BY from one projected neighborhood.

    On a bead with *followers*, the reads by its own agents are only counted:
    FOLLOWERS already says what each of them did.
    """

    links = tuple(view for view in views if view.section == "links")
    referenced = tuple(view for view in views if view.section == "referenced_by")
    shown = referenced
    if followers is not None and followers.followers:
        shown = tuple(
            view for view in referenced if not _is_member_read(view, followers)
        )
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
        heading = palette.section(f"REFERENCED BY ({len(shown)})")
        if left_out := len(referenced) - len(shown):
            noun = "read" if left_out == 1 else "reads"
            heading += f"   {left_out} {noun} by the owner and followers left out"
        lines.extend(["", heading])
        for view in shown:
            lines.extend(
                _render_artifact_link_entry(
                    view, palette=palette, style=style, wrap=wrap
                )
            )
    return lines


def _is_member_read(view: BeadLinkView, followers: BeadFollowerView) -> bool:
    kind, _, name = view.counterpart_ref.partition(":")
    return view.origin == "read" and kind == "agent" and followers.includes(name)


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
