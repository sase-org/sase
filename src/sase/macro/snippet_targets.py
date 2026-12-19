"""Snippet destination discovery and save-target resolution.

This module is intentionally UI-free: it resolves the Snipstop user config
(``~/.config/snipstop/snippets.yml`` or its chezmoi source) and opt-in
project-local ``.snipstop.yml`` files using the Rust ``sase_core_rs`` contract.
Redefinition analysis lives in :mod:`sase.snippet.redefinition`.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
from typing import Literal

from sase.core.snippet_catalog_facade import (
    load_snipstop_catalog,
    resolve_snipstop_config_path,
    resolve_snipstop_write_target,
)


#: Canonical discovery labels matched by the save-location picker.
#: The picker imports these instead of duplicating the literals below.
SNIPPET_USER_CONFIG_LABEL = "User snippets.yml"
SNIPPET_PROJECT_CONFIG_LABEL = "Project .snipstop.yml"
SNIPPET_USER_OVERLAY_LABEL_PREFIX = "User sase_"


@dataclass(frozen=True)
class SnippetConfigLocation:
    """A Snipstop YAML config file where a snippet can be saved."""

    label: str
    path: str
    display_path: str
    disabled_reason: str | None = None
    read_path: str | None = None

    @property
    def is_selectable(self) -> bool:
        return self.disabled_reason is None


def _short_display_path(path: str) -> str:
    home = str(Path.home())
    cwd = str(Path.cwd())
    if path.startswith(cwd + "/"):
        return "./" + path[len(cwd) + 1 :]
    if path.startswith(home + "/"):
        return "~" + path[len(home) :]
    return path


def _project_root_for_snippet_locations(
    project: str | None,
    launch_workspace: str | Path | None,
) -> Path | None:
    """Offer an overlay only for a workspace that the catalog can load."""
    from sase.snippet.catalog import resolve_snippet_catalog_context

    context = resolve_snippet_catalog_context(
        project, launch_workspace=launch_workspace
    )
    root = context.workspace_dir
    if root is not None and (
        context.key is not None
        or (root / ".sase").is_dir()
        or (root / "sase" / "sase.yml").is_file()
    ):
        return root
    return None


def _writability_reason(path: Path) -> str | None:
    if path.exists():
        if not path.is_file():
            return "not a file"
        if not os.access(path, os.W_OK):
            return "read-only"
        try:
            load_snipstop_catalog(config_path=path)
        except Exception as exc:
            msg = str(exc)
            if "expected mapping" in msg or "invalid type:" in msg:
                return "not a YAML mapping"
            return "invalid YAML"
        return None

    ancestor = path.parent
    while not ancestor.exists() and ancestor.parent != ancestor:
        ancestor = ancestor.parent
    if not ancestor.exists() or not os.access(ancestor, os.W_OK):
        return "directory is not writable"
    return None


def _default_user_snipstop_path() -> Path:
    cfg = resolve_snipstop_config_path(None)
    return Path(cfg.path)


def _resolve_write_target_paths(
    read_path: Path,
) -> tuple[Path, Path, Path | None, bool]:
    # Match the Rust mutation planner. Only the Snipstop file itself can
    # opt into chezmoi, independently of SASE's macro configuration.
    use_chezmoi = load_snipstop_catalog(config_path=read_path).settings.chezmoi
    target = resolve_snipstop_write_target(read_path, use_chezmoi=use_chezmoi)
    return (
        Path(target.read_path),
        Path(target.write_path),
        Path(target.apply_target) if target.apply_target else None,
        target.via_chezmoi,
    )


def load_snippet_config_locations(
    project: str | None = None,
    *,
    launch_workspace: str | Path | None = None,
) -> list[SnippetConfigLocation]:
    """Discover Snipstop config files offered to snippet save/management flows."""
    user_read = _default_user_snipstop_path()
    read_path, write_path, _apply, _via_chezmoi = _resolve_write_target_paths(user_read)
    candidates: list[tuple[str, Path, Path]] = [
        (SNIPPET_USER_CONFIG_LABEL, write_path, read_path)
    ]
    project_root = _project_root_for_snippet_locations(project, launch_workspace)
    if project_root is not None:
        local_config = project_root / ".snipstop.yml"
        candidates.append((SNIPPET_PROJECT_CONFIG_LABEL, local_config, local_config))
    return [
        SnippetConfigLocation(
            label=label,
            path=str(target_write),
            read_path=str(target_read),
            display_path=_short_display_path(str(target_read)),
            disabled_reason=_writability_reason(target_write),
        )
        for label, target_write, target_read in candidates
    ]


@dataclass(frozen=True)
class SnippetSaveTarget:
    """Where a saved Snipstop entry is read from and written to."""

    read_path: Path
    write_path: Path
    apply_target: Path | None
    via_chezmoi: bool
    display_path: str
    source: Literal["configured", "default"]
    fallback_reason: str | None


def resolve_snippet_save_target(configured: str | None = None) -> SnippetSaveTarget:
    """Resolve the Snipstop YAML file that receives a new or updated entry.

    When *configured* is omitted/empty (or rejected because of suffix/permission
    checks), resolves the active Snipstop user config via Rust
    (``resolve_snipstop_config_path`` + ``resolve_snipstop_write_target``).
    """
    fallback_reason: str | None = None
    resolved: Path | None = None
    source: Literal["configured", "default"] = "default"

    stripped = (configured or "").strip()
    if stripped:
        expanded = os.path.expanduser(os.path.expandvars(stripped))
        candidate = Path(expanded)
        if not candidate.is_absolute():
            default_parent = _default_user_snipstop_path().parent
            candidate = default_parent / candidate
        if candidate.suffix not in {".yml", ".yaml"}:
            fallback_reason = "must be a .yml or .yaml file"
        else:
            reason = _writability_reason(candidate)
            if reason is not None:
                fallback_reason = reason
            else:
                resolved = candidate
                source = "configured"

    if resolved is None:
        resolved = _default_user_snipstop_path()
        source = "default"

    read_path, write_path, apply_target, via_chezmoi = _resolve_write_target_paths(
        resolved
    )
    return SnippetSaveTarget(
        read_path=read_path,
        write_path=write_path,
        apply_target=apply_target,
        via_chezmoi=via_chezmoi,
        display_path=_short_display_path(str(read_path)),
        source=source,
        fallback_reason=fallback_reason,
    )


def snippet_save_target_for_location(
    location: SnippetConfigLocation,
) -> SnippetSaveTarget:
    """Return the save target that writes new entries to *location*."""
    read_path = Path(location.read_path or location.path)
    write_path = Path(location.path)
    return SnippetSaveTarget(
        read_path=read_path,
        write_path=write_path,
        apply_target=read_path if write_path != read_path else None,
        via_chezmoi=write_path != read_path,
        display_path=location.display_path,
        source="configured",
        fallback_reason=None,
    )


def load_snippet_template(path: str | Path, trigger: str) -> str:
    """Return the stored raw template for *trigger* in a Snipstop YAML file."""
    catalog = load_snipstop_catalog(config_path=Path(path))
    for entry in catalog.entries:
        if entry.trigger == trigger:
            return entry.raw_template
    raise KeyError(trigger)


def existing_snippet_names(config_path: str | Path) -> set[str]:
    """Return the snippet triggers defined in *config_path* only."""
    path = Path(config_path)
    if not path.is_file():
        return set()
    try:
        catalog = load_snipstop_catalog(config_path=path)
    except Exception:
        return set()
    return {entry.trigger for entry in catalog.entries}


__all__ = [
    "SNIPPET_PROJECT_CONFIG_LABEL",
    "SNIPPET_USER_CONFIG_LABEL",
    "SNIPPET_USER_OVERLAY_LABEL_PREFIX",
    "SnippetConfigLocation",
    "SnippetSaveTarget",
    "existing_snippet_names",
    "load_snippet_config_locations",
    "load_snippet_template",
    "resolve_snippet_save_target",
    "snippet_save_target_for_location",
]
