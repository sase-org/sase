"""Settings a repo inherits from its parent, read from ``sase/inherited.yml``.

``sase init`` writes the file. Rust owns the list of settings that a repo may
inherit, and everything else in the file is dropped on every read. So a file
edited by hand can't carry a command past the trust check on ``sase.yml``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sase.content_layout import inherited_config_path
from sase.core.rust import require_rust_binding

INHERITED_LAYER_NAME = "inherited"

_PROBLEMS = {
    "not_inheritable": "{path} can't be inherited, so it is ignored",
    "invalid_value": "{path} has an invalid value, so it is ignored",
}


@dataclass(frozen=True)
class _InheritedConfig:
    """The usable part of one ``inherited.yml``."""

    path: Path
    #: Shaped like any other config layer.
    settings: dict[str, Any] = field(default_factory=dict)
    #: The name of the repo that set each setting, by dotted path.
    sources: dict[str, str] = field(default_factory=dict)
    #: One sentence for each part of the file that has no effect.
    problems: tuple[str, ...] = ()
    #: Why the file could not be read at all.
    error: str | None = None


def load_inherited_config(config_path: Path | None) -> _InheritedConfig | None:
    """Read the file beside the project config at *config_path*, if there is one."""
    from sase.config.layers import load_yaml_file_with_metadata

    path = inherited_config_path(config_path) if config_path else None
    if path is None or config_path is None or not config_path.is_file():
        return None
    present, document, error = load_yaml_file_with_metadata(path)
    if not present:
        return None
    if document is None:
        return _InheritedConfig(path, error=error)
    out = require_rust_binding("read_inherited_config")({"document": document})
    return _InheritedConfig(
        path,
        settings=out["settings"],
        sources=out["sources"],
        problems=tuple(
            _PROBLEMS[item["reason"]].format(path=item["path"])
            for item in out["ignored"]
        ),
    )


__all__ = ["INHERITED_LAYER_NAME", "load_inherited_config"]
