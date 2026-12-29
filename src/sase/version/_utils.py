"""Internal helpers shared by runtime version inventory modules."""

from __future__ import annotations

import re
from pathlib import Path

VERSION_TAG_RE = re.compile(r"^v(?P<version>\d+\.\d+\.\d+(?:[-.a-zA-Z0-9]*)?)$")
DISTRIBUTION_NORMALIZE_RE = re.compile(r"[-_.]+")
IMPORT_MODULE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$")


def version_from_tag(tag: str | None) -> str | None:
    if tag is None:
        return None
    match = VERSION_TAG_RE.fullmatch(tag)
    if match is None:
        return None
    return match.group("version")


def is_newer(latest: str | None, installed: str | None) -> bool:
    """Return whether *latest* is newer than *installed* using PEP 440 rules.

    ``packaging`` is imported lazily so that a stale editable tool environment
    that predates the dependency can still import this module and run the
    read-only catalog commands. When ``packaging`` is unavailable we degrade to
    ``False`` rather than claiming an update without a valid PEP 440 comparison.
    """
    if not latest or not installed:
        return False
    try:
        from packaging.version import InvalidVersion, Version
    except ImportError:
        return False
    try:
        return Version(latest) > Version(installed)
    except InvalidVersion:
        return False


def normalize_distribution_name(distribution_name: str) -> str:
    return DISTRIBUTION_NORMALIZE_RE.sub("-", distribution_name).lower()


def metadata_value(metadata: object, key: str) -> str | None:
    getter = getattr(metadata, "get", None)
    if not callable(getter):
        return None
    value = getter(key)
    return value if isinstance(value, str) and value else None


def safe_str(value: object, default: str) -> str:
    return value if isinstance(value, str) and value else default


def append_warning(warnings: list[str], warning: str) -> None:
    if warning not in warnings:
        warnings.append(warning)


def path_str(path: Path | None) -> str | None:
    if path is None:
        return None
    return str(path)
