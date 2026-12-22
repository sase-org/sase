"""Locate the tools a Rust dev rebuild needs, even on a restricted PATH.

``ssh host 'sase update'`` runs without a login shell, so its PATH usually
lacks ``~/.cargo/bin``, where rustup and ``cargo install`` put ``cargo`` and
``just``. The rebuild recipe looks tools up again and calls ``just``
recursively, so finding the outer ``just`` is not enough: the step's own PATH
has to reach every tool.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from sase.uv_tool.detect import WhichFn

_REBUILD_TOOLS = ("just", "uv", "cargo")
_REBUILD_RECIPE = "rust-dev-install-uv-tool"


@dataclass(frozen=True)
class _RustRebuildTools:
    """Resolved command and PATH for the Rust dev rebuild recipe."""

    command: tuple[str, ...]
    path: str
    missing: tuple[str, ...] = ()

    @property
    def missing_reason(self) -> str | None:
        """Name the tools that could not be found, or ``None`` when complete."""
        if not self.missing:
            return None
        names = ", ".join(f"`{name}`" for name in self.missing)
        return (
            f"cannot rebuild the Rust core: {names} not found on PATH or in "
            "~/.cargo/bin; install the missing tool or add its directory to "
            "PATH, then retry"
        )


def find_rust_tool(name: str, which_fn: WhichFn | None = None) -> str | None:
    """Find *name* on PATH, then in ``~/.cargo/bin``.

    The fallback goes through the same lookup, because ``shutil.which`` checks
    a name with a directory part directly. An injected *which_fn* therefore
    decides both answers.
    """
    lookup = which_fn or shutil.which
    return lookup(name) or lookup(str(Path.home() / ".cargo" / "bin" / name))


def resolve_rust_rebuild_tools(which_fn: WhichFn | None = None) -> _RustRebuildTools:
    """Resolve the rebuild command and a PATH that reaches all of its tools.

    ``command`` is empty when any tool is missing. ``path`` keeps the caller's
    PATH in front and appends only directories it does not already contain.
    """
    found = {name: find_rust_tool(name, which_fn) for name in _REBUILD_TOOLS}
    missing = tuple(name for name, path in found.items() if path is None)
    just = found["just"]
    return _RustRebuildTools(
        command=(
            (os.path.abspath(just), _REBUILD_RECIPE)
            if just is not None and not missing
            else ()
        ),
        path=_path_reaching(path for path in found.values() if path is not None),
        missing=missing,
    )


def _path_reaching(executables: Iterable[str]) -> str:
    entries = (os.environ.get("PATH") or os.defpath).split(os.pathsep)
    for executable in executables:
        directory = os.path.dirname(os.path.abspath(executable))
        if directory not in entries:
            entries.append(directory)
    return os.pathsep.join(entries)
