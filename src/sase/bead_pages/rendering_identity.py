"""Identity, breadcrumb, and prose rendering for bead pages."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, Protocol, runtime_checkable

from sase.agents_sync.rendering_markdown import (
    md_cell,
    md_code,
    md_escape,
    relative_page_url,
)
from sase.bead.cli_common import status_icon
from sase.bead.cli_detail import IssueDetail
from sase.bead.contribution_presentation import (
    CONTRIBUTIONS_SECTION_LABEL,
    contribution_facts_label,
)
from sase.bead.flag_fields import flag_fields
from sase.bead_flag_presentation import FLAG_GLYPH
from sase.bead.model import Issue, IssueType, Status
from sase.bead.plus_one_presentation import (
    PLUS_ONE_SECTION_LABEL,
    POST_CLOSE_EVIDENCE_MARKER,
    evidence_recorded_after_current_close,
    post_close_plus_one_badge,
    post_close_plus_one_count,
    plus_one_badge,
)
from sase.bead.reopen_presentation import (
    REOPEN_GLYPH,
    REOPEN_SECTION_LABEL,
    close_history_display_order,
    close_record_label,
    close_record_reopened_label,
    reopen_badge,
)
from sase.bead.run_presentation import WORKS_ON_LABEL, works_on_close_label
from sase.bead.snooze_presentation import (
    SNOOZE_SECTION_LABEL,
    snooze_plus_one_label,
)
from sase.bead_pages.paths import bead_lineage_root, bead_page_path
from sase.bead_time_presentation import BEAD_TIME_UNKNOWN_LABEL, bead_instant_label
from sase.bead_type_presentation import bead_type_presentation
from sase.task_type_presentation import task_type_presentation
from sase.task_types import (
    TASK_TYPE_BODY_SEPARATOR,
    issue_task_type_slug,
    preserve_markdown_line_breaks,
    render_task_type_display_block,
    render_task_type_sections,
    section_heading_markdown,
    task_type_section_parts,
)
from sase.sdd.plan_refs import PLAN_REFERENCE_KIND, PLAN_REFERENCE_PREFIX

MAX_RENDERED_PROSE_CHARS = 10_000

_STRUCTURAL_PROSE_RE = re.compile(r"^(\s{0,3})(#{1,6}(?:\s|$)|`{3,}|~{3,})")


class PlanLinkResolver(Protocol):
    """The hosted-link capability needed by the page renderer."""

    def plan_url(self, plan_ref: str) -> str | None: ...


@runtime_checkable
class _ArtifactLinkResolver(Protocol):
    def artifact_url(self, artifact_ref: str) -> str | None: ...


@runtime_checkable
class _AgentLinkResolver(Protocol):
    def agent_url(self, agent_name: str) -> str | None: ...


@runtime_checkable
class _BeadLinkResolver(Protocol):
    def bead_url(self, bead_id: str) -> str | None: ...


@runtime_checkable
class _CommitLinkResolver(Protocol):
    def commit_url(self, sha: str) -> str | None: ...


@runtime_checkable
class _AttachmentLinkResolver(Protocol):
    def attachment_url(self, sha256: str, mime_type: str | None) -> str | None: ...


def render_identity(
    detail: IssueDetail,
    *,
    plan_links: PlanLinkResolver | None,
) -> list[str]:
    """Render title, breadcrumb, stable bead facts, and plan reference."""

    issue = detail.issue
    lines = [
        f"# Bead: {md_cell(issue.id)} — {md_cell(issue.title)}",
        "",
        _breadcrumb(issue),
        "",
        _primary_facts(issue),
    ]
    works_on = _works_on_fact(detail)
    if works_on:
        lines.append(works_on)
    ownership = _ownership_facts(issue, plan_links)
    if ownership:
        lines.append(ownership)
    lifecycle = _lifecycle_facts(issue)
    if lifecycle:
        lines.append(lifecycle)
    plan = _plan_fact(detail, plan_links)
    if plan:
        lines.append(plan)
    return lines


def render_references(
    issue: Issue,
    *,
    plan_links: PlanLinkResolver | None,
) -> list[str]:
    """Render the bead's stored artifact references as a bullet list.

    A published page is a public artifact, so a reference the resolver cannot
    turn into a hosted URL renders as escaped plain text rather than as a
    broken link.
    """

    if not issue.refs:
        return []
    lines = ["", "## References", ""]
    lines.extend(
        f"- {_reference_item(reference, plan_links)}" for reference in issue.refs
    )
    return lines


def page_attachment_entries(
    issue: Issue,
    link_resolver: Any | None,
) -> dict[str, tuple[str | None, str | None]]:
    """Map attachment name to its ``(visibility, hosted URL)`` page pair.

    Only explicit-public attachments resolve a hosted URL, through a
    resolver carrying ``attachment_url``; everything else renders as a
    private chip. Never raises: an unresolvable URL degrades to an unlinked
    public chip rather than a broken link.
    """

    roster: dict[str, Any] = {}
    for note in issue.notes:
        for attachment in note.attachments:
            roster.setdefault(attachment.name, attachment)
    for evidence in issue.plus_one_evidence:
        for attachment in getattr(evidence, "attachments", ()):
            roster.setdefault(attachment.name, attachment)
    entries: dict[str, tuple[str | None, str | None]] = {}
    for name, attachment in roster.items():
        visibility = getattr(attachment, "visibility", None)
        url: str | None = None
        if visibility == "public" and isinstance(
            link_resolver, _AttachmentLinkResolver
        ):
            try:
                candidate = link_resolver.attachment_url(
                    attachment.sha256, attachment.mime_type
                )
            except Exception:
                candidate = None
            url = candidate if isinstance(candidate, str) and candidate else None
        entries[name] = (
            visibility if isinstance(visibility, str) else None,
            url,
        )
    return entries


def render_prose_sections(
    issue: Issue,
    *,
    attachment_links: dict[str, tuple[str | None, str | None]] | None = None,
) -> list[str]:
    """Render bounded free-form prose without allowing structural injection."""

    from sase.bead.attachment_presentation import page_prose_with_attachments

    entries = (
        attachment_links
        if attachment_links is not None
        else page_attachment_entries(issue, None)
    )
    lines: list[str] = []
    for section in render_task_type_sections(issue):
        lines.extend(["", f"## {md_escape(section['label'])}", ""])
        lines.append(_bounded_section(section))
    description = issue.description
    body = render_task_type_display_block(issue)
    if description.strip() or body:
        lines.extend(["", "## Description"])
        if description.strip():
            lines.extend(["", _bounded_prose(description)])
        if body:
            if description.strip():
                lines.extend(["", TASK_TYPE_BODY_SEPARATOR, ""])
            else:
                lines.append("")
            lines.append(_bounded_prose(body))
    if issue.notes_text.strip():
        linked = page_prose_with_attachments(issue.notes_text, entries)
        lines.extend(["", "## Notes", "", _bounded_prose(linked)])
    return lines


def render_attachments(
    issue: Issue,
    *,
    attachment_links: dict[str, tuple[str | None, str | None]] | None = None,
) -> list[str]:
    """Render the bead's current attachment roster for a public page.

    Pages are public artifacts. Public files render as
    ``🌐 [name](url) · mime · size`` with public images embedded inline
    (at most four embeds per note and only under the auto-fetch cap);
    private files render as ``🔒 name · mime · size (private attachment)``.
    Lines never carry paths, local reasons, or private digests. Notes keep
    their order with names sorted within a note; +1 evidence renders last.
    """

    from sase.bead.attachment_presentation import (
        attachment_page_line,
        page_image_embed,
    )

    entries = (
        attachment_links
        if attachment_links is not None
        else page_attachment_entries(issue, None)
    )
    groups: list[list[Any]] = []
    seen: set[str] = set()
    for note in issue.notes:
        group = []
        for attachment in note.attachments:
            if attachment.name in seen:
                continue
            seen.add(attachment.name)
            group.append(attachment)
        if group:
            groups.append(sorted(group, key=lambda item: item.name))
    evidence_group = []
    for evidence in issue.plus_one_evidence:
        for attachment in getattr(evidence, "attachments", ()):
            if attachment.name in seen:
                continue
            seen.add(attachment.name)
            evidence_group.append(attachment)
    if evidence_group:
        groups.append(sorted(evidence_group, key=lambda item: item.name))
    if not groups:
        return []
    lines = ["", "## Attachments", ""]
    for group in groups:
        embeds = 0
        for attachment in group:
            visibility, url = entries.get(attachment.name, (None, None))
            lines.append(
                f"- {attachment_page_line(name=attachment.name, mime_type=attachment.mime_type, image=attachment.image, size_bytes=attachment.size_bytes, visibility=visibility, url=url)}"
            )
            if embeds >= 4:
                continue
            embedded = page_image_embed(
                name=attachment.name,
                mime_type=attachment.mime_type,
                size_bytes=attachment.size_bytes,
                visibility=visibility,
                url=url,
            )
            if embedded is not None:
                lines.append(embedded)
                embeds += 1
    return lines


def render_plus_one_evidence(
    issue: Issue,
    *,
    plan_links: PlanLinkResolver | None,
    attachment_links: dict[str, tuple[str | None, str | None]] | None = None,
) -> list[str]:
    """Render bounded, structurally safe corroboration callouts.

    Evidence attachments render in the page-line form — links for public
    files, private chips otherwise — and never show digests.
    """

    if not issue.plus_one_evidence:
        return []
    entries = (
        attachment_links
        if attachment_links is not None
        else page_attachment_entries(issue, None)
    )
    lines = ["", f"## {PLUS_ONE_SECTION_LABEL.title()}", ""]
    evidence_rows = sorted(
        issue.plus_one_evidence,
        key=lambda item: (item.timestamp, item.reporter, item.note, item.refs),
    )
    for index, evidence in enumerate(evidence_rows):
        if index:
            lines.append("")
        instant = _render_instant(evidence.timestamp)
        marker = (
            f" · **{md_escape(POST_CLOSE_EVIDENCE_MARKER)}**"
            if evidence_recorded_after_current_close(issue, evidence)
            else ""
        )
        lines.append(f"> **+1** by `{md_code(evidence.reporter)}` · {instant}{marker}")
        if evidence.observed_since:
            lines.append(
                f"> **Observed since:** {_render_instant(evidence.observed_since)}"
            )
        lines.append(">")
        from sase.bead.attachment_presentation import (
            attachment_page_line,
            page_prose_with_attachments,
        )

        attachments = getattr(evidence, "attachments", ())
        note_text = evidence.note
        if attachments:
            note_text = page_prose_with_attachments(note_text, entries)
        lines.extend(
            f"> {line}" if line else ">"
            for line in _bounded_prose(note_text).splitlines()
        )
        if attachments:
            lines.append(">")
            lines.append("> **Attachments:**")
            for attachment in attachments:
                visibility, url = entries.get(attachment.name, (None, None))
                lines.append(
                    f"> - {attachment_page_line(name=attachment.name, mime_type=attachment.mime_type, image=attachment.image, size_bytes=attachment.size_bytes, visibility=visibility, url=url)}"
                )
        if evidence.refs:
            lines.append(">")
            refs = ", ".join(
                _reference_item(reference, plan_links) for reference in evidence.refs
            )
            lines.append(f"> **References:** {refs}")
    return lines


def render_snooze(issue: Issue) -> list[str]:
    """Render the wake conditions of a snoozed task.

    A published page is byte-stable, so this renders the absolute wake
    instant only; the relative "in 3d" form belongs to surfaces that are
    re-rendered on every read.
    """

    record = issue.snooze
    if record is None:
        return []
    lines = ["", f"## {SNOOZE_SECTION_LABEL.title()}", ""]
    lines.append(f"> **Until:** {_render_instant(record.until)}")
    lines.append(
        f"> **Snoozed by:** `{md_code(record.snoozed_by)}`"
        f" · {_render_instant(record.snoozed_at)}"
    )
    if plus_one := snooze_plus_one_label(issue):
        lines.append(f"> **+1 target:** {md_escape(plus_one)}")
    if record.reason:
        lines.append(">")
        lines.extend(
            f"> {line}" if line else ">"
            for line in _bounded_prose(record.reason).splitlines()
        )
    return lines


def render_flag(issue: Issue) -> list[str]:
    """Render stable feature-flag identity for published bead pages."""
    fields = flag_fields(issue)
    if fields is None:
        return []
    return [
        "",
        "## Flag",
        "",
        f"- **Key:** `{md_code(fields.key)}`",
        f"- **Remove by date:** `{md_code(fields.remove_by_date)}`",
        f"- **Remove by release:** `v{md_code(fields.remove_by_release)}`",
        "- **Due states:** `live`, `soon`, `due`",
    ]


def render_close_history(issue: Issue) -> list[str]:
    """Render bounded, structurally safe archived close callouts."""

    if not issue.close_history:
        return []
    lines = ["", f"## {REOPEN_SECTION_LABEL.title()}", ""]
    records = close_history_display_order(issue.close_history)
    for index, record in enumerate(records):
        if index:
            lines.append("")
        lines.append(f"> {close_record_label(record)}")
        lines.append(">")
        reason = record.close_reason if record.close_reason else "(none)"
        lines.extend(
            f"> {line}" if line else ">" for line in _bounded_prose(reason).splitlines()
        )
        lines.append(">")
        lines.append(f"> {close_record_reopened_label(record)}")
    return lines


def render_contributions(
    issue: Issue,
    *,
    plan_links: PlanLinkResolver | None,
) -> list[str]:
    """Render what each follower did, one bullet per agent."""

    if not issue.contributions:
        return []
    lines = ["", f"## {CONTRIBUTIONS_SECTION_LABEL}", ""]
    for contribution in issue.contributions:
        summary = contribution.summary or "no summary"
        lines.append(
            f"- `{md_code(contribution.agent)}`"
            f" · {md_escape(contribution_facts_label(contribution))}"
            f" · {md_escape(summary)}"
        )
        lines.extend(
            f"  - {_reference_item(reference, plan_links)}"
            for reference in contribution.refs
        )
        if contribution.more_refs:
            lines.append(f"  - +{contribution.more_refs} more")
    return lines


def _breadcrumb(issue: Issue) -> str:
    root = bead_lineage_root(issue.id)
    if issue.id == root:
        return f"[Bead Pages](../README.md) / {md_escape(issue.id)}"
    parent = issue.parent_id or root
    parent_href = "README.md" if parent == root else f"{parent}.md"
    return (
        "[Bead Pages](../README.md) / "
        f"[{md_escape(parent)}]({parent_href}) / {md_escape(issue.id)}"
    )


def _primary_facts(issue: Issue) -> str:
    values = [
        f"**Status:** {status_icon(issue.status)} {issue.status.value}",
        f"**Type:** {bead_type_presentation(issue.issue_type).glyph}"
        f" {issue.issue_type.value}",
    ]
    if issue.tier is not None:
        values.append(f"**Tier:** {issue.tier.value}")
    if issue.issue_type is IssueType.TASK:
        task_presentation = task_type_presentation(issue.task_type)
        task_slug = issue_task_type_slug(issue.task_type)
        values.append(f"**Task type:** {task_presentation.glyph} {md_code(task_slug)}")
    fields = flag_fields(issue)
    if fields is not None:
        glyph = FLAG_GLYPH
        values.append(f"**Flag:** {glyph} `{md_code(fields.key)}`")
    if badge := plus_one_badge(issue.plus_one_count):
        values.append(f"**+1 reports:** {badge}")
    if badge := post_close_plus_one_badge(post_close_plus_one_count(issue)):
        values.append(f"**Post-close +1:** {md_escape(badge)}")
    if badge := reopen_badge(len(issue.close_history)):
        values.append(f"**{REOPEN_GLYPH} Reopened:** {badge}")
    if issue.status == Status.CLOSED:
        resolution = issue.resolution.value if issue.resolution else "(unrecorded)"
        values.insert(1, f"**Resolution:** {resolution}")
    return " · ".join(values)


def _works_on_fact(detail: IssueDetail) -> str:
    issue = detail.issue
    if issue.works_on is None or detail.works_on is None:
        return ""
    bead_id = issue.works_on.bead_id
    named = detail.works_on.issue
    if named is None:
        target = f"{md_escape(bead_id)} (not found)"
    else:
        href = relative_page_url(bead_page_path(issue.id), bead_page_path(bead_id))
        target = f"[{md_escape(bead_id)}]({href}) · {md_cell(named.title)}"
    return f"**{WORKS_ON_LABEL}:** {target} · {works_on_close_label(issue.works_on)}"


def _ownership_facts(issue: Issue, resolver: PlanLinkResolver | None) -> str:
    values: list[str] = []
    if issue.owner:
        values.append(f"**Owner:** `{md_code(issue.owner)}`")
    if issue.created_by:
        values.append(
            f"**Created by:** {_created_by_value(issue.created_by, resolver)}"
        )
    if issue.assignee:
        values.append(f"**Assignee:** `{md_code(issue.assignee)}`")
    if issue.size is not None:
        values.append(f"**Size:** {issue.size.value}")
    return " · ".join(values)


def _created_by_value(
    created_by: str,
    resolver: PlanLinkResolver | None,
) -> str:
    label = md_escape(created_by)
    target = None
    if isinstance(resolver, _AgentLinkResolver):
        target = resolver.agent_url(created_by)
    return f"[{label}]({target})" if target else f"`{md_code(created_by)}`"


def _lifecycle_facts(issue: Issue) -> str:
    values: list[str] = []
    if issue.created_at:
        values.append(f"**Created:** {_render_instant(issue.created_at)}")
    if issue.closed_at:
        values.append(f"**Closed:** {_render_instant(issue.closed_at)}")
    return " · ".join(values)


def _plan_fact(
    detail: IssueDetail,
    resolver: PlanLinkResolver | None,
) -> str:
    if detail.plan is None:
        return ""
    plan_ref = detail.plan.path
    label = plan_ref.removeprefix(PLAN_REFERENCE_PREFIX)
    target = resolver.plan_url(plan_ref) if resolver is not None else None
    rendered = md_escape(label)
    if target:
        rendered = f"[{rendered}]({target})"
    return f"**Plan:** {rendered}"


def _reference_item(reference: str, resolver: PlanLinkResolver | None) -> str:
    label = md_escape(reference)
    target = _reference_url(reference, resolver)
    return f"[{label}]({target})" if target else label


def _reference_url(reference: str, resolver: PlanLinkResolver | None) -> str | None:
    """Return the hosted URL for *reference*, or ``None`` when there is none."""

    if resolver is None:
        return None
    if isinstance(resolver, _ArtifactLinkResolver):
        try:
            return resolver.artifact_url(reference)
        except Exception:
            return None
    from sase.artifact_ref_operations import parse_artifact_ref

    try:
        parsed = parse_artifact_ref(reference)
    except Exception:
        return None
    payload = parsed.payload
    try:
        if parsed.kind_type == "document" and parsed.kind == PLAN_REFERENCE_KIND:
            return resolver.plan_url(parsed.rendered)
        if parsed.kind_type == "bead" and payload.id:
            if isinstance(resolver, _BeadLinkResolver):
                return resolver.bead_url(payload.id)
        elif parsed.kind_type == "agent" and payload.name:
            if isinstance(resolver, _AgentLinkResolver):
                return resolver.agent_url(payload.name)
        elif parsed.kind_type == "commit" and payload.sha:
            if isinstance(resolver, _CommitLinkResolver):
                return resolver.commit_url(payload.sha)
    except Exception:
        return None
    return None


def _render_instant(value: str) -> str:
    label = bead_instant_label(value)
    if label == BEAD_TIME_UNKNOWN_LABEL:
        return md_escape(value)
    return label


def _bounded_section(section: Mapping[str, Any]) -> str:
    """Render a section's parts within one length limit that they share."""
    parts = task_type_section_parts(section)
    titled = (
        [(None, str(section["value"]))]
        if parts is None
        else [(part.heading, part.text) for part in parts]
    )
    blocks: list[str] = []
    room = MAX_RENDERED_PROSE_CHARS
    hidden = 0
    for heading, raw_text in titled:
        text = _normalized_prose(raw_text)
        heading_length = len(heading or "")
        if hidden or heading_length > room:
            hidden += heading_length + len(text)
            continue
        room -= heading_length
        if heading is not None:
            blocks.append(section_heading_markdown(heading))
        # Escaping top-level fences and headings keeps a cut one from
        # swallowing what follows.
        if visible := _neutralized_prose(text[:room].rstrip()):
            blocks.append(preserve_markdown_line_breaks(visible))
        hidden = max(0, len(text) - room)
        room = max(0, room - len(text))
    if hidden:
        blocks.append(_hidden_prose_line(hidden))
    return "\n\n".join(blocks)


def _bounded_prose(value: str) -> str:
    normalized = _normalized_prose(value)
    visible = _neutralized_prose(normalized[:MAX_RENDERED_PROSE_CHARS].rstrip())
    hidden = max(0, len(normalized) - MAX_RENDERED_PROSE_CHARS)
    return f"{visible}\n\n{_hidden_prose_line(hidden)}" if hidden else visible


def _normalized_prose(value: str) -> str:
    return value.replace("\r\n", "\n").replace("\r", "\n").strip()


def _neutralized_prose(value: str) -> str:
    return "\n".join(_neutralize_structural_line(line) for line in value.splitlines())


def _hidden_prose_line(hidden: int) -> str:
    return f"… and {hidden} more characters"


def _neutralize_structural_line(line: str) -> str:
    return _STRUCTURAL_PROSE_RE.sub(r"\1\\\2", line, count=1)


__all__ = [
    "MAX_RENDERED_PROSE_CHARS",
    "PlanLinkResolver",
    "page_attachment_entries",
    "render_attachments",
    "render_flag",
    "render_close_history",
    "render_contributions",
    "render_identity",
    "render_plus_one_evidence",
    "render_prose_sections",
    "render_references",
]
