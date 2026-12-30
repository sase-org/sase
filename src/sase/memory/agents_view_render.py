"""Markdown, JSON, and Rich rendering for ``AGENTS.md`` project-rules views."""

from __future__ import annotations

from rich.console import Group, RenderableType
from rich.markdown import Markdown
from rich.table import Table
from rich.text import Text

from sase.cli_show_palette import PATH_COLOR, SECTION_COLOR
from sase.memory.agents_view import (
    AGENTS_VIEW_CANONICAL_PATH,
    ResolvedAgentsView,
)

_ACCENT = SECTION_COLOR


def _omitted_line(omitted: tuple[str, ...]) -> str | None:
    if not omitted:
        return None
    if len(omitted) == 1:
        items = omitted[0]
    elif len(omitted) == 2:
        items = f"{omitted[0]} and {omitted[1]}"
    else:
        items = f"{', '.join(omitted[:-1])}, and {omitted[-1]}"
    return f"Left out (already in your SASE instructions): {items}."


def _checkout_line(view: ResolvedAgentsView) -> str:
    return f"Memory of {view.project_name}, read from {view.checkout}"


def _trimmed_sections_markdown(view: ResolvedAgentsView) -> list[str]:
    sections: list[str] = []

    if view.linked_repos:
        repo_lines = [
            "## Linked Repositories",
            "",
            *(f"- `{repo.name}`: {repo.description}" for repo in view.linked_repos),
        ]
        sections.append("\n".join(repo_lines))

    if view.core_notes:
        core_body = "\n\n".join(note.section_markdown for note in view.core_notes)
        sections.append(f"## Core Memory\n\n{core_body}")

    if view.reference_notes:
        if view.commands.foreign:
            intro = (
                "Read a note below with its command before working in its domain; "
                "do not open the files directly."
            )
        else:
            intro = (
                "Read a note below with your `/sase_memory_read` skill before "
                "working in its domain; do not open the files directly."
            )
        entry_lines: list[str] = []
        for index, ref in enumerate(view.reference_notes, start=1):
            line = f"{index}. **`{ref.canonical_path}`**"
            if ref.description:
                line = f"{line} - {ref.description}"
            entry_lines.append(line)
            if ref.command is not None:
                entry_lines.append(f"   `{ref.command}`")
        sections.append("\n".join(["## Reference Memory", "", intro, "", *entry_lines]))

    if view.webs:
        intro = (
            "Each memory web below is a keyed collection. Read an on-demand "
            "roster or a strand with the commands shown under each web."
            if view.commands.foreign
            else (
                "Each memory web below is a keyed collection. Its descriptor is "
                "always loaded with its roster unless the descriptor says the "
                "roster loads on demand."
            )
        )
        web_body = "\n\n".join(web.section_markdown for web in view.webs)
        sections.append(f"## Memory Webs\n\n{intro}\n\n{web_body}")

    if view.custom_task_types:
        tt_lines: list[str] = ["## Custom Task Types", ""]
        for index, item in enumerate(view.custom_task_types, start=1):
            line = f"{index}. **{item.label}** (`{item.slug}`)"
            if item.summary:
                line = f"{line} - {item.summary}"
            tt_lines.append(line)
            if item.command is not None:
                tt_lines.append(f"   `{item.command}`")
            elif item.when_to_use and item.when_to_use != item.summary:
                tt_lines.append(f"   {item.when_to_use}")
        sections.append("\n".join(tt_lines))

    return sections


def agents_view_markdown(
    view: ResolvedAgentsView, *, include_checkout_line: bool = False
) -> str:
    """Render *view* as Markdown.

    When *include_checkout_line* is false, the caller (``selector_render``)
    has already printed the foreign target line naming the project and
    checkout.
    """
    if view.mode == "raw":
        text = view.raw_text or ""
        return text if text.endswith("\n") or not text else text + "\n"

    blocks: list[str] = []
    if include_checkout_line:
        blocks.append(_checkout_line(view))
    omitted_line = _omitted_line(view.omitted)
    if omitted_line is not None:
        blocks.append(omitted_line)
    sections = _trimmed_sections_markdown(view)
    if sections:
        blocks.extend(sections)
    elif omitted_line is not None:
        blocks.append(
            "_No project-specific linked repos, memory notes, webs, or custom task types._"
        )
    return "\n\n".join(blocks).rstrip("\n") + "\n"


def agents_view_json_payload(view: ResolvedAgentsView) -> dict[str, object]:
    """Return the JSON payload for *view*."""
    markdown = agents_view_markdown(view, include_checkout_line=False)
    payload: dict[str, object] = {
        "project": view.project_name,
        "canonical_path": AGENTS_VIEW_CANONICAL_PATH,
        "resolved_path": (
            None if view.resolved_path is None else str(view.resolved_path)
        ),
        "checkout": str(view.checkout),
        "mode": view.mode,
        "omitted": list(view.omitted),
        "linked_repos": [
            {"name": repo.name, "description": repo.description}
            for repo in view.linked_repos
        ],
        "core_notes": [
            {
                "path": note.relative_path,
                "canonical_path": note.canonical_path,
                "title": note.title,
                "body": note.section_markdown,
            }
            for note in view.core_notes
        ],
        "reference_notes": [
            {
                "path": ref.relative_path,
                "canonical_path": ref.canonical_path,
                "description": ref.description,
                **({} if ref.command is None else {"command": ref.command}),
            }
            for ref in view.reference_notes
        ],
        "webs": [
            {
                "slug": web.slug,
                "path": web.relative_path,
                "title": web.title,
                "roster_loading": web.roster_loading,
                "body": web.section_markdown,
                **(
                    {}
                    if web.roster_command is None
                    else {"roster_command": web.roster_command}
                ),
                **(
                    {}
                    if web.strand_command is None
                    else {"strand_command": web.strand_command}
                ),
            }
            for web in view.webs
        ],
        "custom_task_types": [
            {
                "slug": item.slug,
                "label": item.label,
                "summary": item.summary,
                "when_to_use": item.when_to_use,
                "source": item.source,
                **({} if item.command is None else {"command": item.command}),
            }
            for item in view.custom_task_types
        ],
        "markdown": markdown,
    }
    if view.mode == "raw":
        payload["body"] = view.raw_text or ""
    return payload


def agents_view_renderable(
    view: ResolvedAgentsView, *, include_checkout_line: bool = False
) -> Group:
    """Return the Rich renderable for *view*."""
    grid = Table.grid(expand=True, padding=(0, 0, 0, 2))
    grid.add_column(ratio=1, overflow="fold")
    grid.add_column(justify="right", no_wrap=True)

    left = Text()
    left.append("MEMORY", style=f"bold {_ACCENT}")
    left.append("  ")
    left.append(AGENTS_VIEW_CANONICAL_PATH, style=f"bold {PATH_COLOR}")
    mode_label = "raw file" if view.mode == "raw" else "trimmed view"
    grid.add_row(left, Text(f"{view.project_name} · {mode_label}", style="dim"))

    blocks: list[RenderableType] = [grid]
    if view.mode == "raw":
        blocks.append(Text(""))
        blocks.append(Markdown(view.raw_text or ""))
        return Group(*blocks)

    if include_checkout_line:
        blocks.append(Text(_checkout_line(view), style="dim"))
    omitted_line = _omitted_line(view.omitted)
    if omitted_line is not None:
        blocks.append(Text(omitted_line, style="dim"))
    sections = _trimmed_sections_markdown(view)
    if sections:
        blocks.append(Text(""))
        blocks.append(Markdown("\n\n".join(sections)))
    elif omitted_line is not None:
        blocks.append(Text(""))
        blocks.append(
            Text(
                "No project-specific linked repos, memory notes, webs, or custom task types.",
                style="dim",
            )
        )
    return Group(*blocks)


__all__ = [
    "agents_view_json_payload",
    "agents_view_markdown",
    "agents_view_renderable",
]
