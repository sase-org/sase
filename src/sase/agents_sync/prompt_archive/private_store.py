"""Owner-only storage under ``<sase_home>/private`` for prompt-archive state.

Everything kept here names private files or holds their bytes, so each
directory is ``0700``, each file is ``0600``, and a symlink anywhere on the way
is refused instead of followed.
"""

from __future__ import annotations

from collections.abc import Mapping
import json
import os
from pathlib import Path
import tempfile

from sase.core.paths import sase_home, validate_sase_project_name


def private_store_directory(store: str, *parts: str) -> Path:
    """Return the ``0700`` directory ``private/<store>/<parts...>``."""

    current = sase_home()
    current.mkdir(parents=True, exist_ok=True)
    for part in ("private", store, *parts):
        current = current / part
        current.mkdir(exist_ok=True, mode=0o700)
        if current.is_symlink():
            raise OSError("private store directory must not be a symlink")
        os.chmod(current, 0o700)
    return current


def private_project_directory(store: str, project_key: str, *parts: str) -> Path:
    """Return one project's ``0700`` directory inside the private *store*."""

    validate_sase_project_name(project_key)
    return private_store_directory(store, project_key, *parts)


def validated_object_digest(sha256: str) -> str:
    """Return a lowercase SHA-256 digest, or raise ``ValueError``."""

    digest = sha256.lower()
    if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
        raise ValueError("private object digest is invalid")
    return digest


def write_private_json(path: Path, payload: Mapping[str, object]) -> None:
    """Atomically write one ``0600`` JSON file into a private directory."""

    if path.is_symlink():
        raise OSError("private store file must not be a symlink")
    descriptor, raw_tmp = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    tmp = Path(raw_tmp)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            os.chmod(tmp, 0o600)
            json.dump(payload, stream, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


__all__ = [
    "private_project_directory",
    "private_store_directory",
    "validated_object_digest",
    "write_private_json",
]
