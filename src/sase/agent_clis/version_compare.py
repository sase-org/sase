"""Order installed agent-CLI versions against a declared latest version."""

from __future__ import annotations

import re
from collections.abc import Callable

from sase.plugins.latest import is_newer

from .models import VersionCompare

_TOKEN_RE = re.compile(r"\d+|[A-Za-z]+")

NaturalVersionKey = tuple[tuple[int, int | str], ...]
Pep440NewerFn = Callable[[str | None, str | None], bool]


def _natural_version_key(version: str) -> NaturalVersionKey | None:
    """Tokenize a release id so mixed digit/letter ids compare totally.

    Digit runs sort as integers and letter runs as casefolded strings, with
    digits before letters at the same position. Returns ``None`` when the
    value has no comparable tokens.
    """
    tokens = _TOKEN_RE.findall(version)
    if not tokens:
        return None
    key: list[tuple[int, int | str]] = []
    for token in tokens:
        if token.isdigit():
            key.append((0, int(token)))
        else:
            key.append((1, token.casefold()))
    return tuple(key)


def is_update_available(
    latest: str | None,
    installed: str | None,
    compare: VersionCompare,
    *,
    pep440_newer: Pep440NewerFn = is_newer,
) -> bool:
    """Return whether *latest* is an update relative to *installed*."""
    if not latest or not installed:
        return False
    if compare is VersionCompare.PEP440:
        return pep440_newer(latest, installed)
    if compare is VersionCompare.EXACT:
        return latest != installed
    if compare is VersionCompare.NATURAL:
        latest_key = _natural_version_key(latest)
        installed_key = _natural_version_key(installed)
        if latest_key is None or installed_key is None:
            return latest != installed
        return latest_key > installed_key
    return pep440_newer(latest, installed)


__all__ = [
    "is_update_available",
]
