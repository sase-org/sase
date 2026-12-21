"""Disposable Git mirror owner step for ``sase disk reap``."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from sase.config.core import load_merged_config_for_local_path
from sase.core.disk_footprint_models import DiskReapStep
from sase.core.paths import sase_home
from sase.core.disk_pressure import filesystem_pressure_policy
from sase.workspace_provider.git_mirror_cache_maintenance import (
    MirrorReapResult,
    mirror_cache_roots,
    reap_mirror_cache_roots,
)
from sase.workspace_provider.store import WorkspaceStore

GIT_MIRROR_CACHE_OWNER = "git_mirror_cache"


def git_mirror_reap_step(*, apply: bool, project: str | None = None) -> DiskReapStep:
    """Preview or apply host-wide cap, TTL, and pressure eviction."""

    if project is not None:
        return DiskReapStep(
            owner=GIT_MIRROR_CACHE_OWNER,
            mode="skipped",
            summary="host-wide mirror cache cleanup skipped for project-scoped reap",
            reclaimed_bytes=0,
            details={"phase": "project_scoped_skip", "project": project},
        )
    try:
        store = WorkspaceStore(
            str(sase_home()), config=load_merged_config_for_local_path(None)
        )
        cap_bytes = store.git_mirror_cache_max_bytes
        ttl_seconds = store.git_mirror_cache_idle_ttl_days * 86_400
        roots = mirror_cache_roots()
        pressure_by_root: dict[Path, tuple[int, int]] = {}
        for root in roots:
            if root.exists() or root.is_symlink():
                policy = filesystem_pressure_policy(
                    label="git_mirror_cache", role="owner", path=root
                )
                pressure_by_root[root] = (policy.free_bytes, policy.warn_free_bytes)
        results = reap_mirror_cache_roots(
            roots,
            apply=apply,
            cap_bytes=cap_bytes,
            idle_ttl_seconds=ttl_seconds,
            pressure_by_root=pressure_by_root,
        )
        return _step_from_results(results, apply=apply)
    except Exception as exc:  # noqa: BLE001 - a failed owner must not skip other owners.
        return DiskReapStep(
            owner=GIT_MIRROR_CACHE_OWNER,
            mode="blocked",
            summary=f"could not reap Git mirror cache: {type(exc).__name__}: {exc}",
            command=("sase", "disk", "reap", "--apply"),
            exit_code=1,
            owner_error=f"{type(exc).__name__}: {exc}",
            byte_accounting_complete=False,
        )


def _step_from_results(
    results: Sequence[MirrorReapResult], *, apply: bool
) -> DiskReapStep:
    selected = sum(result.selected for result in results)
    removed = sum(result.removed for result in results)
    physical = sum(result.physical_bytes for result in results)
    reclaimable = sum(result.reclaimable_bytes for result in results)
    reclaimed = sum(result.reclaimed_bytes for result in results)
    errors = [error for result in results for error in result.errors]
    skips = [reason for result in results for reason in result.skip_reasons]
    action = "evicted" if apply else "would evict"
    amount = reclaimed if apply else reclaimable
    summary = (
        f"{action} {removed if apply else selected} mirror(s); "
        f"cache={physical} bytes, {('reclaimed' if apply else 'reclaimable')}="
        f"{amount} bytes"
    )
    if skips:
        summary += f"; skipped: {', '.join(skips)}"
    if errors:
        summary += f"; errors: {len(errors)}"
    return DiskReapStep(
        owner=GIT_MIRROR_CACHE_OWNER,
        mode="apply" if apply else "dry_run",
        summary=summary,
        reclaimed_bytes=reclaimed if apply else reclaimable,
        changed=apply and removed > 0,
        command=("sase", "disk", "reap", "--apply"),
        exit_code=1 if errors else None,
        owner_error="; ".join(errors) if errors else None,
        byte_accounting_complete=all(result.complete for result in results),
        required_observation_unavailable=not all(result.complete for result in results),
        incomplete_reason=(
            "mirror cache accounting was incomplete"
            if not all(result.complete for result in results)
            else None
        ),
        protective_skip="; ".join(skips) if skips else None,
        details={
            "phase": "git_mirror_cache_apply" if apply else "git_mirror_cache_preview",
            "apply": apply,
            "roots": [str(result.root) for result in results],
            "selected": selected,
            "removed": removed,
            "physical_bytes": physical,
            "reclaimable_bytes": reclaimable,
            "reclaimed_bytes": reclaimed,
            "skip_reasons": skips,
            "errors": errors,
            "mirrors": [dict(entry) for result in results for entry in result.entries],
        },
    )


__all__ = ["GIT_MIRROR_CACHE_OWNER", "git_mirror_reap_step"]
