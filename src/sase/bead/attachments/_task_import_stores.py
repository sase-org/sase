"""Destination project resolution and store verification for task-image imports.

Error messages intentionally omit raw source paths, filenames, and file bytes.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from sase._git_remote import is_http_git_remote, parse_hosted_git_remote
from sase.bead.attachments.git_store._common import (
    object_relpath,
    tombstone_relpath,
)
from sase.bead.attachments.upload.discovery import (
    clone_has_remote,
    discover_large_store,
    discover_public_store,
    discover_shared_store,
    hidden_clone_path,
    role_disabled,
)
from sase.bead.attachments.upload.errors import AttachmentProjectKeyError
from sase.bead.attachments.upload.project_key import resolve_project_key
from sase.bead.config import (
    get_attachment_git_max_bytes,
    get_attachment_public_max_bytes,
    get_attachment_sensitive_patterns,
)
from sase.core.rust import require_rust_binding
from sase.project_display_names import project_display_name_for
from sase.sdd._sidecar_bare import is_bare_sidecar_clone
from sase.sdd._store_git import git_remote_url, same_git_remote

DestinationKind = Literal["public", "private"]

_ALL_SIDECAR_ROLES: tuple[str, ...] = (
    "attachments",
    "attachments-private",
    "beads",
    "plans",
    "agents",
    "research",
)
_PUBLIC_FORBIDDEN_ROLE_SUFFIXES: tuple[str, ...] = (
    "-attachments-private",
    "-beads",
    "-plans",
    "-agents",
)
_PRIVATE_FORBIDDEN_ROLE_SUFFIXES: tuple[str, ...] = (
    "-beads",
    "-plans",
    "-agents",
    "-attachments",
)


class TaskImageImportError(Exception):
    """Base failure for noninteractive trusted-host task-image imports."""

    def __init__(
        self,
        message: str,
        *,
        rule: str | None = None,
        outcome: str | None = None,
    ) -> None:
        super().__init__(message)
        self.rule = rule
        self.outcome = outcome


class TaskImageValidationError(TaskImageImportError):
    """Image stream, digest, dimensions, or descriptor validation failed."""


class TaskImagePolicyError(TaskImageImportError):
    """Core audience/policy refused the import request."""


class TaskImageStoreError(TaskImageImportError):
    """Destination project resolution or target store verification failed."""


class TaskImageUploadError(TaskImageImportError):
    """Synchronous upload or remote confirmation failed."""


@dataclass(frozen=True)
class DestinationProjectInfo:
    """Canonical destination project coordinates, limits, and sidecar map."""

    project_key: str
    project_label: str
    primary_workspace: Path
    beads_dir: Path | None
    public_max_bytes: int
    git_max_bytes: int
    sensitive_patterns: tuple[str, ...]
    sidecar_remotes: dict[str, str]
    configured_roles: frozenset[str]
    disabled_roles: frozenset[str]


@dataclass(frozen=True)
class DestinationContext:
    """Explicit bead context carrying canonical project coordinates."""

    project_key: str
    project_label: str
    primary_workspace: Path
    beads_dir: Path | None = None


def _candidate_workspace_dir(path: Path) -> Path:
    resolved = path.expanduser()
    if resolved.is_file():
        resolved = resolved.parent
    if resolved.name == "beads" and resolved.parent.name == ".sase":
        return resolved.parent.parent
    if resolved.name == ".sase":
        return resolved.parent
    return resolved


def _extract_primary_workspace(destination_context: Any) -> Path | None:
    nested = getattr(destination_context, "context", None)
    ownership = getattr(destination_context, "ownership_context", None)
    location = getattr(destination_context, "location", None)
    for source in (destination_context, ownership, nested):
        if source is None:
            continue
        for attr in ("primary_workspace", "primary_checkout_dir", "checkout_dir"):
            raw = getattr(source, attr, None)
            if isinstance(raw, (str, Path)) and str(raw).strip():
                candidate = _candidate_workspace_dir(Path(raw))
                if candidate.is_dir():
                    return candidate
    if location is not None:
        raw_root = getattr(location, "root", None)
        if isinstance(raw_root, (str, Path)) and str(raw_root).strip():
            candidate = _candidate_workspace_dir(Path(raw_root))
            if candidate.is_dir():
                return candidate
    return None


def _extract_beads_dir(destination_context: Any) -> Path | None:
    direct = getattr(destination_context, "beads_dir", None)
    if isinstance(direct, (str, Path)) and str(direct).strip():
        return Path(direct).expanduser()
    location = getattr(destination_context, "location", None)
    if location is not None:
        raw_root = getattr(location, "root", None)
        beads_dirname = getattr(location, "beads_dirname", None)
        if isinstance(raw_root, (str, Path)) and str(raw_root).strip():
            root_path = Path(raw_root).expanduser()
            if root_path.name == ".beads" or (
                root_path.name == "beads" and root_path.parent.name == ".sase"
            ):
                return root_path
            if isinstance(beads_dirname, str) and beads_dirname:
                candidate = root_path / beads_dirname
                if candidate.is_dir():
                    return candidate
    return None


def _collect_sidecar_metadata(
    primary_workspace: Path,
    project_key: str,
    dest_ctx: DestinationContext,
) -> tuple[dict[str, str], frozenset[str], frozenset[str]]:
    from sase._linked_repo_config import (
        merged_sidecar_entries_from_config,
        resolution_config,
    )
    from sase._linked_repo_config_keys import SIDECAR_REMOTE_URL_KEY, SIDECAR_ROLE_KEY
    from sase.sdd._store_records import read_sdd_store_record

    remotes: dict[str, str] = {}
    configured: set[str] = set()
    disabled: set[str] = set()
    try:
        config = resolution_config(str(primary_workspace), None)
        entries = merged_sidecar_entries_from_config(
            config, primary_workspace_dir=str(primary_workspace)
        )
    except Exception:
        entries = []
    for entry in entries:
        role = entry.get(SIDECAR_ROLE_KEY) or entry.get("role") or entry.get("name")
        if not isinstance(role, str) or not role:
            continue
        configured.add(role)
        remote = entry.get(SIDECAR_REMOTE_URL_KEY) or entry.get("remote_url")
        if isinstance(remote, str) and remote.strip():
            remotes[role] = remote.strip()
        if entry.get("disabled") is True:
            disabled.add(role)

    try:
        record = read_sdd_store_record(primary_workspace)
    except Exception:
        record = None
    if record is not None:
        for role, sidecar in record.sidecars.items():
            configured.add(role)
            remote = getattr(sidecar, "remote_url", None)
            if isinstance(remote, str) and remote.strip() and role not in remotes:
                remotes[role] = remote.strip()

    for role in _ALL_SIDECAR_ROLES:
        if role_disabled(role, bead_context=dest_ctx, project_key=project_key):
            disabled.add(role)
    return remotes, frozenset(configured), frozenset(disabled)


def resolve_destination_project_and_ctx(
    destination_context: Any,
) -> tuple[DestinationProjectInfo, DestinationContext]:
    """Resolve destination project info plus an explicit internal context."""
    from sase.bead.cross_project import (
        AmbiguousBeadProjectError,
        origin_for_project_ref,
    )
    from sase.bead.project_name import infer_project_name_from_cwd
    from sase.bead.workspace import resolve_primary_workspace_for_project

    if destination_context is None:
        raise TaskImageStoreError("destination project context is required")

    project_key: str | None = None
    project_label: str | None = None
    primary_workspace: Path | None = None
    beads_dir: Path | None = None

    if isinstance(destination_context, (str, Path)):
        raw_str = str(destination_context).strip()
        if not raw_str:
            raise TaskImageStoreError("destination project context is blank")
        path_candidate = Path(destination_context).expanduser()
        if isinstance(destination_context, Path) or path_candidate.exists():
            if not path_candidate.exists():
                raise TaskImageStoreError(
                    "destination project workspace does not exist"
                )
            workspace_dir = _candidate_workspace_dir(path_candidate)
            try:
                project_key = resolve_project_key(None, cwd=workspace_dir)
            except AttachmentProjectKeyError as exc:
                raise TaskImageStoreError(
                    "destination project key is unrecognized"
                ) from exc
            if not project_key:
                project_key = infer_project_name_from_cwd(str(workspace_dir))
            primary_workspace = workspace_dir
        else:
            try:
                origin = origin_for_project_ref(raw_str)
            except AmbiguousBeadProjectError as exc:
                raise TaskImageStoreError(
                    "destination project reference is ambiguous"
                ) from exc
            if origin is None:
                raise TaskImageStoreError("destination project could not be resolved")
            project_key = origin.project_key
            project_label = origin.project_label
            primary_workspace = origin.primary_workspace
            beads_dir = origin.beads_dir
    else:
        primary_workspace = _extract_primary_workspace(destination_context)
        beads_dir = _extract_beads_dir(destination_context)
        project_label = getattr(destination_context, "project_label", None)
        try:
            project_key = resolve_project_key(destination_context)
        except AttachmentProjectKeyError as exc:
            raise TaskImageStoreError(
                "destination project key is unrecognized"
            ) from exc

    if not project_key:
        raise TaskImageStoreError("destination project key could not be resolved")

    if (
        primary_workspace is None
        or beads_dir is None
        or isinstance(destination_context, (str, Path))
    ):
        try:
            origin = origin_for_project_ref(project_key)
        except Exception:
            origin = None
        if origin is not None:
            if primary_workspace is None or (
                isinstance(destination_context, (str, Path))
                and origin.primary_workspace.is_dir()
                and not (primary_workspace / ".sase" / "sdd-store.json").is_file()
            ):
                primary_workspace = origin.primary_workspace
            if beads_dir is None:
                beads_dir = origin.beads_dir
            if not project_label:
                project_label = origin.project_label
            if origin.project_key:
                try:
                    canonical = resolve_project_key(
                        DestinationContext(
                            project_key=origin.project_key,
                            project_label=origin.project_label,
                            primary_workspace=origin.primary_workspace,
                            beads_dir=origin.beads_dir,
                        )
                    )
                    if canonical:
                        project_key = canonical
                except AttachmentProjectKeyError:
                    pass

    if primary_workspace is None:
        try:
            primary_workspace = resolve_primary_workspace_for_project(project_key)
        except Exception:
            primary_workspace = None

    if primary_workspace is None or not primary_workspace.is_dir():
        raise TaskImageStoreError(
            f"destination project {project_key} has no accessible primary workspace"
        )

    if not project_label:
        try:
            project_label = project_display_name_for(project_key)
        except Exception:
            project_label = project_key

    dest_ctx = DestinationContext(
        project_key=project_key,
        project_label=str(project_label),
        primary_workspace=primary_workspace,
        beads_dir=beads_dir,
    )
    sidecar_remotes, configured_roles, disabled_roles = _collect_sidecar_metadata(
        primary_workspace, project_key, dest_ctx
    )
    info = DestinationProjectInfo(
        project_key=project_key,
        project_label=str(project_label),
        primary_workspace=primary_workspace,
        beads_dir=beads_dir,
        public_max_bytes=get_attachment_public_max_bytes(
            primary_workspace=primary_workspace
        ),
        git_max_bytes=get_attachment_git_max_bytes(primary_workspace=primary_workspace),
        sensitive_patterns=tuple(
            get_attachment_sensitive_patterns(primary_workspace=primary_workspace)
        ),
        sidecar_remotes=sidecar_remotes,
        configured_roles=configured_roles,
        disabled_roles=disabled_roles,
    )
    return info, dest_ctx


def resolve_destination_project(destination_context: Any) -> DestinationProjectInfo:
    """Resolve the canonical destination project and config independent of cwd."""
    info, _ = resolve_destination_project_and_ctx(destination_context)
    return info


def _bare_push_url(repo_path: Path) -> str | None:
    try:
        res = subprocess.run(
            ["git", "config", "--get", "remote.origin.pushurl"],
            cwd=repo_path,
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    val = (res.stdout or "").strip() if res.returncode == 0 else ""
    return val or None


def _public_remote_matches(
    origin_url: str | None,
    push_url: str | None,
    configured_remote: str,
) -> bool:
    if push_url and same_git_remote(push_url, configured_remote):
        return True
    if origin_url and same_git_remote(origin_url, configured_remote):
        return True
    parsed = parse_hosted_git_remote(configured_remote)
    if parsed is not None and origin_url:
        anon_https = f"https://{parsed.host}/{parsed.repo}.git"
        if same_git_remote(origin_url, anon_https):
            return True
    return False


def _remote_slug(url: str) -> str:
    stripped = url.rstrip("/").rsplit("/", 1)[-1].rsplit(":", 1)[-1]
    if stripped.endswith(".git"):
        stripped = stripped[:-4]
    return stripped.lower()


def _verify_git_store_integrity(
    store: Any,
    *,
    expected_role: str,
    expected_layout: DestinationKind,
    dest_info: DestinationProjectInfo,
) -> None:
    from sase.bead.attachments import remote_visibility
    from sase.bead.attachments.remote_visibility import resolve_remote_visibility

    store_layout = getattr(store, "_layout", expected_layout)
    if store_layout != expected_layout:
        raise TaskImageStoreError(
            f"destination {expected_role} store has unexpected layout {store_layout!r}"
        )

    repo = getattr(store, "_repo", None)
    if repo is None:
        return
    repo_path = Path(repo)
    if not is_bare_sidecar_clone(repo_path) or not clone_has_remote(repo_path):
        raise TaskImageStoreError(
            f"destination {expected_role} store is not a valid bare remote clone"
        )

    origin_url = git_remote_url(repo_path)
    push_url = _bare_push_url(repo_path)
    actual_urls = tuple(
        u
        for u in dict.fromkeys((push_url, origin_url))
        if isinstance(u, str) and u.strip()
    )
    if not actual_urls:
        raise TaskImageStoreError(
            f"destination {expected_role} store has no configured remote URL"
        )

    configured_remote = dest_info.sidecar_remotes.get(expected_role)
    if configured_remote:
        matched = (
            _public_remote_matches(origin_url, push_url, configured_remote)
            if expected_role == "attachments"
            else any(same_git_remote(u, configured_remote) for u in actual_urls)
        )
        if not matched:
            raise TaskImageStoreError(
                f"destination {expected_role} store remote does not match project configuration"
            )

    for other_role, other_remote in dest_info.sidecar_remotes.items():
        if other_role == expected_role:
            continue
        if any(same_git_remote(u, other_remote) for u in actual_urls):
            raise TaskImageStoreError(
                f"destination {expected_role} store remote points to {other_role} role"
            )

    forbidden_suffixes = (
        _PUBLIC_FORBIDDEN_ROLE_SUFFIXES
        if expected_role == "attachments"
        else _PRIVATE_FORBIDDEN_ROLE_SUFFIXES
    )
    for url in actual_urls:
        slug = _remote_slug(url)
        if any(slug.endswith(suffix) for suffix in forbidden_suffixes):
            raise TaskImageStoreError(
                f"destination {expected_role} store remote role mismatch"
            )

    probed_visibilities = [resolve_remote_visibility(u) for u in actual_urls]
    if expected_role == "attachments":
        if "private" in probed_visibilities:
            raise TaskImageStoreError(
                "destination public attachments store points to a private remote"
            )
        must_be_public = getattr(remote_visibility, "_PROBER", None) is not None or any(
            is_http_git_remote(u) or parse_hosted_git_remote(u) is not None
            for u in actual_urls
        )
        if must_be_public and "public" not in probed_visibilities:
            raise TaskImageStoreError(
                "destination public attachments store remote visibility could not be verified as public"
            )
    elif "public" in probed_visibilities:
        raise TaskImageStoreError(
            "destination private attachments store points to a public remote"
        )


def select_destination_stores(
    dest_info: DestinationProjectInfo,
    dest_ctx: DestinationContext,
    requested: str | None,
) -> tuple[DestinationKind, dict[str, Any]]:
    """Resolve and strictly verify the destination store tier(s) for *requested*."""
    public_clone = hidden_clone_path(dest_info.project_key, "attachments")
    public_configured = "attachments" in dest_info.configured_roles or (
        public_clone is not None and public_clone.is_dir()
    )
    wants_public = requested == "public" or (
        requested is None
        and "attachments" not in dest_info.disabled_roles
        and public_configured
    )

    if wants_public:
        if "attachments" in dest_info.disabled_roles:
            raise TaskImageStoreError(
                f"destination public attachments role is disabled for {dest_info.project_label}"
            )
        public_store = discover_public_store(dest_ctx)
        if public_store is None:
            raise TaskImageStoreError(
                f"destination public attachments store is unavailable for {dest_info.project_label}"
            )
        _verify_git_store_integrity(
            public_store,
            expected_role="attachments",
            expected_layout="public",
            dest_info=dest_info,
        )
        return "public", {"public": public_store}

    private_stores: dict[str, Any] = {}
    if "attachments-private" not in dest_info.disabled_roles:
        git_store = discover_shared_store(dest_ctx)
        if git_store is not None:
            _verify_git_store_integrity(
                git_store,
                expected_role="attachments-private",
                expected_layout="private",
                dest_info=dest_info,
            )
            private_stores["git"] = git_store
        elif "attachments-private" in dest_info.configured_roles:
            raise TaskImageStoreError(
                f"destination private attachments store is unavailable for {dest_info.project_label}"
            )

    large_store = discover_large_store(dest_ctx)
    if large_store is not None:
        large_remote = getattr(large_store, "_remote", None) or getattr(
            large_store, "remote", None
        )
        if isinstance(large_remote, str) and is_http_git_remote(large_remote):
            raise TaskImageStoreError(
                "destination private large store cannot target an HTTP remote"
            )
        private_stores["large"] = large_store

    if not private_stores:
        raise TaskImageStoreError(
            f"no accessible private attachment store is configured for {dest_info.project_label}"
        )
    return "private", private_stores


def confirm_digest_in_store(
    store: Any,
    *,
    sha256: str,
    mime_type: str,
    layout: DestinationKind,
    tier_name: str,
) -> None:
    """Confirm synchronously that *sha256* reached the target remote store."""
    if hasattr(store, "_fetch_now") and hasattr(store, "_fetch_head_tip"):
        branch = store._branch()
        fetch_err = store._fetch_now(branch)
        if fetch_err is not None:
            raise TaskImageUploadError(
                f"failed to confirm digest sha256:{sha256[:12]} in {tier_name} remote"
            )
        remote_tip = store._fetch_head_tip()
        if not remote_tip:
            raise TaskImageUploadError(
                f"missing remote tip when confirming sha256:{sha256[:12]} in {tier_name}"
            )
        if store._entry(remote_tip, tombstone_relpath(sha256)) is not None:
            raise TaskImageUploadError(
                f"digest sha256:{sha256[:12]} is tombstoned in {tier_name} store"
            )
        if layout == "public":
            public_relpath_binding = require_rust_binding(
                "attachment_public_object_relpath"
            )
            relpath = str(public_relpath_binding(sha256, mime_type))
        else:
            relpath = object_relpath(sha256)
        if store._entry(remote_tip, relpath) is None:
            raise TaskImageUploadError(
                f"digest sha256:{sha256[:12]} did not land in {tier_name} remote store"
            )
        return

    if not store.has(sha256):
        raise TaskImageUploadError(
            f"digest sha256:{sha256[:12]} could not be confirmed in {tier_name} store"
        )
    if hasattr(store, "has_tombstone") and store.has_tombstone(sha256):
        raise TaskImageUploadError(
            f"digest sha256:{sha256[:12]} is tombstoned in {tier_name} store"
        )
