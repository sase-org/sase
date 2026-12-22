"""Shared argument types for ``sase artifact`` parser definitions.

Public names for the ``parser_artifact_*`` modules. Names are public so the
split modules can import them; the module itself is private (``_``-prefixed)
so no ``_``-prefixed name is ever imported across modules.
"""

from __future__ import annotations

import argparse

from sase.main.parser_bead import nonnegative_int

__all__ = ["positive_int"]


def positive_int(value: str) -> int:
    parsed = nonnegative_int(value)
    if parsed < 1:
        raise argparse.ArgumentTypeError("value must be at least 1")
    return parsed
