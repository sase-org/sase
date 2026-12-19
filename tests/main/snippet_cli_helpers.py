"""Shared fixtures for ``sase snippet`` CLI handler tests."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sase.core.project_lifecycle_wire import (
    PROJECT_LIFECYCLE_WIRE_SCHEMA_VERSION,
    ProjectRecordWire,
)
from sase.macro import glossary_catalog as catalog_mod
from sase.macro.models import Macro

_SORTED_SNIPPETS = """# keep this comment
version: 1
snippets:
  greet: |-
    Hello $1!$0
  wrap: |-
    #[greet]$0
"""


def project_record(
    workspace: Path, *, display_name: str = "demo", key: str = "gh_demo__app"
) -> ProjectRecordWire:
    return ProjectRecordWire(
        schema_version=PROJECT_LIFECYCLE_WIRE_SCHEMA_VERSION,
        project_name=key,
        project_dir=f"/tmp/projects/{key}",
        project_file=f"/tmp/projects/{key}/{key}.sase",
        archive_file=None,
        workspace_dir=str(workspace),
        state="enabled",
        state_explicit=False,
        system_managed=False,
        active_claim_count=0,
        launchable=True,
        aliases=["demo"],
        warnings=[],
        parse_warnings=[],
        display_name=display_name,
    )


def install_writable_snippet_project(
    tmp_path: Path,
    monkeypatch: Any,
    body: str | None = _SORTED_SNIPPETS,
    *,
    display_name: str = "demo",
    macros: dict[str, Macro] | None = None,
) -> Path:
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)
    snipstop_dir = tmp_path / "snipstop"
    snipstop_dir.mkdir(parents=True, exist_ok=True)
    user_config = snipstop_dir / "snippets.yml"
    user_config.write_text("version: 1\nsnippets: {}\n", encoding="utf-8")
    monkeypatch.setenv("SNIPSTOP_CONFIG", str(user_config))

    project_overlay = workspace / ".snipstop.yml"
    if body is not None:
        project_overlay.write_text(body, encoding="utf-8")
    monkeypatch.setattr(
        catalog_mod,
        "list_project_records",
        lambda *_a, **_kw: [project_record(workspace, display_name=display_name)],
    )
    monkeypatch.setattr(
        "sase.macro.loader.get_all_macros",
        lambda project=None: dict(macros or {}),
    )
    return project_overlay
