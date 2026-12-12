"""Replace native artifacts without exposing a missing or partial file.

``tools/dev_install_sase_core_rs`` loads this file by path from venvs that do
not have sase's dependencies yet, so it must import only the standard library.
"""

from __future__ import annotations

import os
import shutil
import zipfile
from collections.abc import Callable
from pathlib import Path

EXTENSION_FILENAME = "sase_core_rs.abi3.so"

#: Import root of an editable ``sase-core-rs`` install, relative to the
#: sase-core checkout. Every venv that registers the checkout imports from it.
EDITABLE_IMPORT_ROOT = Path("crates") / "sase_core_py" / "python"


def copy_atomic(
    source: Path,
    destination: Path,
    *,
    executable: bool = False,
    replace_file: Callable[[Path, Path], None] = os.replace,
) -> None:
    """Copy *source* beside *destination*, then rename it into place.

    A concurrent reader opens either the whole old file or the whole new one,
    and a process that already mapped the old file keeps its inode.
    """
    destination.parent.mkdir(parents=True, exist_ok=True)
    # Keep the destination's suffix last: sase-core ignores ``*.abi3.so``, so
    # a copy stranded by a kill cannot make the checkout look dirty.
    tmp = destination.with_name(f".{os.getpid()}.tmp.{destination.name}")
    try:
        shutil.copy2(source, tmp)
        if executable:
            tmp.chmod(tmp.stat().st_mode | 0o111)
        replace_file(tmp, destination)
    finally:
        tmp.unlink(missing_ok=True)


def install_editable_extension(
    source: Path,
    core_root: Path,
    *,
    replace_file: Callable[[Path, Path], None] = os.replace,
) -> None:
    """Swap *source* in as the extension that editable installs import."""
    package = core_root / EDITABLE_IMPORT_ROOT / "sase_core_rs"
    copy_atomic(source, package / EXTENSION_FILENAME, replace_file=replace_file)


def extract_extension(wheel: Path, destination: Path) -> None:
    """Write the extension module packed in *wheel* to *destination*."""
    with zipfile.ZipFile(wheel) as archive:
        member = next(
            (
                name
                for name in archive.namelist()
                if name.endswith(f"/{EXTENSION_FILENAME}") or name == EXTENSION_FILENAME
            ),
            None,
        )
        if member is None:
            raise RuntimeError(f"{EXTENSION_FILENAME} missing from wheel")
        destination.write_bytes(archive.read(member))
