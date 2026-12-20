"""Mobile-safe structured macro catalog projection.

By default string defaults are redacted (``default_display`` is ``None``).
Pass ``include_string_defaults=True`` only for local, non-network consumers
(such as the TUI); the mobile gateway must never pass it.
"""

from __future__ import annotations

from ._catalog_format import MAX_MOBILE_CONTENT_PREVIEW_CHARS, format_inputs
from ._catalog_models import (
    StructuredCatalogAttachment,
    StructuredCatalogEntry,
    StructuredCatalogInput,
    StructuredCatalogProjection,
    StructuredCatalogSkipped,
    StructuredCatalogSource,
    StructuredCatalogStats,
    NoMacrosFound,
    PdfEngineUnavailable,
)
from ._catalog_render import build_macros_catalog
from ._catalog_sources import (
    definition_path,
    gather_structured_entries,
    safe_file_size,
    safe_path_display,
    source_path_display,
)
from sase.macro.models import UNSET, InputArg
from sase.macro.project_identity import canonical_macro_project
from sase.macro.reference_display import (
    workflow_kind_value,
    workflow_reference_insertion,
    workflow_reference_prefix,
)


def build_structured_macros_catalog(
    *,
    project: str | None = None,
    source: str | None = None,
    tag: str | None = None,
    query: str | None = None,
    include_pdf: bool = False,
    limit: int | None = None,
    include_string_defaults: bool = False,
) -> StructuredCatalogProjection:
    """Return a mobile-safe structured macro catalog projection.

    This path intentionally gathers and filters macro metadata without
    requiring an HTML/PDF renderer. PDF generation is best-effort and only runs
    when explicitly requested.

    The projection is mobile-safe by default: string defaults are redacted.
    Pass ``include_string_defaults=True`` only for local, non-network
    consumers (the TUI). The mobile helper must never pass it.
    """
    filtered_entries = filter_structured_catalog_entries(
        gather_structured_entries(),
        project=project,
        source=source,
        tag=tag,
        query=query,
    )
    total_count = len(filtered_entries)
    entries = filtered_entries
    if limit is not None:
        entries = entries[:limit]

    structured_entries = [
        structured_entry(entry, include_string_defaults=include_string_defaults)
        for entry in entries
    ]
    warnings: list[str] = []
    skipped: list[StructuredCatalogSkipped] = []
    attachment: StructuredCatalogAttachment | None = None

    if include_pdf:
        try:
            artifact = build_macros_catalog()
        except NoMacrosFound as exc:
            warnings.append("PDF catalog was not generated")
            skipped.append(
                StructuredCatalogSkipped(target="macro-catalog.pdf", reason=str(exc))
            )
        except PdfEngineUnavailable as exc:
            warnings.append("PDF catalog was not generated")
            skipped.append(
                StructuredCatalogSkipped(target="macro-catalog.pdf", reason=str(exc))
            )
        else:
            attachment = StructuredCatalogAttachment(
                display_name=artifact.pdf_path.name,
                content_type="application/pdf",
                byte_size=safe_file_size(artifact.pdf_path),
                path_display=safe_path_display(artifact.pdf_path),
                generated=True,
            )

    return StructuredCatalogProjection(
        entries=structured_entries,
        stats=StructuredCatalogStats(
            total_count=total_count,
            project_count=len(
                {entry.project for entry in filtered_entries if entry.project}
            ),
            skill_count=sum(1 for entry in filtered_entries if entry.is_skill),
            memory_count=sum(
                1 for entry in filtered_entries if entry.memory_type is not None
            ),
            pdf_requested=include_pdf,
        ),
        warnings=warnings,
        skipped=skipped,
        catalog_attachment=attachment,
    )


def filter_structured_catalog_entries(
    entries: list[StructuredCatalogSource],
    *,
    project: str | None,
    source: str | None,
    tag: str | None,
    query: str | None,
) -> list[StructuredCatalogSource]:
    normalized_project = canonical_macro_project(project)
    normalized_query = query.casefold() if query else None
    filtered: list[StructuredCatalogSource] = []
    for entry in entries:
        if normalized_project is not None and entry.project not in (
            None,
            normalized_project,
        ):
            continue
        if source is not None and entry.bucket != source:
            continue
        tag_values = [tag.value for tag in entry.workflow.tags]
        if tag is not None and tag not in tag_values:
            continue
        if normalized_query is not None and not structured_entry_matches_query(
            entry, tag_values, normalized_query
        ):
            continue
        filtered.append(entry)
    return filtered


def structured_entry_matches_query(
    entry: StructuredCatalogSource, tag_values: list[str], query: str
) -> bool:
    input_descriptions = [
        inp.description
        for inp in entry.workflow.inputs
        if not inp.is_step_input and inp.description
    ]
    haystack = "\n".join(
        part
        for part in (
            entry.name,
            entry.description or "",
            entry.content,
            " ".join(tag_values),
            " ".join(input_descriptions),
        )
        if part
    )
    return query in haystack.casefold()


def structured_entry(
    entry: StructuredCatalogSource, *, include_string_defaults: bool = False
) -> StructuredCatalogEntry:
    input_signature = format_inputs(entry.workflow.inputs) or None
    return StructuredCatalogEntry(
        name=entry.name,
        display_label=display_label(entry.name),
        insertion=workflow_reference_insertion(entry.name, entry.workflow),
        reference_prefix=workflow_reference_prefix(entry.workflow),
        kind=workflow_kind_value(entry.workflow),
        description=entry.description,
        source_bucket=entry.bucket,
        project=entry.project,
        tags=sorted(tag.value for tag in entry.workflow.tags),
        input_signature=input_signature,
        inputs=structured_inputs(
            entry.workflow.inputs, include_string_defaults=include_string_defaults
        ),
        is_skill=entry.is_skill,
        skill_name=entry.skill_name,
        memory_type=entry.memory_type,
        content_preview=content_preview(entry.content),
        source_path_display=source_path_display(entry),
        definition_path=definition_path(entry),
        task_dispatch=entry.workflow.task_dispatch,
    )


def structured_inputs(
    inputs: list[InputArg], *, include_string_defaults: bool = False
) -> list[StructuredCatalogInput]:
    rows: list[StructuredCatalogInput] = []
    for inp in inputs:
        if inp.is_step_input:
            continue
        rows.append(
            StructuredCatalogInput(
                name=inp.name,
                type=inp.type.value,
                required=inp.default is UNSET,
                default_display=default_display(
                    inp.default, include_strings=include_string_defaults
                ),
                position=len(rows),
                repeatable=inp.repeatable,
                keyword_only=inp.keyword_only,
                description=inp.description,
                choices=inp.choices,
                named_type=inp.named_type,
                value_role=inp.value_role,
            )
        )
    return rows


def default_display(default: object, *, include_strings: bool = False) -> str | None:
    if default is UNSET or default is None:
        return None
    if isinstance(default, str):
        if not include_strings or default == "":
            return None
        return default
    if isinstance(default, bool):
        return "true" if default else "false"
    if isinstance(default, (int, float)):
        return str(default)
    return None


def display_label(name: str) -> str:
    label = name.replace("_", " ").replace("-", " ").strip()
    return label or name


def content_preview(content: str) -> str | None:
    text = content.strip()
    if not text:
        return None
    if len(text) <= MAX_MOBILE_CONTENT_PREVIEW_CHARS:
        return text
    return text[:MAX_MOBILE_CONTENT_PREVIEW_CHARS].rstrip() + "..."


_filter_structured_catalog_entries = filter_structured_catalog_entries
_structured_entry_matches_query = structured_entry_matches_query
_structured_entry = structured_entry
_structured_inputs = structured_inputs
_default_display = default_display
_display_label = display_label
_content_preview = content_preview
