"""Shared artifact-reference normalization, resolution, and serialization."""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, replace
from pathlib import Path
import re
import sys
from typing import TYPE_CHECKING, Any

from sase.artifact_providers.builtin_entries import resolve_builtin_entry
from sase.artifact_ref_models import ArtifactEntry
from sase.artifact_ref_prompt_context import explicit_prompt_ref_context
from sase.artifact_refs import (
    ArtifactRef,
    ArtifactRefContext,
    ArtifactRefResolution,
    artifact_ref_resolution_hint,
    launch_artifact_ref_context,
    parse_artifact_ref,
    resolve_artifact_ref,
)
from sase.core.artifact_file_query_facade import query_artifact_files
from sase.core.artifact_consumption_query import ArtifactConsumptionSummary
from sase.core.artifact_file_types import (
    ArtifactFile,
    artifact_file_to_dict,
)
from sase.core.artifact_file_vcs import materialize_artifact_file


if TYPE_CHECKING:
    from sase.sdd.artifact_link_store import ArtifactLinkStore


_BARE_FILE_ID_RE = re.compile(r"^(?:default|explicit):[0-9a-f]{24}$")


@dataclass(frozen=True, slots=True)
class ResolvedArtifactReference:
    """One parsed reference, its single resolution, and optional file row."""

    input: str
    canonical_reference: str
    parsed: ArtifactRef
    resolution: ArtifactRefResolution
    file: ArtifactFile | None
    context: ArtifactRefContext | None = None
    consumption: ArtifactConsumptionSummary | None = None
    entry: ArtifactEntry | None = None
    target_project: str | None = None
    link_store: ArtifactLinkStore | None = None
    fallback_error: str | None = None

    def link_rows(self, reference: str) -> tuple[dict[str, Any], ...]:
        """Read only this reference's neighborhood, even on a lookup failure."""
        from sase.sdd.artifact_link_neighborhood import load_neighborhood_rows
        from sase.sdd.artifact_link_store import canonicalize_artifact_link_ref

        try:
            canonical = canonicalize_artifact_link_ref(reference)
            if self.link_store is not None:
                return self.link_store.load_artifact_rows(canonical)
            if self.target_project is None:
                return load_neighborhood_rows(canonical)
        except Exception:  # noqa: BLE001 - link discovery is best effort
            pass
        return ()

    @property
    def is_filesystem_backed(self) -> bool:
        return self.parsed.kind_type in {
            "chat",
            "document",
            "file",
            "bead",
            "agent",
            "goal",
        }

    def to_json_dict(self) -> dict[str, Any]:
        return {
            "reference": self.canonical_reference,
            "kind": self.parsed.kind,
            "fragment": (
                None if self.parsed.fragment is None else asdict(self.parsed.fragment)
            ),
            "file": (None if self.file is None else artifact_file_json_dict(self.file)),
            "resolution": _resolution_json_dict(self.resolution),
            "consumption": (
                None if self.consumption is None else self.consumption.to_json_dict()
            ),
            "entry": None if self.entry is None else self.entry.to_wire(),
        }


def _normalize_artifact_reference(value: str) -> str:
    """Expand the supported bare artifact-file id sugar."""

    stripped = value.strip()
    if _BARE_FILE_ID_RE.fullmatch(stripped):
        return f"file:{stripped}"
    return stripped


def resolve_cli_reference(
    value: str,
    *,
    context: ArtifactRefContext | None = None,
) -> ResolvedArtifactReference:
    """Parse, canonically render, resolve once, and attach file metadata.

    Builtin kinds (``stitch``, ``patch``, short-id ``bead``, ``agent``,
    ``goal``) resolve through the same Python dispatcher the prompt path
    uses, so ``sase artifact show stitch:<sha>`` behaves like a prompt's
    ``@stitch``. The CLI's own working directory is the intentional source
    of the resolution context here, unlike the prompt path.
    """

    normalized = _normalize_artifact_reference(value)
    parsed = parse_artifact_ref(normalized)
    return _resolve_parsed_reference(value, parsed, context)


def resolve_cli_document(value: str) -> ResolvedArtifactReference:
    """Resolve *value* here, then in the project's hidden clone of its sidecar.

    A workspace may hold no checkout of a sidecar, or an old one. This is how
    ``sase artifact read`` finds a document, and it may fetch.
    """
    from sase.artifact_cli.project_query import resolve_hidden_document

    result = resolve_cli_reference(value)
    if (
        result.resolution.status != "missing"
        or result.parsed.kind_type != "document"
        or result.parsed.kind == "attachment"
        or result.context is None
    ):
        return result
    return resolve_hidden_document(value, result.parsed, result.context, local=result)


def resolve_query_reference(
    args: argparse.Namespace,
) -> ResolvedArtifactReference | None:
    """Resolve an explicit artifact command's reference, printing any error."""
    try:
        return resolve_cli_query(args.reference, getattr(args, "project", None))
    except (LookupError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
    except (RuntimeError, ValueError) as exc:
        print(f"Error: malformed artifact reference: {exc}", file=sys.stderr)
    return None


def resolve_cli_query(value: str, project: str | None) -> ResolvedArtifactReference:
    """Resolve *value* as ``sase artifact read`` does, in *project* or here.

    May fetch a document. Raises ``LookupError`` for an unknown project.
    """
    from sase.artifact_cli.project_query import query_project, resolve_hidden_document

    target = query_project(project) if project is not None else None
    if target is None:
        return resolve_cli_document(value)

    key, store, context = target
    parsed = parse_artifact_ref(_normalize_artifact_reference(value))
    if parsed.kind_type == "document" and parsed.kind != "attachment":
        return resolve_hidden_document(value, parsed, context, target=(key, store))

    result = _resolve_parsed_reference(value, parsed, context, project_key=key)
    return replace(result, target_project=key)


def _resolve_parsed_reference(
    value: str,
    parsed: ArtifactRef,
    context: ArtifactRefContext | None,
    *,
    project_key: str | None = None,
) -> ResolvedArtifactReference:
    if parsed.kind == "attachment":
        return _resolve_attachment_reference(
            value, parsed, context=context, project_key=project_key
        )
    resolved_context = context or launch_artifact_ref_context(is_home_mode=False)
    ref_context = explicit_prompt_ref_context(resolved_context, project_key=project_key)
    outcome = resolve_builtin_entry(
        parsed, context=resolved_context, ref_context=ref_context
    )
    if outcome is not None:
        resolution = ArtifactRefResolution(
            schema_version=parsed.schema_version,
            status=outcome.status,
            rendered=outcome.canonical_reference or parsed.rendered,
            locator=outcome.locator,
            resolved_path=outcome.resolved_path,
            candidates=outcome.candidates,
            diagnostic=outcome.diagnostic,
        )
    else:
        resolution = resolve_artifact_ref(parsed, context=resolved_context)
    canonical = resolution.rendered
    file_record = (
        _find_file_record(parsed, context=resolved_context)
        if parsed.kind_type == "file"
        else None
    )
    return ResolvedArtifactReference(
        input=value,
        canonical_reference=canonical,
        parsed=parsed,
        resolution=resolution,
        file=file_record,
        context=resolved_context,
        entry=None if outcome is None else outcome.entry,
    )


def artifact_file_json_dict(artifact_file: ArtifactFile) -> dict[str, Any]:
    """Serialize every artifact-file field plus its durable reference."""

    payload = artifact_file_to_dict(artifact_file)
    payload["ref"] = f"file:{artifact_file.id}"
    return payload


def _resolution_json_dict(
    resolution: ArtifactRefResolution,
) -> dict[str, object]:
    """Serialize stable resolution details, including every candidate path."""

    return {
        "status": resolution.status,
        "rendered": resolution.rendered,
        "locator": resolution.locator,
        "resolved_path": (
            None if resolution.resolved_path is None else str(resolution.resolved_path)
        ),
        "candidates": list(resolution.candidates),
    }


def resolution_error_lines(result: ResolvedArtifactReference) -> list[str]:
    """Return concise diagnostics for an unresolved CLI reference."""

    lines = [
        f"Error: artifact reference {result.canonical_reference!r} resolved "
        f"with status {result.resolution.status!r}"
    ]
    if result.resolution.locator:
        lines.append(f"locator: {result.resolution.locator}")
    if result.resolution.candidates:
        lines.append("candidates:")
        lines.extend(f"  {candidate}" for candidate in result.resolution.candidates)
    hint = artifact_ref_resolution_hint(
        result.parsed,
        result.resolution,
        context=result.context,
    )
    if hint is not None:
        lines.append(hint)
    if result.fallback_error:
        lines.append(f"Hidden clone lookup failed: {result.fallback_error}")
    return lines


def resolved_file_path(result: ResolvedArtifactReference) -> Path | None:
    """Return a live path, materializing a VCS-backed file row on demand."""

    if (
        result.resolution.status in {"exact", "drifted"}
        and result.resolution.resolved_path is not None
    ):
        return result.resolution.resolved_path
    if (
        result.resolution.status == "vcs_backed"
        and result.file is not None
        and result.context is not None
    ):
        return materialize_artifact_file(
            result.file,
            repositories=result.context.repositories,
        )
    return None


def _resolve_attachment_reference(
    value: str,
    parsed: ArtifactRef,
    *,
    context: ArtifactRefContext | None = None,
    project_key: str | None = None,
) -> ResolvedArtifactReference:
    """Resolve ``attachment:<bead-id>/<name>`` to its cached view path.

    Shared core behavior (kind registration and ``parse_artifact_ref``) stays
    in sase-core; Python owns I/O: roster lookup and CAS materialization.
    Unavailable attachments resolve with ``missing`` status and a dead-end
    diagnostic so ``path|open|read`` report gracefully.
    """
    from sase.artifact_refs import ArtifactRefResolution
    from sase.artifact_refs import launch_artifact_ref_context as _launch_context

    resolved_context = context or _launch_context(is_home_mode=False)
    payload_path = getattr(parsed.payload, "path", None) or ""
    bead_id, sep, name = payload_path.partition("/")
    bead_id, name = bead_id.strip(), name.strip()
    canonical = parsed.rendered
    if not bead_id or not sep or not name or "/" in name:
        resolution = ArtifactRefResolution(
            schema_version=parsed.schema_version,
            status="missing",
            rendered=canonical,
            locator=None,
            resolved_path=None,
            candidates=(),
            diagnostic=(
                f"malformed attachment reference {canonical!r}; "
                "want attachment:<bead-id>/<name>"
            ),
        )
        return ResolvedArtifactReference(
            input=value,
            canonical_reference=canonical,
            parsed=parsed,
            resolution=resolution,
            file=None,
            context=resolved_context,
            entry=None,
        )
    try:
        from sase.bead.attachment_resolve import materialize_attachment_view
    except Exception as exc:
        resolution = ArtifactRefResolution(
            schema_version=parsed.schema_version,
            status="missing",
            rendered=canonical,
            locator=None,
            resolved_path=None,
            candidates=(),
            diagnostic=f"attachment support unavailable: {exc}",
        )
        return ResolvedArtifactReference(
            input=value,
            canonical_reference=canonical,
            parsed=parsed,
            resolution=resolution,
            file=None,
            context=resolved_context,
            entry=None,
        )
    try:
        view = materialize_attachment_view(bead_id, name, project_key=project_key)
    except (KeyError, ValueError, RuntimeError) as exc:
        resolution = ArtifactRefResolution(
            schema_version=parsed.schema_version,
            status="missing",
            rendered=canonical,
            locator=None,
            resolved_path=None,
            candidates=(),
            diagnostic=str(exc),
        )
        return ResolvedArtifactReference(
            input=value,
            canonical_reference=canonical,
            parsed=parsed,
            resolution=resolution,
            file=None,
            context=resolved_context,
            entry=None,
        )
    except FileNotFoundError as exc:
        resolution = ArtifactRefResolution(
            schema_version=parsed.schema_version,
            status="missing",
            rendered=canonical,
            locator=None,
            resolved_path=None,
            candidates=(),
            diagnostic=str(exc),
        )
        return ResolvedArtifactReference(
            input=value,
            canonical_reference=canonical,
            parsed=parsed,
            resolution=resolution,
            file=None,
            context=resolved_context,
            entry=None,
        )
    resolution = ArtifactRefResolution(
        schema_version=parsed.schema_version,
        status="exact",
        rendered=canonical,
        locator=f"bead:{bead_id}",
        resolved_path=Path(view),
        candidates=(str(view),),
        diagnostic=None,
    )
    return ResolvedArtifactReference(
        input=value,
        canonical_reference=canonical,
        parsed=parsed,
        resolution=resolution,
        file=None,
        context=resolved_context,
        entry=None,
    )


def _find_file_record(
    reference: ArtifactRef,
    *,
    context: ArtifactRefContext,
) -> ArtifactFile | None:
    source = reference.payload.source
    digest = reference.payload.digest
    if source is None or digest is None:
        return None
    artifact_id = f"{source}:{digest}"
    return next(
        (
            artifact_file
            for artifact_file in query_artifact_files(
                context.artifact_index_path,
                limit=None,
            )
            if artifact_file.id == artifact_id
        ),
        None,
    )


__all__ = [
    "ResolvedArtifactReference",
    "artifact_file_json_dict",
    "resolution_error_lines",
    "resolved_file_path",
    "resolve_cli_query",
    "resolve_cli_reference",
    "resolve_query_reference",
]
