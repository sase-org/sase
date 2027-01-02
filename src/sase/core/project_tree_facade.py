"""Schema-checked facade for the Rust-owned project tree."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from sase.core.rust import require_rust_binding

_PROJECT_TREE_WIRE_SCHEMA_VERSION = 1
"""Must match ``sase_core::project_tree``."""


def build_project_tree(repos: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Order *repos* parents first, and report what is wrong with their parents.

    Each repo is one ``ProjectTreeRepoWire`` dict. In the result, ``nodes`` holds
    every repo after its parent, including a stand-in for each parent that isn't
    among *repos*.
    """

    binding = require_rust_binding("build_project_tree")
    tree = binding(
        {"schema_version": _PROJECT_TREE_WIRE_SCHEMA_VERSION, "repos": list(repos)}
    )
    if (
        not isinstance(tree, dict)
        or tree.get("schema_version") != _PROJECT_TREE_WIRE_SCHEMA_VERSION
    ):
        raise RuntimeError(
            "sase_core_rs returned an incompatible project tree: schema_version "
            f"must be {_PROJECT_TREE_WIRE_SCHEMA_VERSION}"
        )
    return tree


__all__ = ["build_project_tree"]
