"""Implementation of ``sase artifact read``."""

from __future__ import annotations

import argparse
from dataclasses import replace
import json
from pathlib import Path
import sys
from typing import cast

from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel

from sase.artifact_cli.references import (
    ResolvedArtifactReference,
    resolution_error_lines,
    resolved_file_path,
    resolve_query_reference,
)
from sase.artifact_read_links import (
    READ_NOT_RECORDED_NOTE,
    record_read_link,
    should_record_read_link,
)
from sase.artifact_read_log import (
    ArtifactReadError,
    ArtifactReadEvent,
    append_artifact_read_event,
    artifact_read_log_path,
    build_artifact_read_event,
)
from sase.artifact_refs import render_artifact_ref
from sase.cli_pager import PagerMode, page_or_print
from sase.core.artifact_consumption import (
    ArtifactConsumptionResolutionStatus,
    append_artifact_consumption_events,
    artifact_consumption_role,
    build_artifact_consumption_event,
)
from sase.core.rust import require_rust_binding
from sase.sdd.artifact_link_neighborhood import (
    neighborhood_footer,
    superseded_by_refs,
)
from sase.sdd.artifact_link_store import (
    canonicalize_artifact_link_ref,
    resolve_artifact_link_store,
)
from sase.sdd.frontmatter import parse_frontmatter
from sase.core.source_language_facade import logical_source_filename
from sase.pager.document import (
    PagerDocument,
    PagerOrigin,
    PagerSection,
    RawSourceSpec,
)
from sase.pager.link_context import (
    LinkAnchor,
    LinkResolutionContext,
    default_link_context,
    link_anchor_for_directory,
    merge_link_context,
    workspace_link_context,
)
from sase.pager.known_kinds import known_kinds_from_artifact_context
from sase.pager.owner import document_owner_from_artifact
from sase.pager.syntax_policy import (
    artifact_syntax_category,
    classify_source,
    is_openable_text_path,
    preview_has_nul,
)


_NON_TEXT_POINTER = "Open with `sase artifact open {ref}`."
_READ_NOT_RECORDED = READ_NOT_RECORDED_NOTE
_RESOLVED_STATUSES = frozenset({"exact", "drifted", "vcs_backed"})
_TEXT_KINDS = frozenset({"chat", "markdown", "plan", "document"})


def handle_read(args: argparse.Namespace) -> int:
    """Print an artifact after recording an audited read."""

    # One command builds the inventory (and the agent-name registry snapshot)
    # once no matter how many refs resolve through it. The sessions end before
    # output paging: the long-lived TUI never holds one open across actions.
    from sase.agent.names._registry import name_registry_load_session
    from sase.repo_inventory import repo_inventory_session

    with repo_inventory_session(), name_registry_load_session():
        return _handle_read_inner(args)


def _handle_read_inner(args: argparse.Namespace) -> int:
    result = resolve_query_reference(args)
    if result is None:
        return 1

    try:
        body, path = _prepare_body(result)
        recorded_link = result.target_project is None and should_record_read_link()
        _record_audit_and_consumption(
            result,
            reason=str(args.reason),
            recorded_link=recorded_link,
            resolved_path=path,
        )
        link_ref, link_rows = _link_neighborhood(result)
        if recorded_link:
            try:
                record_read_link(
                    render_artifact_ref(replace(result.parsed, fragment=None)),
                    reason=str(args.reason),
                    resolve_store=resolve_artifact_link_store,
                )
            except Exception as exc:  # noqa: BLE001 - still print the artifact
                print(f"Error: could not record read link: {exc}", file=sys.stderr)
        elif result.target_project is not None:
            print(
                "This read was audited without a link because the artifact belongs to another project.",
                file=sys.stderr,
            )
        else:
            print(_READ_NOT_RECORDED, file=sys.stderr)
        _print_neighborhood(link_ref, link_rows)
    except ArtifactReadError as exc:
        print(f"Error: {str(exc).removeprefix('Error: ')}", file=sys.stderr)
        return 1
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        print(f"Error: sase artifact read failed: {exc}", file=sys.stderr)
        return 1

    output_format = str(getattr(args, "format", "markdown") or "markdown")
    line_limit = getattr(args, "lines", None)
    if isinstance(line_limit, int) and line_limit > 0:
        body = "\n".join(body.splitlines()[:line_limit])
        if body and not body.endswith("\n"):
            body += "\n"

    if output_format == "json":
        json.dump(
            {
                "reference": result.canonical_reference,
                "kind": result.parsed.kind,
                "recorded_link": recorded_link,
                "path": None if path is None else str(path),
                "text": body,
            },
            sys.stdout,
            indent=2,
        )
        sys.stdout.write("\n")
        return 0

    if output_format == "rich":
        _print_rich(result, body)
        return 0
    _page_markdown(result, body)
    return 0


def _prepare_body(result: ResolvedArtifactReference) -> tuple[str, Path | None]:
    if result.parsed.kind_type in {"stitch", "commit"}:
        return _stitch_body(result), result.resolution.resolved_path
    if result.parsed.kind_type == "goal":
        return goal_card_body(result), result.resolution.resolved_path

    path = None
    if result.is_filesystem_backed or result.parsed.kind_type == "file":
        try:
            path = resolved_file_path(result)
        except (ImportError, OSError, RuntimeError, ValueError):
            path = result.resolution.resolved_path

    if path is not None and _is_text_path(path, result):
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError, ValueError):
            return _binary_card(result, path), path
        if result.parsed.kind == "attachment":
            try:
                from sase.bead.show_images import sanitize_text_line

                text = "\n".join(
                    sanitize_text_line(line) for line in text.splitlines()
                ) + ("\n" if text.endswith("\n") else "")
            except Exception:
                pass
            return text, path
        return _strip_managed_text(text), path

    if path is not None:
        return _binary_card(result, path), path

    if result.resolution.status not in _RESOLVED_STATUSES:
        raise ArtifactReadError("\n".join(resolution_error_lines(result)))
    return _binary_card(result, path), path


def goal_card_body(result: ResolvedArtifactReference) -> str:
    """Render the markdown goal card for ``read`` and ``open``."""
    from sase.artifact_providers.builtin_entry_goal import goal_now
    from sase.core.goal_ledger_facade import goal_card_markdown, goal_card_view
    from sase.goals.store import resolve_goal_ledger

    goal_id = result.parsed.payload.id or ""
    project = None if result.entry is None else result.entry.project_display_name
    if project is None:
        raise ArtifactReadError(
            "\n".join(resolution_error_lines(result)),
        )
    ledger = resolve_goal_ledger(project)
    card = goal_card_view(ledger.root, goal_id, goal_now())
    return goal_card_markdown(card)


def _strip_managed_text(text: str) -> str:
    stripped = str(require_rust_binding("links_block_strip")(text))
    stripped = str(require_rust_binding("referenced_by_block_strip")(stripped))
    _frontmatter, body, had_frontmatter = parse_frontmatter(stripped)
    return body if had_frontmatter else stripped


def _stitch_body(result: ResolvedArtifactReference) -> str:
    properties: dict[str, str] = {}
    if result.entry is not None:
        properties = dict(result.entry.properties)
    lines = [
        f"kind: {result.parsed.kind}",
        f"reference: {result.canonical_reference}",
        f"status: {result.resolution.status}",
        f"locator: {result.resolution.locator or '-'}",
        f"subject: {properties.get('subject') or '-'}",
        f"author: {properties.get('author') or '-'}",
        f"repo: {properties.get('repo') or '-'}",
        f"sha: {properties.get('sha') or '-'}",
    ]
    return "\n".join(lines) + "\n"


def _binary_card(result: ResolvedArtifactReference, path: Path | None) -> str:
    kind = result.file.kind if result.file is not None else result.parsed.kind
    mime = result.file.mime_type if result.file is not None else None
    open_ref = result.canonical_reference
    if result.target_project and result.context and result.context.selected_project:
        open_ref = f"-p {result.context.selected_project} {open_ref}"
    lines = [
        f"kind: {kind}",
        f"reference: {result.canonical_reference}",
        f"mime_type: {mime or '-'}",
        f"path: {path if path is not None else '-'}",
        _NON_TEXT_POINTER.format(ref=open_ref),
    ]
    return "\n".join(lines) + "\n"


def _record_audit_and_consumption(
    result: ResolvedArtifactReference,
    *,
    reason: str,
    recorded_link: bool,
    resolved_path: Path | None = None,
) -> None:
    canonical = render_artifact_ref(replace(result.parsed, fragment=None))
    event: ArtifactReadEvent = build_artifact_read_event(
        ref=canonical,
        reason=reason,
        recorded_link=recorded_link,
        target_project=result.target_project,
        resolved_path=resolved_path,
    )
    append_artifact_read_event(event, log_path=artifact_read_log_path(event.project))
    if result.resolution.status not in _RESOLVED_STATUSES:
        return
    fragment = None
    if result.parsed.fragment is not None:
        fragment = result.canonical_reference[len(canonical) + 1 :]
    artifact_id = None
    if (
        result.parsed.kind_type == "file"
        and result.parsed.payload.source is not None
        and result.parsed.payload.digest is not None
    ):
        artifact_id = f"{result.parsed.payload.source}:{result.parsed.payload.digest}"
    path = result.resolution.resolved_path
    status = result.resolution.status
    if status not in {"exact", "drifted", "vcs_backed"}:
        return
    consumption = build_artifact_consumption_event(
        ref=canonical,
        ref_kind=result.parsed.kind,
        fragment=fragment,
        role=artifact_consumption_role(
            result.parsed.kind_type, result.parsed.kind, path
        ),
        artifact_id=artifact_id,
        resolved_path=path,
        resolution_status=cast(ArtifactConsumptionResolutionStatus, status),
    )
    try:
        append_artifact_consumption_events((consumption,))
    except OSError as exc:
        raise ArtifactReadError(
            f"could not record artifact consumption event: {exc}"
        ) from exc


def _link_neighborhood(
    result: ResolvedArtifactReference,
) -> tuple[str | None, tuple[dict[str, object], ...]]:
    """Load the stored link rows touching *result*, before this read is recorded."""

    try:
        canonical = canonicalize_artifact_link_ref(
            render_artifact_ref(replace(result.parsed, fragment=None))
        )
    except Exception:  # noqa: BLE001 - neighborhood lookup is best-effort
        return None, ()
    return canonical, result.link_rows(canonical)


def _print_neighborhood(
    canonical: str | None, rows: tuple[dict[str, object], ...]
) -> None:
    if canonical is None or not rows:
        return
    superseded_by = superseded_by_refs(canonical, rows)
    if superseded_by:
        print(f"warning: superseded by {', '.join(superseded_by)}", file=sys.stderr)
    footer = neighborhood_footer(canonical, rows)
    if footer is not None:
        print(footer, file=sys.stderr)


def _is_text_path(path: Path, result: ResolvedArtifactReference) -> bool:
    kind = result.file.kind if result.file is not None else result.parsed.kind
    mime = result.file.mime_type if result.file is not None else None
    if result.parsed.kind == "attachment":
        return is_openable_text_path(
            path,
            logical_filename=path.name,
            mime=mime,
        )
    if kind in _TEXT_KINDS or result.parsed.kind_type in {"chat", "document"}:
        return not preview_has_nul(path)
    return is_openable_text_path(
        path,
        logical_filename=_logical_filename(result, path),
        mime=mime,
    )


def _logical_filename(
    result: ResolvedArtifactReference,
    path: Path | None,
) -> str | None:
    artifact_file = result.file
    return logical_source_filename(
        source_path=None if artifact_file is None else artifact_file.source_path,
        vcs_relpath=None if artifact_file is None else artifact_file.vcs_relpath,
        resolved_path=None if path is None else str(path),
    )


def _print_rich(result: ResolvedArtifactReference, body: str) -> None:
    console = Console()
    console.print(
        Panel(
            Markdown(body) if body.strip() else "[dim](empty)[/dim]",
            title=result.canonical_reference,
            border_style="cyan",
        )
    )


def _page_markdown(result: ResolvedArtifactReference, body: str) -> None:
    body = _ensure_trailing_newline(body)
    bead_id_prefixes: tuple[str, ...] = ()
    if result.parsed.kind_type == "bead":
        bead_id = result.parsed.payload.id
        if bead_id:
            from sase.pager.bead_prefixes import pager_bead_id_prefixes

            bead_id_prefixes = pager_bead_id_prefixes((bead_id,))
    page_or_print(
        body,
        mode=PagerMode.ALWAYS,
        document=PagerDocument(
            sections=(
                PagerSection(
                    identity=result.canonical_reference,
                    title=result.canonical_reference,
                    kind=_pager_section_kind(result),
                    body=body,
                    subject_ref=result.canonical_reference,
                    raw_source=_artifact_raw_source(result, body),
                    origin=_pager_origin(result),
                    owner=document_owner_from_artifact(result),
                    known_kinds=known_kinds_from_artifact_context(result.context),
                    bead_id_prefixes=bead_id_prefixes,
                ),
            ),
            title=result.canonical_reference,
            origin=_pager_origin(result),
            link_context=_pager_link_context(result),
        ),
    )


def _artifact_raw_source(
    result: ResolvedArtifactReference,
    body: str,
) -> RawSourceSpec | None:
    kind_type = result.parsed.kind_type
    kind = result.file.kind if result.file is not None else result.parsed.kind
    category = artifact_syntax_category(kind_type=kind_type, kind=kind)
    if category == "formatted":
        return None
    if body.startswith("kind:") and "Open with `sase artifact open" in body:
        return None
    return classify_source(
        category=category,
        logical_filename=_logical_filename(result, result.resolution.resolved_path),
        source=body,
    )


def _pager_link_context(result: ResolvedArtifactReference) -> LinkResolutionContext:
    owner = document_owner_from_artifact(result)
    artifact_file = result.file
    if artifact_file is not None and artifact_file.workspace_dir:
        context = workspace_link_context(artifact_file.workspace_dir)
        return LinkResolutionContext(anchors=context.anchors, owner=owner)

    anchors: list[LinkAnchor] = []
    resolved_path = result.resolution.resolved_path
    if resolved_path is not None:
        parent = link_anchor_for_directory(
            resolved_path if resolved_path.is_dir() else resolved_path.parent
        )
        if parent is not None:
            anchors.append(parent)
    if result.context is not None:
        for repository in result.context.repositories:
            for checkout in repository.checkout_paths:
                anchor = link_anchor_for_directory(checkout)
                if anchor is not None:
                    anchors.append(anchor)
    merged = merge_link_context(anchors, default_link_context(), owner=owner)
    if merged is not None:
        return merged
    return LinkResolutionContext(owner=owner)


def _pager_section_kind(result: ResolvedArtifactReference) -> str:
    if result.parsed.kind_type == "bead":
        return "bead"
    return "file"


def _pager_origin(result: ResolvedArtifactReference) -> PagerOrigin:
    if result.parsed.kind_type == "bead":
        return PagerOrigin.BEAD
    return PagerOrigin.FILE


def _ensure_trailing_newline(text: str) -> str:
    return text if text.endswith("\n") else f"{text}\n"


__all__ = ["goal_card_body", "handle_read"]
