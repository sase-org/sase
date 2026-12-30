"""Project selection and on-demand document clones for explicit artifact queries."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import time

from sase.artifact_cli.references import ResolvedArtifactReference
from sase.artifact_ref_context import artifact_ref_context
from sase.artifact_refs import (
    ArtifactRef,
    ArtifactRefContext,
    ArtifactRefResolution,
    resolve_artifact_ref,
)
from sase.bead.workspace import resolve_primary_workspace_for_project
from sase.project_display_names import load_project_ref_display_snapshot
from sase.sdd._artifact_link_machine_store import (
    ensure_hidden_sidecar_clone_root,
    existing_hidden_sidecar_clone_root,
)
from sase.sdd._git_runner import git_transfer_deadline
from sase.sdd.artifact_link_store import (
    ArtifactLinkStore,
    resolve_artifact_link_project_key,
)
from sase.sdd.plan_refs import workspace_context_for_plan_resolution
from sase.sdd.store import SddStore, resolve_sdd_store
from sase.workspace_provider.store import PRIMARY_WORKSPACE_NUM

_CLONE_BUDGET_SECONDS = 8.0


def query_project(project: str) -> tuple[str, SddStore, ArtifactRefContext] | None:
    """Keep the launch context intact when the selector names this checkout."""
    key = load_project_ref_display_snapshot().project_key_for_ref(project)
    if key is None:
        from sase.project_tags.catalog import project_not_set_up_message

        raise LookupError(
            project_not_set_up_message(project)
            or f"unknown project reference: {project}"
        )
    if key == resolve_artifact_link_project_key():
        return None
    primary = resolve_primary_workspace_for_project(key)
    if primary is None:
        raise LookupError(f"no workspace configured for project {project!r}")
    # The registry already gave us the primary. A marker higher up the
    # directory tree can belong to a different project.
    store = resolve_sdd_store(
        primary, PRIMARY_WORKSPACE_NUM, primary_workspace_resolver=lambda root, _: root
    )
    context = artifact_ref_context(
        primary, PRIMARY_WORKSPACE_NUM, project=key, store=store
    )
    return key, store, context


def existing_hidden_document_context(
    kind: str, context: ArtifactRefContext, workspace: Path
) -> ArtifactRefContext | None:
    """Point *context* at the hidden clone already on this machine, if any.

    For displays, which must never fetch. ``None`` means there is no clone.
    """
    key = resolve_artifact_link_project_key(workspace)
    policy = context.document_expansion_for(kind)
    root = next((r for r in context.document_roots if r.kind == kind), None)
    if key is None or policy is None or root is None:
        return None
    store = resolve_sdd_store(*workspace_context_for_plan_resolution(workspace))
    remote = store.remote_url_for_kind(policy.role)
    if not store.is_sidecar_storage or not remote:
        return None
    hidden = existing_hidden_sidecar_clone_root(
        key, policy.role, remote, deadline=time.monotonic() + _CLONE_BUDGET_SECONDS
    )
    if hidden is None:
        return None
    return replace(context, document_roots=(replace(root, root=hidden),))


def resolve_hidden_document(
    value: str,
    parsed: ArtifactRef,
    context: ArtifactRefContext,
    *,
    local: ResolvedArtifactReference | None = None,
    target: tuple[str, SddStore] | None = None,
) -> ResolvedArtifactReference:
    """Try one verified clone, then fetch once on a miss, sharing a deadline."""
    if target is None:
        assert local is not None
        key = resolve_artifact_link_project_key()
        if key is None:
            return local
        workspace, number = workspace_context_for_plan_resolution(Path.cwd())
        try:
            store = resolve_sdd_store(workspace, number)
        except (OSError, RuntimeError, ValueError) as exc:
            return replace(local, fallback_error=" ".join(str(exc).splitlines()))
        result = local
    else:
        key, store = target
        # Never consult a primary document root or the global plans directory.
        result = ResolvedArtifactReference(
            input=value,
            canonical_reference=parsed.rendered,
            parsed=parsed,
            resolution=ArtifactRefResolution(
                schema_version=parsed.schema_version,
                status="missing",
                rendered=parsed.rendered,
                locator=None,
                resolved_path=None,
                candidates=(),
            ),
            file=None,
            target_project=key,
        )

    policy = context.document_expansion_for(parsed.kind)
    root = next((r for r in context.document_roots if r.kind == parsed.kind), None)
    if policy is None or root is None:
        if local is not None:
            return local
        return replace(
            result, resolution=replace(result.resolution, status="unknown_kind")
        )

    deadline = time.monotonic() + _CLONE_BUDGET_SECONDS
    try:
        remote = store.remote_url_for_kind(policy.role)
        if not store.is_sidecar_storage or not remote:
            if local is not None:
                return local
            return replace(result, fallback_error="no sidecar remote is configured")
        hidden = existing_hidden_sidecar_clone_root(
            key, policy.role, remote, deadline=deadline
        )
        for refresh in (False, True):
            if refresh:
                # Progress resets Git's idle timer. Cap the whole transfer too.
                with git_transfer_deadline(deadline):
                    hidden, diagnostic = ensure_hidden_sidecar_clone_root(
                        key, store, policy.role, remote, fresh=True, deadline=deadline
                    )
                if hidden is None:
                    raise RuntimeError(diagnostic or "clone unavailable")
            if hidden is None:
                continue
            retry = replace(context, document_roots=(replace(root, root=hidden),))
            resolution = resolve_artifact_ref(parsed, context=retry)
            result = replace(
                result,
                context=retry,
                resolution=resolution,
                canonical_reference=resolution.rendered,
            )
            if resolution.status != "missing":
                break
    except (OSError, RuntimeError, ValueError) as exc:
        return replace(result, fallback_error=" ".join(str(exc).splitlines()))

    assert hidden is not None
    return replace(
        result,
        link_store=_hidden_link_store(
            key, store, context, parsed.kind, hidden, deadline
        ),
    )


def _hidden_link_store(
    key: str,
    store: SddStore,
    context: ArtifactRefContext,
    kind: str,
    hidden: Path,
    deadline: float,
) -> ArtifactLinkStore:
    # Inbound events can live in a different role. Include only local, verified
    # siblings, without fetching them or falling back to the caller's graph.
    roots = {kind: hidden}
    for policy in context.document_expansions:
        if policy.kind in roots:
            continue
        remote = store.remote_url_for_kind(policy.role)
        if remote:
            root = existing_hidden_sidecar_clone_root(
                key, policy.role, remote, deadline=deadline
            )
            if root is not None:
                roots[policy.kind] = root
    return ArtifactLinkStore(project_key=key, sidecar_roots=roots)
