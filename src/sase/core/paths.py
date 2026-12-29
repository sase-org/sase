"""Path and directory utilities.

YYYYMM sharding
---------------

High-volume ``~/.sase/`` subdirectories are sharded into ``YYYYMM/``
subdirectories to keep single-directory entry counts bounded.  Callers
use :func:`sharded_path` (write), :func:`iter_sharded_files` (scan),
and :func:`find_sharded_file` (lookup) instead of hand-rolling paths.

Criteria for sharding a ``~/.sase/`` subdir:

* The directory grows unboundedly over time (append-only workload).
* Readers periodically list the entire directory (collectors, TUI).

Excluded from sharding: ``projects/`` (bounded by registered-project count),
``comments/``, ``reverted/``, ``user_question/``, ``notifications/``,
``telegram/``, ``axe/``, ``commit_state/``, ``logs/``, ``home/``,
``repos/``, ``spec_writer/``, ``images/``, ``archived/``, ``reboot/``, and bounded
top-level state files such as ``machine_name`` and the JSON stores — either
bounded, already structured, or below the threshold at which flat-directory
scans become noticeable.  Revisit individually if any of these later crosses
~1000 entries.

Project-scoped repository state
-------------------------------

Repositories that must exist once per machine and project, rather than once
per workspace, live below ``~/.sase/projects/<project_key>/repos/<role>``.
Hidden sidecars use this layout so ephemeral workspace cleanup and launch-time
repository preparation cannot copy them into ``sase/repos/`` checkouts.
"""

import os
import re
from collections.abc import Iterator, Mapping
from datetime import datetime
from pathlib import Path

from sase.core.state_write_guard import (
    assert_running_test_state_home_isolated,
    require_pytest_sandbox_root,
)
from sase.core.time import local_now


PYTEST_SANDBOX_MANAGED_TMPDIR_NAME = "managed-tmp"
"""Sandbox child that stands in for the managed temp root under pytest."""

_REGISTERED_MANAGED_TMP_ROOTS: set[str] = set()
"""Unsandboxed roots already offered to the registry in this process."""


def get_sase_managed_tmpdir(*parts: str) -> str:
    """Return a managed SASE temp directory.

    Honors $SASE_TMPDIR when explicitly configured; otherwise uses
    ``~/.sase/tmp`` so production handoff files do not land in the system temp
    dir. Optional *parts* create deterministic children under that root.

    Always pass at least one *part*: the bare root is what
    :mod:`sase.core.managed_tmp_reaper` scans, and files dropped directly into
    it are indistinguishable from the subdirectories it manages.  The only
    helper that resolves the bare root is :func:`managed_tmpdir_root`, and it
    exists for pruning rather than writing.

    Under pytest the root moves into this process's published sandbox instead,
    so the suite can never add entries to the developer's real managed root —
    a root neither the temp-leak guard's ``tempfile`` snapshot nor
    :mod:`sase.core.state_write_guard`'s ``~/.sase`` check used to cover. A
    pytest process with no published sandbox fails closed.
    """
    sandbox = require_pytest_sandbox_root(purpose="managed SASE temp directory")
    if sandbox is not None:
        base = sandbox / PYTEST_SANDBOX_MANAGED_TMPDIR_NAME
    else:
        base = _unsandboxed_managed_tmpdir_root()
    root = base
    for part in parts:
        root /= part
    root.mkdir(parents=True, exist_ok=True)
    if sandbox is None:
        _register_unsandboxed_managed_tmp_root(base)
    return str(root)


def _register_unsandboxed_managed_tmp_root(root: Path) -> None:
    """Offer the resolved production root to the managed-tmp-roots registry.

    Once per process per root; fail-open so registration can never break a
    launch. Never called for the pytest sandbox root.
    """
    key = str(root)
    if key in _REGISTERED_MANAGED_TMP_ROOTS:
        return
    _REGISTERED_MANAGED_TMP_ROOTS.add(key)
    from sase.core.managed_tmp_roots import try_register_managed_tmp_root

    try_register_managed_tmp_root(root, sase_home=sase_home())


def managed_tmpdir_root() -> Path:
    """Return the root :func:`get_sase_managed_tmpdir` resolves children under.

    Only the reaper wants this: it owns the whole root rather than one child,
    so it cannot ask for a subdirectory.  Sandbox-aware in exactly the same way
    as :func:`get_sase_managed_tmpdir`, and never creates the directory —
    nothing should write here, so a missing root simply means nothing to reap.
    """
    sandbox = require_pytest_sandbox_root(purpose="managed SASE temp directory")
    if sandbox is not None:
        return sandbox / PYTEST_SANDBOX_MANAGED_TMPDIR_NAME
    return _unsandboxed_managed_tmpdir_root()


def managed_tmpdir_root_for_env(environ: Mapping[str, str]) -> Path:
    """Resolve the managed temp root for an explicit environment mapping.

    Mirrors :func:`_unsandboxed_managed_tmpdir_root` without touching
    ``os.environ`` or the pytest sandbox, so the service layer can compare the
    root an interactive shell gives agents against the root a captured service
    environment gives the reaper. ``SASE_TMPDIR`` wins; otherwise the root is
    ``tmp`` under ``SASE_HOME`` (``~/.sase`` by default).
    """
    sase_tmpdir = environ.get("SASE_TMPDIR")
    if sase_tmpdir:
        return Path(sase_tmpdir).expanduser()
    sase_home_value = environ.get("SASE_HOME")
    base = (
        Path(sase_home_value).expanduser() if sase_home_value else Path.home() / ".sase"
    )
    return base / "tmp"


def _unsandboxed_managed_tmpdir_root() -> Path:
    """Return the managed temp root production uses, ignoring pytest sandboxing.

    Never creates the directory, so the suite's temp-leak guard can watch the
    developer's real root from inside a pytest process — where
    :func:`get_sase_managed_tmpdir` deliberately resolves somewhere else.
    """
    return managed_tmpdir_root_for_env(os.environ)


def sase_home() -> Path:
    """Return the root directory for SASE state.

    Refuses the OS account's real ``~/.sase`` while a pytest test is running.
    Call it lazily: a module-level constant built from it is computed during
    collection, before test isolation starts and before that refusal applies.
    """
    home = Path(os.environ.get("SASE_HOME") or Path.home() / ".sase").expanduser()
    assert_running_test_state_home_isolated(home)
    return home


def sase_subdir(subdir: str) -> Path:
    """Return a subdirectory under the SASE state root."""
    return sase_home() / subdir


def sase_projects_dir() -> Path:
    """Return the SASE projects directory."""
    return sase_subdir("projects")


def prompt_stash_path() -> Path:
    """Return the path to the global prompt-stash JSONL store.

    One per-user pile (``~/.sase/prompt_stash.jsonl``), not per-project: each
    stash entry records its originating project as metadata instead. A
    top-level file, so it is excluded from YYYYMM sharding.
    """
    return sase_home() / "prompt_stash.jsonl"


def user_config_dir() -> Path:
    """Return the directory holding the user's ``sase.yml`` and its overlays."""
    return Path("~/.config/sase").expanduser()


def machine_name_path() -> Path:
    """Return the path to the machine-local identity selector.

    This is one bounded top-level state file (``~/.sase/machine_name`` by
    default), not a sharded history or a portable configuration file.
    """
    return sase_home() / "machine_name"


_PROJECT_NAME_PATH_SEPARATORS = ("/", "\\")


def is_safe_path_component(component: object) -> bool:
    """Return True if *component* is a single non-escaping path name.

    Rejecting empty names, ``.``/``..``, surrounding whitespace, leading
    dots, NUL, and both path separators is what keeps a joined child
    under its parent after resolve. Nothing that passes these checks can
    escape by traversal.
    """
    if not isinstance(component, str) or not component:
        return False
    if component in {".", ".."}:
        return False
    if component != component.strip() or component.startswith("."):
        return False
    if any(separator in component for separator in _PROJECT_NAME_PATH_SEPARATORS):
        return False
    if "\x00" in component:
        return False
    return True


def require_safe_path_component(component: str, *, label: str = "name") -> str:
    """Raise ``ValueError`` unless *component* is a safe path component."""
    if not is_safe_path_component(component):
        raise ValueError(f"{label} must be a safe path component")
    return component


def is_under(path: Path, root: Path) -> bool:
    """Return whether *path* is *root* or below it, after resolving both.

    Follows symlinks. Use ``Path.is_relative_to`` when both paths are already
    normalized, or when checking many paths against one root (resolve the root
    once). An unresolvable path returns ``False``.
    """
    try:
        resolved_path = path.expanduser().resolve(strict=False)
        resolved_root = root.expanduser().resolve(strict=False)
    except (OSError, RuntimeError, ValueError):
        return False
    return resolved_path.is_relative_to(resolved_root)


def is_valid_sase_project_name(project_name: str) -> bool:
    """Return True if *project_name* is safe as one SASE projects child.

    Pure string inspection: rejecting empty names, ``.``/``..``, dotfiles,
    NUL, and both path separators is what enforces containment under
    ``sase_projects_dir()`` for a single path component. Nothing that passes
    these checks can escape that directory, so no filesystem check is needed.
    """
    if not project_name or project_name in {".", ".."}:
        return False
    if project_name.startswith(".") or "\x00" in project_name:
        return False
    if any(separator in project_name for separator in _PROJECT_NAME_PATH_SEPARATORS):
        return False
    return True


def validate_sase_project_name(project_name: str) -> None:
    """Raise ``ValueError`` if *project_name* is not a valid SASE project name."""
    if not is_valid_sase_project_name(project_name):
        raise ValueError(f"invalid SASE project name: {project_name!r}")


def _is_safe_project_key(project_key: object) -> bool:
    """Return True if *project_key* cannot escape a parent directory.

    Project keys may contain ``/`` so GitHub identities can nest as
    ``sase-org/sase``. Each slash-separated component must still be a
    safe path component: ``..``, empty segments, separators, leading
    dots, surrounding whitespace, and NUL are rejected.
    """
    if not isinstance(project_key, str) or not project_key:
        return False
    return all(is_safe_path_component(part) for part in project_key.split("/"))


def validate_sase_project_key(project_key: str) -> None:
    """Raise ``ValueError`` if *project_key* is not a safe project identity."""
    if not _is_safe_project_key(project_key):
        raise ValueError(f"invalid SASE project key: {project_key!r}")


def sase_project_dir(project_name: str, *parts: str) -> Path:
    """Return a path under ``sase_projects_dir() / project_name``.

    Raises ``ValueError`` if *project_name* is not a valid SASE project
    name. That check is what enforces containment under
    ``sase_projects_dir()``, matching the validated sinks that already
    call :func:`validate_sase_project_name`.
    """
    validate_sase_project_name(project_name)
    return sase_projects_dir().joinpath(project_name, *parts)


def get_sase_directory(subdir: str) -> str:
    """Get the path to a subdirectory under the SASE state root.

    Args:
        subdir: The subdirectory name (e.g., "hooks", "diffs", "chats")

    Returns:
        Full path like "/home/user/.sase/hooks"
    """
    return str(sase_subdir(subdir))


def ensure_sase_directory(subdir: str) -> str:
    """Ensure a SASE state subdirectory exists and return its path.

    Args:
        subdir: The subdirectory name (e.g., "hooks", "diffs", "chats")

    Returns:
        Full path to the created/existing directory
    """
    dir_path = get_sase_directory(subdir)
    Path(dir_path).mkdir(parents=True, exist_ok=True)
    return dir_path


def shorten_path(path: str) -> str:
    """Shorten a file path by replacing home directory with ~.

    Args:
        path: Full file path

    Returns:
        Path with home directory replaced by ~
    """
    from sase.content_layout import display_path

    return display_path(path, home_root=Path.home())


def make_safe_filename(name: str) -> str:
    """Convert a string to a safe filename by replacing non-alphanumeric chars.

    Args:
        name: The string to convert

    Returns:
        Safe filename with only alphanumeric chars and underscores
    """
    return re.sub(r"[^a-zA-Z0-9_]", "_", name)


# ---------------------------------------------------------------------------
# YYYYMM sharding
# ---------------------------------------------------------------------------

_SHARD_DIR_RE = re.compile(r"^\d{6}$")

_TS_SUFFIX_RE = re.compile(r"-(\d{6}_\d{6})(?:\.\w+)?$")
"""Matches ``-YYmmdd_HHMMSS`` at end of filename (before optional extension)."""

_TS_PREFIX_RE = re.compile(r"^(\d{14})(?:__|\.|$)")
"""Matches ``YYYYmmddHHMMSS`` at start of filename (e.g. dismissed_bundles)."""


def _sase_subdir(subdir: str) -> Path:
    """Return the ``~/.sase/<subdir>`` path (expanded, not necessarily existing)."""
    return sase_subdir(subdir)


def parse_filename_timestamp(filename: str) -> datetime | None:
    """Extract a datetime from a filename embedded timestamp, if any.

    Supports the two formats used across ``~/.sase/``:

    * ``-YYmmdd_HHMMSS`` suffix (chats, workflows, checks, hooks, diffs,
      mentors, comments).
    * ``YYYYmmddHHMMSS`` prefix (dismissed_bundles), optionally followed
      by ``__c<idx>`` or a file extension.

    Returns ``None`` if no timestamp can be parsed.
    """
    m = _TS_SUFFIX_RE.search(filename)
    if m:
        try:
            return datetime.strptime(m.group(1), "%y%m%d_%H%M%S")
        except ValueError:
            pass
    m = _TS_PREFIX_RE.match(filename)
    if m:
        try:
            return datetime.strptime(m.group(1), "%Y%m%d%H%M%S")
        except ValueError:
            pass
    return None


def _shard_name(ts: datetime) -> str:
    return ts.strftime("%Y%m")


def is_shard_dir_name(name: str) -> bool:
    """Return whether *name* is a YYYYMM shard directory name."""
    return _SHARD_DIR_RE.match(name) is not None


def sharded_path(
    subdir: str,
    filename: str,
    *,
    ts: datetime | None = None,
    ensure: bool = True,
) -> str:
    """Return the sharded path for a file under ``~/.sase/<subdir>/YYYYMM/<filename>``.

    The shard is chosen from, in order:

    1. An explicit ``ts`` argument.
    2. A ``YYmmdd_HHMMSS`` / ``YYYYmmddHHMMSS`` timestamp parsed from
       ``filename``.
    3. The configured-timezone ``local_now()``.

    If ``ensure=True``, the shard directory is created.
    """
    if ts is None:
        ts = parse_filename_timestamp(filename)
    if ts is None:
        ts = local_now()
    shard_dir = _sase_subdir(subdir) / _shard_name(ts)
    if ensure:
        shard_dir.mkdir(parents=True, exist_ok=True)
    return str(shard_dir / filename)


def iter_sharded_files(
    subdir: str,
    *,
    pattern: str = "*",
    include_legacy: bool = True,
) -> Iterator[Path]:
    """Yield file paths across all ``YYYYMM/`` shards under ``~/.sase/<subdir>/``.

    If ``include_legacy=True``, also yields any files directly in
    ``<subdir>/`` (pre-migration stragglers and external tools that
    don't know about sharding).

    ``pattern`` is passed through to :meth:`pathlib.Path.glob` — use
    ``"*"`` for all top-level files, ``"*.md"`` to filter by extension,
    or ``"**/*.json"`` to recurse (needed for ``plan_approval`` where
    each entry is a UUID subdirectory).
    """
    base = _sase_subdir(subdir)
    if not base.is_dir():
        return
    for entry in sorted(base.iterdir()):
        if entry.is_dir() and is_shard_dir_name(entry.name):
            yield from entry.glob(pattern)
    if include_legacy:
        for p in base.glob(pattern):
            if p.is_file():
                yield p


def find_sharded_file(
    subdir: str,
    filename: str,
    *,
    ts: datetime | None = None,
) -> str | None:
    """Look up a specific filename under ``~/.sase/<subdir>/``.

    Fast path: try the shard implied by ``ts`` or by a timestamp parsed
    from ``filename``.  Slow path: scan all ``YYYYMM/`` shards (plus
    the legacy top-level) for an exact match.  Returns ``None`` if not
    found.
    """
    base = _sase_subdir(subdir)
    if not base.is_dir():
        return None
    hint_ts = ts if ts is not None else parse_filename_timestamp(filename)
    if hint_ts is not None:
        fast = base / _shard_name(hint_ts) / filename
        if fast.is_file():
            return str(fast)
    legacy = base / filename
    if legacy.is_file():
        return str(legacy)
    for entry in base.iterdir():
        if entry.is_dir() and is_shard_dir_name(entry.name):
            candidate = entry / filename
            if candidate.is_file():
                return str(candidate)
    return None
