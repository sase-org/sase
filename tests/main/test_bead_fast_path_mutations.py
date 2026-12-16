"""Tests for bead CLI fast-path mutations and their side effects."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

from sase.bead.cli_location import BeadsLocation
from sase.bead.operation_context import BeadOperationContext
from sase.bead.project import BEADS_DIRNAME_NON_VC
from sase.main import bead_fast_path
from sase.main.bead_fast_path import (
    _mutation_commit_message,
    try_handle_bead_fast_path,
)
from sase.sdd.store import SddStore


def test_fast_path_rm_uses_rust_on_sidecar_layout(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    from sase.bead.cli_common import storage_plan_path
    from sase.bead.model import IssueType
    from sase.bead.project import BeadProject

    root = tmp_path / "plans"
    plan = tmp_path / "plan.md"
    plan.write_text("# Fast path\n", encoding="utf-8")
    design = storage_plan_path(plan.resolve())

    with BeadProject.init(root, beads_dirname="beads") as project:
        first = project.create("Fast plan", IssueType.PLAN, design=design, tier="epic")
        second = project.create(
            "Second fast plan", IssueType.PLAN, design=design, tier="epic"
        )

    assert first.id == "plans-1"
    assert second.id == "plans-2"
    assert first.design == design

    context = bead_fast_path._FastPathContext(
        read_beads_dirs=[root / "beads"],
        write_beads_dir=root / "beads",
        relativize_design_paths=False,
    )
    summaries: list[dict[str, Any]] = []

    def record_published(_beads_dir: Path, summary: dict[str, Any]) -> bool:
        summaries.append(summary)
        return True

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        bead_fast_path,
        "_resolve_fast_path_context",
        lambda _argv: context,
    )
    monkeypatch.setattr(
        bead_fast_path,
        "_apply_mutation_side_effects",
        record_published,
    )
    monkeypatch.setattr(
        "sase.bead.sync.schedule_current_bead_refresh",
        lambda: None,
    )

    assert try_handle_bead_fast_path(["rm", "plans-1", "plans-2"]) == 0
    output = capsys.readouterr().out
    assert "✗ Removed: plans-1 — Fast plan" in output
    assert "✗ Removed: plans-2 — Second fast plan" in output
    assert summaries[-1]["operation"] == "rm"
    assert summaries[-1]["issue_ids"] == ["plans-1", "plans-2"]


def test_mutation_commit_messages_match_slow_path_contract() -> None:
    assert _mutation_commit_message("+1", ["beads-1"]) == ("chore(beads): +1 beads-1")
    assert _mutation_commit_message("create", ["beads-1"]) == (
        "chore(beads): create beads-1"
    )
    assert _mutation_commit_message("update", ["beads-1"]) == (
        "chore(beads): update beads-1"
    )
    assert _mutation_commit_message("update", ["beads-1", "beads-2"]) == (
        "chore(beads): update beads-1 beads-2"
    )
    assert _mutation_commit_message("open", ["beads-1"]) == (
        "chore(beads): reopen beads-1"
    )
    assert _mutation_commit_message("close", ["beads-1", "beads-2"]) == (
        "chore(beads): close beads-1 beads-2"
    )
    assert _mutation_commit_message("return", ["beads-1"]) == (
        "chore(beads): return beads-1"
    )
    assert _mutation_commit_message("rm", ["beads-1", "beads-2"]) == (
        "chore(beads): remove beads-1 beads-2"
    )
    assert _mutation_commit_message("dep_add", ["beads-1", "beads-2"]) == (
        "chore(beads): link beads-1 -> beads-2"
    )
    assert (
        _mutation_commit_message("dep_rm", ["beads-1", "beads-2", "beads-3"])
        == "chore(beads): unlink beads-1 -> beads-2 beads-3"
    )


def test_unchanged_fast_path_mutation_skips_auto_commit(
    tmp_path: Path, monkeypatch
) -> None:
    auto_commit = MagicMock()
    monkeypatch.setattr(
        "sase.bead.cli_common.auto_commit_bead_store",
        auto_commit,
    )

    bead_fast_path._apply_mutation_side_effects(
        tmp_path,
        {
            "operation": "update",
            "changed": False,
            "issue_ids": ["beads-1"],
        },
    )

    auto_commit.assert_not_called()


def test_routed_fast_path_commit_failure_reports_unpublished(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    context = _routed_separate_repo_context(tmp_path)
    auto_commit = MagicMock(return_value=False)
    monkeypatch.setattr(
        "sase.bead.cli_common.auto_commit_bead_store",
        auto_commit,
    )

    assert (
        bead_fast_path._apply_mutation_side_effects(
            context.write_beads_dir,
            {
                "operation": "update",
                "changed": True,
                "issue_ids": ["owner-1"],
            },
            bead_context=context,
        )
        is False
    )

    auto_commit.assert_called_once()
    assert "could not be committed for publication" in capsys.readouterr().err


def test_warm_sidecar_fast_mutation_commits_without_network_git(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    from sase.bead.model import IssueType
    from sase.bead.project import BeadProject
    from sase.sdd import _commit_store
    from sase.sdd.store import write_sdd_store_record

    primary = tmp_path / "project"
    workspace = tmp_path / "project_2"
    primary.mkdir()
    workspace.mkdir()
    marker_dir = workspace / ".sase"
    marker_dir.mkdir()
    (marker_dir / "checkout.json").write_text(
        json.dumps(
            {
                "project_name": "project",
                "project_key": "project",
                "workspace_num": 2,
                "primary_workspace_dir": str(primary),
                "registry_path": str(primary / ".sase/registry.json"),
                "schema_version": 1,
            }
        ),
        encoding="utf-8",
    )
    write_sdd_store_record(
        primary,
        {
            "schema_version": 2,
            "storage": "sidecar_repos",
            "provider": "github",
            "sidecars": {
                "plans": {
                    "repo": "acme/project--plans",
                    "remote_url": "git@example.com:acme/project--plans.git",
                },
                "research": {
                    "repo": "acme/project--research",
                    "remote_url": "git@example.com:acme/project--research.git",
                },
            },
        },
    )
    plans = workspace / "sase/repos/plans"
    plans.mkdir(parents=True)
    subprocess.run(["git", "init"], cwd=plans, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "SASE Test"], cwd=plans, check=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.invalid"],
        cwd=plans,
        check=True,
    )
    with BeadProject.init(plans, beads_dirname="beads") as project:
        issue = project.create("Warm mutation", IssueType.PLAN)
    (plans / ".gitignore").write_text("beads/beads.db*\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=plans, check=True)
    subprocess.run(
        ["git", "commit", "-m", "seed"], cwd=plans, check=True, capture_output=True
    )

    git_ops: list[str] = []
    original_run_git = _commit_store.run_sdd_git

    def recording_run_git(*args, **kwargs):
        git_ops.append(str(kwargs.get("op")))
        return original_run_git(*args, **kwargs)

    monkeypatch.setattr(_commit_store, "run_sdd_git", recording_run_git)
    monkeypatch.setattr(
        "sase.config.load_merged_config",
        lambda: {
            "sdd": {
                "push_after_commit": False,
                "bead_refresh": {"mode": "off", "ttl_seconds": 120},
            }
        },
    )
    monkeypatch.chdir(workspace)

    assert (
        try_handle_bead_fast_path(["update", issue.id, "--status", "in_progress"]) == 0
    )

    assert "✓ Updated issue:" in capsys.readouterr().out
    assert git_ops
    assert not any(
        token in operation
        for operation in git_ops
        for token in ("fetch", "pull", "push", "clone")
    )
    subject = subprocess.run(
        ["git", "log", "-1", "--format=%s"],
        cwd=plans,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert subject == f"chore(beads): update {issue.id}"


def _routed_separate_repo_context(tmp_path: Path) -> BeadOperationContext:
    sdd_dir = tmp_path / "owner-sdd"
    store = SddStore(
        storage="separate_repo",
        sdd_dir=sdd_dir,
        repo_root=sdd_dir,
    )
    return BeadOperationContext(
        invocation_cwd=tmp_path / "caller",
        location=BeadsLocation(
            root=sdd_dir,
            beads_dirname=BEADS_DIRNAME_NON_VC,
            storage="separate_repo",
            store=store,
        ),
        project_key="owner",
        project_label="owner",
        primary_workspace=tmp_path / "owner",
    )


def test_execute_bead_cli_materializes_when_the_fast_path_context_defers(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    from sase.bead.model import IssueType
    from sase.bead.project import BeadProject

    with BeadProject.init(tmp_path) as project:
        issue = project.create(
            "Deferred", IssueType.TASK, task_type="bug", size="small"
        )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sase.bead.workspace.resolve_primary_workspace", lambda: None)
    monkeypatch.setattr(
        bead_fast_path,
        "_resolve_fast_path_context",
        lambda _argv: None,
    )

    argv = ["ref", "add", issue.id, "bead:sase-c8"]
    assert try_handle_bead_fast_path(argv) is None
    assert bead_fast_path.execute_bead_cli(argv, materialize=True) == 0

    assert f"✓ Added reference to {issue.id}: bead:sase-c8" in capsys.readouterr().out
