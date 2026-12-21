"""Per-host bare Git mirror cache for provider-owned ``gh:`` opens."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import logging
from pathlib import Path
from typing import Any

from sase.core.clone_admission import CloneAdmission, CloneAdmissionError
from sase.core.rust import require_rust_binding
from sase.external_repos import ExternalRepoRef
from sase.workspace_provider._git_mirror_git import (
    MirrorGitError,
    assert_usable_mirror,
    create_bare_mirror,
    refresh_mirror,
    serve_clone,
)
from sase.workspace_provider._git_mirror_store import (
    MirrorKeyLock,
    MirrorLockTimeout,
    MirrorRootError,
    ensure_mirror_root,
    hardlink_copy_detected,
    lock_path_for_key,
    mirror_fetch_permit,
    mirror_path_for_key,
    select_mirror_cache_root,
)
from sase.workspace_provider.git_mirror_cache_maintenance import (
    mirror_cache_roots,
    reap_mirror_cache_roots,
)
from sase.workspace_provider._hookspec import ExternalRepoCloneResult
from sase.workspace_provider.store import WorkspaceStore

_LOGGER = logging.getLogger(__name__)

_POLICY_VERSION = 1
_SCHEME_PROVIDERS = {"gh": "github"}
LOCAL_MIRROR_SCHEME = "local"


class MirrorUnavailable(RuntimeError):
    """The cache cannot serve this open; callers fall back to a standalone clone."""


@dataclass(frozen=True)
class ExternalGitSource:
    """Validated ``ws_external_git_source`` mapping."""

    canonical_name: str
    host: str
    owner: str
    name: str
    transport_urls: tuple[str, ...]
    timeout: float


def git_mirror_cache_enabled(host_primary_dir: str) -> bool:
    """Return whether the host-only cache switch and object-sharing veto allow mirrors."""
    store = _host_workspace_store(host_primary_dir)
    return store.git_mirror_cache and store.share_git_objects


def try_clone_provider_mirror(
    provider_ref: ExternalRepoRef,
    dest_dir: Path,
    admission: CloneAdmission,
) -> ExternalRepoCloneResult | None:
    """Serve *dest_dir* from the mirror cache, or return ``None`` to fall back.

    Floor refusals propagate. Every other cache failure falls back.
    """

    if not git_mirror_cache_enabled(admission.host_primary_dir):
        return None
    try:
        return _clone_provider_from_mirror(provider_ref, dest_dir, admission)
    except CloneAdmissionError:
        raise
    except MirrorUnavailable as exc:
        _LOGGER.info("Git mirror cache unavailable; using standalone clone: %s", exc)
        return None
    except (OSError, RuntimeError, ValueError) as exc:
        _LOGGER.info("Git mirror cache failed; using standalone clone: %s", exc)
        return None


def _clone_provider_from_mirror(
    provider_ref: ExternalRepoRef,
    dest_dir: Path,
    admission: CloneAdmission,
) -> ExternalRepoCloneResult:
    """Materialize *dest_dir* from the mirror, raising :class:`MirrorUnavailable`."""

    from sase.workspace_provider._registry import external_git_source

    mapping = external_git_source(provider_ref.scheme, provider_ref.ref)
    source = _parse_external_git_source(mapping, provider_ref)
    return clone_from_mirror(
        source, dest_dir, admission=admission, scheme=provider_ref.scheme
    )


def _parse_external_git_source(
    mapping: Mapping[str, Any] | None, provider_ref: ExternalRepoRef
) -> ExternalGitSource:
    """Validate a plugin mapping against *provider_ref*."""

    if mapping is None:
        raise MirrorUnavailable(
            "workspace plugin did not provide an external git source"
        )
    if not isinstance(mapping, Mapping):
        raise MirrorUnavailable("external git source must be a mapping")
    canonical = _require_text(mapping.get("canonical_name"), "canonical_name")
    host = _require_text(mapping.get("host"), "host")
    owner = _require_text(mapping.get("owner"), "owner")
    name = _require_text(mapping.get("name"), "name")
    urls = mapping.get("transport_urls")
    timeout_raw = mapping.get("timeout")
    if canonical != provider_ref.canonical_name:
        raise MirrorUnavailable(
            f"external git source canonical name {canonical!r} does not match "
            f"{provider_ref.canonical_name!r}"
        )
    if owner.casefold() != provider_ref.owner.casefold():
        raise MirrorUnavailable(
            f"external git source owner {owner!r} does not match {provider_ref.owner!r}"
        )
    if name.casefold() != provider_ref.repo.casefold():
        raise MirrorUnavailable(
            f"external git source name {name!r} does not match {provider_ref.repo!r}"
        )
    if not isinstance(urls, Sequence) or isinstance(urls, (str, bytes)) or not urls:
        raise MirrorUnavailable(
            "external git source transport_urls must be a nonempty list"
        )
    transport_urls = tuple(_require_text(url, "transport_urls") for url in urls)
    try:
        timeout = float(timeout_raw)  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise MirrorUnavailable(
            "external git source timeout must be a positive number"
        ) from exc
    if timeout <= 0:
        raise MirrorUnavailable("external git source timeout must be a positive number")
    return ExternalGitSource(
        canonical_name=canonical,
        host=host,
        owner=owner,
        name=name,
        transport_urls=transport_urls,
        timeout=timeout,
    )


def clone_from_mirror(
    source: ExternalGitSource,
    dest_dir: Path,
    *,
    admission: CloneAdmission | None,
    scheme: str,
    seed_repo: Path | None = None,
) -> ExternalRepoCloneResult:
    """Create or refresh the keyed mirror, then hardlink-clone it into *dest_dir*.

    *seed_repo* is a local repository of the same remote. A cold mirror starts
    as a hardlinked bare clone of it and then fetches from the real remote, so
    refs the seed has but the remote lacks are pruned. ``admission`` is
    ``None`` only for automatic preparation, which has no free-space floor.
    """

    dest = dest_dir.expanduser()
    try:
        selected = select_mirror_cache_root(dest)
    except (MirrorRootError, OSError) as exc:
        raise MirrorUnavailable(str(exc)) from exc
    if admission is not None:
        admission.check(selected, dest)
    try:
        root = ensure_mirror_root(selected)
    except (MirrorRootError, OSError) as exc:
        raise MirrorUnavailable(str(exc)) from exc
    if hardlink_copy_detected(root):
        raise MirrorUnavailable(
            f"Git mirror cache at {root} copied packs instead of hardlinking"
        )
    key = _mirror_store_key(source, scheme)
    mirror = mirror_path_for_key(root, key)
    lock = MirrorKeyLock(lock_path_for_key(root, key), source.timeout)
    try:
        lock.acquire_exclusive()
    except MirrorLockTimeout as exc:
        raise MirrorUnavailable(str(exc)) from exc
    try:
        origin_url = _prepare_mirror(mirror, source, admission, root, seed_repo)
        lock.downgrade_shared()
        if admission is not None:
            admission.check(dest)
        try:
            assert_usable_mirror(mirror, root)
            default_branch = serve_clone(
                mirror, dest, origin_url, source.timeout, cache_root=root
            )
        except (MirrorGitError, MirrorRootError) as exc:
            raise MirrorUnavailable(str(exc)) from exc
    finally:
        lock.release()
    host_primary_dir = (
        admission.host_primary_dir if admission is not None else str(seed_repo or dest)
    )
    try:
        store = _host_workspace_store(host_primary_dir)
        reap_mirror_cache_roots(
            mirror_cache_roots(),
            apply=True,
            cap_bytes=store.git_mirror_cache_max_bytes,
            idle_ttl_seconds=store.git_mirror_cache_idle_ttl_days * 86_400,
        )
    except Exception as exc:  # noqa: BLE001 - successful opens never depend on cleanup.
        _LOGGER.debug("Git mirror opportunistic eviction failed: %s", exc)
    return ExternalRepoCloneResult(
        canonical_name=source.canonical_name,
        dest_dir=str(dest),
        default_branch=default_branch,
    )


def _prepare_mirror(
    mirror: Path,
    source: ExternalGitSource,
    admission: CloneAdmission | None,
    root: Path,
    seed_repo: Path | None,
) -> str:
    exists = (mirror / "HEAD").exists()
    if not exists:
        if admission is not None:
            admission.check(root, mirror)
        try:
            with mirror_fetch_permit(source.transport_urls[0], timeout=source.timeout):
                return create_bare_mirror(
                    mirror,
                    source.transport_urls,
                    source.timeout,
                    seed=seed_repo,
                )
        except (MirrorGitError, MirrorLockTimeout, OSError) as exc:
            raise MirrorUnavailable(str(exc)) from exc
    try:
        return refresh_mirror(mirror, source.transport_urls, source.timeout)
    except MirrorGitError as exc:
        raise MirrorUnavailable(str(exc)) from exc


def _mirror_store_key(source: ExternalGitSource, scheme: str) -> str:
    """Return the core identity key with a ``.git`` suffix.

    ``scheme="local"`` keys a local-path remote by its canonical directory;
    every other scheme keys the hosted identity in *source*.
    """

    try:
        version = require_rust_binding("git_object_sharing_policy_wire_schema_version")
        key_fn = require_rust_binding("git_object_store_key")
    except (AttributeError, ImportError) as exc:
        raise MirrorUnavailable(str(exc)) from exc
    if version() != _POLICY_VERSION:
        raise MirrorUnavailable(
            "Incompatible git object store key policy. Update sase-core-rs."
        )
    request: dict[str, Any]
    if scheme == LOCAL_MIRROR_SCHEME:
        local_path = Path(source.transport_urls[0]).expanduser().resolve()
        request = {
            "schema_version": _POLICY_VERSION,
            "provider": LOCAL_MIRROR_SCHEME,
            "local_canonical_path": str(local_path),
            "remote_urls": list(source.transport_urls),
        }
    else:
        request = {
            "schema_version": _POLICY_VERSION,
            "provider": _SCHEME_PROVIDERS.get(scheme, scheme),
            "remote_host": source.host,
            "owner": source.owner,
            "repo": source.name,
        }
        hosted_urls = [url for url in source.transport_urls if _looks_hosted(url)]
        if hosted_urls:
            request["remote_urls"] = hosted_urls
    try:
        result = key_fn(request)
    except (TypeError, ValueError, RuntimeError) as exc:
        raise MirrorUnavailable(str(exc)) from exc
    key = result.get("key") if isinstance(result, dict) else None
    if not isinstance(key, str) or not key.startswith("v1/"):
        raise MirrorUnavailable("git_object_store_key returned an invalid mirror key")
    return key if key.endswith(".git") else f"{key}.git"


def _looks_hosted(url: str) -> bool:
    lowered = url.strip().lower()
    return lowered.startswith(("git@", "ssh://", "http://", "https://"))


def _require_text(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise MirrorUnavailable(
            f"external git source {field} must be a nonempty string"
        )
    return value.strip()


def _host_workspace_store(host_primary_dir: str) -> WorkspaceStore:
    from sase.config.core import load_merged_config_for_local_path

    return WorkspaceStore(
        host_primary_dir, config=load_merged_config_for_local_path(None)
    )
