"""Path display helper shared by snippet catalog loading and projection."""

from __future__ import annotations

from pathlib import Path


def short_display_path(path: str | None) -> str | None:
    if not path:
        return None
    home = str(Path.home())
    if path.startswith(home + "/"):
        return "~" + path[len(home) :]
    return path
