"""Cache root, per-key locks, and the cold-fetch network permit."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
import fcntl
import logging
import os
from pathlib import Path
import time
from typing import TextIO

from sase.workspace_provider.store import managed_workspace_root

_LOGGER = logging.getLogger(__name__)

MIRROR_CACHE_VERSION = "v1"
LOCKS_DIRNAME = ".locks"
COPY_DETECTED_STAMP = ".hardlink-copy-detected"
LAST_USED_STAMP = "sase-last-used"
_FETCH_POOL_NAME = "git-mirror-fetch-pool"
_FETCH_POLL_SECONDS = 0.1
_DEFAULT_FETCH_CONCURRENCY = 1
ENV_FETCH_CONCURRENCY = "SASE_GIT_MIRROR_FETCH_CONCURRENCY"


class MirrorRootError(RuntimeError):
    """The cache root cannot be used."""


class MirrorLockTimeout(TimeoutError):
    """A per-key mirror lock was not acquired in time."""


def default_mirror_cache_root(*, env: Mapping[str, str] | None = None) -> Path:
    """Return ``$XDG_CACHE_HOME/sase/git-mirrors/v1``, defaulting to ``~/.cache``."""

    source = os.environ if env is None else env
    xdg = source.get("XDG_CACHE_HOME", "").strip()
    if xdg:
        cache_home = Path(xdg).expanduser()
    else:
        cache_home = Path.home() / ".cache"
    return cache_home / "sase" / "git-mirrors" / MIRROR_CACHE_VERSION


def fallback_mirror_cache_root(*, env: Mapping[str, str] | None = None) -> Path:
    """Same-device fallback under the managed workspace root."""

    return Path(managed_workspace_root(env=env)) / ".git-mirrors" / MIRROR_CACHE_VERSION


def _stat_device(path: Path) -> int:
    """Return ``st_dev`` of *path* or the nearest existing ancestor."""

    probe = path.expanduser()
    while True:
        try:
            return probe.stat().st_dev
        except FileNotFoundError:
            if probe == probe.parent:
                raise
            probe = probe.parent


def select_mirror_cache_root(
    destination: Path, *, env: Mapping[str, str] | None = None
) -> Path:
    """Pick a cache root on the same device as *destination*, or raise."""

    dest_dev = _stat_device(destination)
    preferred = default_mirror_cache_root(env=env)
    try:
        if _stat_device(preferred) == dest_dev:
            return preferred
    except OSError:
        pass
    fallback = fallback_mirror_cache_root(env=env)
    try:
        if _stat_device(fallback) == dest_dev:
            return fallback
    except OSError as exc:
        raise MirrorRootError(
            f"Git mirror cache fallback root {fallback} is not usable: {exc}"
        ) from exc
    raise MirrorRootError(
        f"Git mirror cache is on a different device than {destination}"
    )


def ensure_mirror_root(root: Path) -> Path:
    """Create *root* at mode 0700 and refuse a symlink or foreign owner."""

    if root.exists() or root.is_symlink():
        _validate_mirror_root(root)
        os.chmod(root, 0o700)
        return root
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(root, 0o700)
    _validate_mirror_root(root)
    return root


def _validate_mirror_root(root: Path) -> None:
    if root.is_symlink() or not root.is_dir():
        raise MirrorRootError(f"Git mirror cache root must be a real directory: {root}")
    stats = root.lstat()
    if stats.st_uid != os.geteuid():
        raise MirrorRootError(
            f"Git mirror cache root is not owned by this user: {root}"
        )
    if stats.st_mode & 0o777 != 0o700:
        os.chmod(root, 0o700)


def mirror_path_for_key(root: Path, key: str) -> Path:
    """Return the contained ``<root>/<key>.git`` path for *key*."""

    relative = Path(key)
    if relative.is_absolute() or ".." in relative.parts:
        raise MirrorRootError(f"Git mirror key is not a contained path: {key}")
    path = (root / relative).resolve()
    root_resolved = root.resolve()
    if path != root_resolved and root_resolved not in path.parents:
        raise MirrorRootError(f"Git mirror path escapes the cache root: {path}")
    return path


def lock_path_for_key(root: Path, key: str) -> Path:
    """Keep lock files under ``<root>/.locks/`` so eviction can delete mirrors."""

    relative = Path(key)
    if relative.suffix == ".git":
        relative = relative.with_suffix("")
    if relative.is_absolute() or ".." in relative.parts:
        raise MirrorRootError(f"Git mirror key is not a contained path: {key}")
    return root / LOCKS_DIRNAME / relative.parent / f"{relative.name}.lock"


def hardlink_copy_detected(root: Path) -> bool:
    return (root / COPY_DETECTED_STAMP).is_file()


def record_hardlink_copy(root: Path) -> None:
    stamp = root / COPY_DETECTED_STAMP
    if stamp.is_file():
        return
    stamp.write_text("git cloned packs without hardlinks\n", encoding="utf-8")
    _LOGGER.warning(
        "Git copied packs from the mirror cache instead of hardlinking; "
        "later gh: opens will use a standalone clone. Cache root: %s",
        root,
    )


def touch_last_used(mirror: Path) -> None:
    stamp = mirror / LAST_USED_STAMP
    stamp.write_text(f"{time.time():.0f}\n", encoding="utf-8")


class MirrorKeyLock:
    """Exclusive lock that can downgrade to shared on the same descriptor."""

    def __init__(self, path: Path, timeout: float) -> None:
        self.path = path
        self.timeout = timeout
        self._handle: TextIO | None = None

    def acquire_exclusive(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = self.path.open("a", encoding="utf-8")
        deadline = time.monotonic() + max(0.0, self.timeout)
        try:
            while True:
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise MirrorLockTimeout(
                            f"Timeout waiting for lock on {self.path} "
                            f"after {self.timeout:g}s"
                        ) from None
                    time.sleep(min(_FETCH_POLL_SECONDS, remaining))
        except Exception:
            handle.close()
            raise
        self._handle = handle

    def downgrade_shared(self) -> None:
        handle = self._handle
        if handle is None:
            raise RuntimeError("Git mirror lock is not held")
        fcntl.flock(handle.fileno(), fcntl.LOCK_SH)

    def release(self) -> None:
        handle = self._handle
        self._handle = None
        if handle is None:
            return
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()

    def __enter__(self) -> MirrorKeyLock:
        self.acquire_exclusive()
        return self

    def __exit__(self, *exc: object) -> None:
        self.release()


@contextmanager
def mirror_fetch_permit(url: str, *, timeout: float) -> Iterator[None]:
    """Bound concurrent cold mirror fetches on this host."""

    permit = _acquire_fetch_permit(url, timeout=timeout)
    try:
        yield
    finally:
        if permit is not None:
            permit.close()


class _FetchPermit:
    def __init__(self, fd: int) -> None:
        self._fd = fd

    def close(self) -> None:
        fd = self._fd
        self._fd = -1
        if fd < 0:
            return
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _fetch_concurrency() -> int:
    raw = os.environ.get(ENV_FETCH_CONCURRENCY)
    if raw is None:
        return _DEFAULT_FETCH_CONCURRENCY
    try:
        value = int(raw)
    except ValueError:
        return _DEFAULT_FETCH_CONCURRENCY
    return value if value > 0 else _DEFAULT_FETCH_CONCURRENCY


def _acquire_fetch_permit(url: str, *, timeout: float) -> _FetchPermit | None:
    try:
        from sase.core.paths import get_sase_managed_tmpdir

        lock_dir = Path(get_sase_managed_tmpdir(_FETCH_POOL_NAME))
    except Exception:
        _LOGGER.warning(
            "Unable to resolve git-mirror fetch permit directory; continuing without it",
            exc_info=True,
        )
        return None
    limit = _fetch_concurrency()
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        for index in range(limit):
            permit = _try_fetch_permit(lock_dir / f"slot-{index}.lock")
            if permit is not None:
                return permit
        if time.monotonic() >= deadline:
            raise MirrorLockTimeout(
                f"timed out waiting for git-mirror fetch permit before fetching {url}"
            )
        time.sleep(_FETCH_POLL_SECONDS)


def _try_fetch_permit(path: Path) -> _FetchPermit | None:
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    except OSError:
        os.close(fd)
        raise
    os.ftruncate(fd, 0)
    os.write(fd, f"pid={os.getpid()} acquired_at={time.time():.6f}\n".encode())
    return _FetchPermit(fd)
