"""A catalog of several projects for tests that fan a prompt out by project."""

from __future__ import annotations

from dataclasses import replace

import pytest

from sase.project_tags import ProjectTagCatalog, build_targets
from sase.workspace_provider._hookspec import WorkflowMetadata
from tests._project_tags_helpers import make_project_record
from tests._workspace_provider_helpers import _patch_workflow_metadata, git_metadata

_WORKFLOW_TYPES = {
    "sase": "gh",
    "gh_bobs-org__bob-cli": "gh",
    "gh_acme__widgets": "gh",
    "bob_cli": "git",
    "home": "git",
}


def _git_and_gh_metadata() -> tuple[WorkflowMetadata, ...]:
    return git_metadata() + (
        WorkflowMetadata(
            workflow_type="gh",
            ref_pattern=r"(?:^|(?<=\s))#gh(?:[_:]([a-zA-Z0-9_./-]+)|\(([^)]+)\))",
            display_name="GitHub",
            pre_allocated_env_prefix="SASE_GH",
        ),
    )


def _catalog() -> ProjectTagCatalog:
    """Projects whose directory keys differ from their names."""
    records = [
        make_project_record("sase"),
        make_project_record(
            "gh_bobs-org__bob-cli", display_name="bob-cli", aliases=["bob"]
        ),
        replace(
            make_project_record("gh_acme__widgets", display_name="widgets"),
            workspace_dir="/tmp/github/acme/widgets/",
        ),
        # Same agent-name suffix as ``bob-cli``.
        make_project_record("bob_cli"),
        make_project_record("home", system_managed=True),
    ]
    types_by_file = {
        record.project_file: _WORKFLOW_TYPES[record.project_name] for record in records
    }
    return ProjectTagCatalog(
        targets=tuple(
            build_targets(
                records,
                detect_workflow_type=types_by_file.__getitem__,
                get_display_name=str,
            )
        )
    )


def patch_fanout_catalog(monkeypatch: pytest.MonkeyPatch) -> list[None]:
    """Serve the fake catalog, returning a list that grows by one per load."""
    _patch_workflow_metadata(monkeypatch, _git_and_gh_metadata)
    catalog = _catalog()
    loads: list[None] = []

    def _load(*_args: object, **_kwargs: object) -> ProjectTagCatalog:
        loads.append(None)
        return catalog

    monkeypatch.setattr("sase.project_tags.catalog.load_project_tag_catalog", _load)
    return loads
