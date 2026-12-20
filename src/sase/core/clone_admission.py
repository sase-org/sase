"""Host-scoped admission for on-demand repository writes.

Take the admission lock first, then the destination transaction, store key
and network permit. Pass the admitted operation through to each attempt so
waiters and retries get fresh observations without acquiring a second lock.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from os import statvfs
from pathlib import Path

from sase.core.paths import sase_home
from sase.core.rust import require_rust_binding
from sase.logs._bounded import log_file_lock
from sase.workspace_provider.store import WorkspaceStore

_POLICY_VERSION = 1
_LOCK_TIMEOUT_SECONDS = 120.0


class CloneAdmissionError(RuntimeError):
    """An on-demand clone could not safely start."""


def _observe(destination: Path) -> dict[str, object]:
    """Use the closest existing ancestor, ascending only for missing paths."""
    try:
        path = destination.expanduser()
        while True:
            try:
                path.stat()
                break
            except FileNotFoundError:
                if path == path.parent:
                    raise
                path = path.parent
        stats = statvfs(path)
        available = stats.f_bavail * stats.f_frsize
        if stats.f_bavail < 0 or stats.f_frsize <= 0 or available >= 2**64:
            raise ValueError("invalid available block count or fragment size")
        return {"path": str(destination), "available_bytes": available}
    except (OSError, ValueError, OverflowError, AttributeError, TypeError) as exc:
        return {"path": str(destination), "probe_error": str(exc) or type(exc).__name__}


@dataclass(frozen=True)
class CloneAdmission:
    host_primary_dir: str
    workspace_num: int
    repo_role: str
    target: Path
    floor_bytes: int
    reuse: bool

    def check(self, *destinations: Path) -> None:
        """Recheck every filesystem for a write while holding admission."""
        if self.reuse:
            raise CloneAdmissionError(
                f"Checkout changed during reuse of {self.target}. Retry the open."
            )
        try:
            version = require_rust_binding(
                "git_object_sharing_policy_wire_schema_version"
            )
            decide = require_rust_binding("decide_clone_admission")
        except (AttributeError, ImportError) as exc:
            raise CloneAdmissionError(str(exc)) from exc
        if version() != _POLICY_VERSION:
            raise CloneAdmissionError(
                "Incompatible clone admission policy. Update sase-core-rs."
            )
        result = decide(
            {
                "schema_version": _POLICY_VERSION,
                "floor_bytes": self.floor_bytes,
                "is_reuse": False,
                "filesystems": [_observe(path) for path in dict.fromkeys(destinations)],
            }
        )
        if (
            not isinstance(result, dict)
            or result.get("schema_version") != _POLICY_VERSION
        ):
            raise CloneAdmissionError(
                "Invalid clone admission decision. Update sase-core-rs."
            )
        if result.get("admitted") is not True:
            destination = result.get("destination") or str(self.target)
            detail = result.get("detail", "unknown free space")
            if result.get("available_bytes") is None:
                detail = f"{detail} (required {self.floor_bytes} bytes)"
            raise CloneAdmissionError(
                f"Cannot clone {self.repo_role} repository for {self.host_primary_dir} "
                f"workspace #{self.workspace_num} at {destination}: {detail}. "
                "Check the filesystem or free space and retry."
            )


@contextmanager
def admit_repo_clone(
    *,
    host_primary_dir: str,
    workspace_num: int,
    repo_role: str,
    auto_clone: bool,
    resolve_target: Callable[[], Path],
    reusable: Callable[[Path], bool],
) -> Iterator[CloneAdmission | None]:
    """Bypass automatic preparation and keep existing checkouts out of the queue."""
    if auto_clone or repo_role in {"primary", "hidden", "plans", "beads"}:
        yield None
        return

    from sase.config.core import load_merged_config_for_local_path

    config = load_merged_config_for_local_path(None)
    floor = WorkspaceStore(host_primary_dir, config=config).repo_clone_min_free_bytes
    if floor == 0:
        yield None
        return

    with ExitStack() as stack:
        target = resolve_target()
        reuse = reusable(target)
        if not reuse:
            try:
                stack.enter_context(
                    log_file_lock(
                        sase_home() / "repo-clone-admission",
                        timeout=_LOCK_TIMEOUT_SECONDS,
                    )
                )
            except OSError as exc:
                raise CloneAdmissionError(
                    f"Cannot lock clone admission for {target}: {exc}. Retry the open."
                ) from exc
            # A previous holder may have published our checkout while we waited.
            target = resolve_target()
            reuse = reusable(target)
        admission = CloneAdmission(
            host_primary_dir, workspace_num, repo_role, target, floor, reuse
        )
        if not reuse:
            admission.check(target)
        yield admission
