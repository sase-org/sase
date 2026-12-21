"""Serve research sidecar clones from the per-host Git mirror cache.

Only the research role reaches this module. When the cache is off, or the
mirror cannot serve, the caller falls back to its standalone remote clone.
A free-space floor refusal never falls back.
"""

from __future__ import annotations

from collections.abc import Mapping
import logging
from pathlib import Path
import time
from typing import TYPE_CHECKING

from sase._git_remote import parse_hosted_git_remote
from sase.core.clone_admission import CloneAdmission, CloneAdmissionError
from sase.sdd._store_clone_admission import (
    RemoteCloneAdmissionTimeout,
    remote_clone_admission,
)
from sase.sdd._store_clone_common import deadline_timeout, remove_partial_sdd_clone

if TYPE_CHECKING:
    from sase.workspace_provider.git_mirror import ExternalGitSource

_logger = logging.getLogger(__name__)

_GITHUB_HOST = "github.com"
_GITHUB_SCHEME = "gh"
_GENERIC_HOSTED_SCHEME = "git"
_OPERATION = "sdd.clone.git_mirror"
_DETAIL_LIMIT = 500


def clone_sdd_store_from_git_mirror(
    remote_url: str,
    clone_path: Path,
    *,
    seed_repo: Path | None,
    canonical_sdd: Path,
    telemetry: Mapping[str, object],
    timeout: float,
    deadline: float | None,
    admission: CloneAdmission | None,
) -> bool:
    """Materialize *clone_path* from the mirror; ``False`` means use a plain clone.

    *seed_repo* is the origin-matched primary. It seeds a cold mirror with
    hardlinks; the mirror then fetches from *remote_url* before serving.
    """

    from sase.workspace_provider.git_mirror import (
        MirrorUnavailable,
        clone_from_mirror,
        git_mirror_cache_enabled,
    )

    try:
        enabled = git_mirror_cache_enabled(str(seed_repo or canonical_sdd))
    except (OSError, RuntimeError, ValueError):
        _logger.info("Git mirror cache switch is unreadable; using a plain clone")
        return False
    if not enabled:
        return False
    start = time.perf_counter()
    status = "fallback"
    detail: str | None = None
    try:
        source, scheme = _research_git_source(remote_url, timeout)
        with remote_clone_admission(remote_url, canonical_sdd, deadline=deadline):
            remaining = deadline_timeout(timeout, deadline)
            if remaining <= 0.0:
                raise MirrorUnavailable(
                    "deadline expired after acquiring the SDD remote clone permit"
                )
            if admission is not None:
                admission.check(canonical_sdd, clone_path)
            clone_from_mirror(
                _with_timeout(source, remaining),
                clone_path,
                admission=admission,
                scheme=scheme,
                seed_repo=seed_repo,
            )
        status = "ok"
        return True
    except CloneAdmissionError:
        status = "refused"
        raise
    except (
        MirrorUnavailable,
        RemoteCloneAdmissionTimeout,
        OSError,
        RuntimeError,
        ValueError,
    ) as exc:
        detail = str(exc) or type(exc).__name__
        _logger.info(
            "Git mirror cache could not serve SDD clone %s; using a plain clone: %s",
            canonical_sdd,
            detail,
        )
    finally:
        _log_mirror_attempt(
            telemetry,
            clone_path=clone_path,
            status=status,
            duration_ms=(time.perf_counter() - start) * 1000.0,
            timeout=timeout,
            detail=detail,
        )
    remove_partial_sdd_clone(clone_path)
    return False


def _research_git_source(
    remote_url: str, timeout: float
) -> tuple[ExternalGitSource, str]:
    """Return the mirror source and key scheme for a plain Git remote URL.

    A ``github.com`` remote keys like a ``gh:`` open, so both share one mirror.
    Other hosted remotes use a generic provider, and local paths key by their
    canonical directory.
    """

    from sase.workspace_provider.git_mirror import (
        LOCAL_MIRROR_SCHEME,
        ExternalGitSource,
        MirrorUnavailable,
    )

    url = remote_url.strip()
    hosted = parse_hosted_git_remote(url)
    if hosted is None:
        if url.startswith("file:") or not Path(url).expanduser().is_absolute():
            raise MirrorUnavailable(f"remote {url!r} is not a mirrorable Git remote")
        local = Path(url).expanduser()
        return (
            ExternalGitSource(
                canonical_name=url,
                host=LOCAL_MIRROR_SCHEME,
                owner=local.parent.name or LOCAL_MIRROR_SCHEME,
                name=local.name,
                transport_urls=(url,),
                timeout=timeout,
            ),
            LOCAL_MIRROR_SCHEME,
        )
    owner, sep, name = hosted.repo.partition("/")
    if not sep or not owner or not name or "/" in name:
        raise MirrorUnavailable(
            f"remote {url!r} does not name exactly one owner and repository"
        )
    scheme = _GITHUB_SCHEME if hosted.host == _GITHUB_HOST else _GENERIC_HOSTED_SCHEME
    return (
        ExternalGitSource(
            canonical_name=url,
            host=hosted.host,
            owner=owner,
            name=name,
            transport_urls=(url,),
            timeout=timeout,
        ),
        scheme,
    )


def _with_timeout(source: ExternalGitSource, timeout: float) -> ExternalGitSource:
    from dataclasses import replace

    return replace(source, timeout=timeout)


def _log_mirror_attempt(
    telemetry: Mapping[str, object],
    *,
    clone_path: Path,
    status: str,
    duration_ms: float,
    timeout: float,
    detail: str | None,
) -> None:
    try:
        from sase.logs import log_tui_git_operation

        record: dict[str, object] = {
            "ts": time.time(),
            "event": "sdd_git_operation",
            "operation": _OPERATION,
            "status": status,
            "duration_ms": round(duration_ms, 3),
            "timeout_seconds": timeout,
            "cwd": str(clone_path.parent),
        }
        record.update(dict(telemetry))
        record["git_mirror_used"] = status == "ok"
        if detail:
            record["git_mirror_fallback_reason"] = detail[:_DETAIL_LIMIT]
        log_tui_git_operation(record)
    except Exception:
        _logger.debug("failed to write SDD git mirror telemetry", exc_info=True)
