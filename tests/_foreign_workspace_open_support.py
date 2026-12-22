"""Real-git layout for opening repo clones that belong to another workspace."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path

import pytest

from sase.finalizers.declaration import FinalContextPublication, publish_final_context
from sase.finalizers.declaration_store import FINAL_CONTEXT_HOST_FILENAME
from sase.finalizers.plan import resolve_and_persist_finalizer_plan
from sase.macro.directives import PromptDirectives
from sase.main.parser import create_parser
from sase.main.repo_handler import handle_repo_command
from sase.main.workspace_handler import handle_workspace_command
from sase.main.workspace_handler_context import ProjectContext
from sase.repo_inventory import RepoCloneRecord, RepoInventory, RepoKind, RepoRecord
from sase.workspace_provider.store import WorkspaceStore
from tests.finalizers_live_e2e_test_helpers import (
    attach_bare_remote,
    commit_instance,
    config_for,
    init_live_repo,
    isolate_host_config,
    prepare_live_env,
    run_git,
    use_config,
)

LINKED_NAME = "core"
EXTERNAL_NAME = "gh:pallets/click"
RUN_WORKSPACE = 11
WORKSPACES = (0, 11, 18, 19)


@dataclass(frozen=True)
class ForeignOpenLayout:
    """Project ``demo`` with a primary checkout and three numbered workspaces."""

    root: Path
    artifacts: Path
    host_ctx: ProjectContext
    monkeypatch: pytest.MonkeyPatch

    def checkout(self, workspace_num: int) -> Path:
        name = "demo" if workspace_num <= 1 else f"demo_{workspace_num}"
        return self.root / name

    def linked(self, workspace_num: int) -> Path:
        if workspace_num <= 1:
            return self.root / "core-primary"
        return self.checkout(workspace_num) / "sase/repos/linked" / LINKED_NAME

    def external(self, workspace_num: int) -> Path:
        return self.checkout(workspace_num) / "sase/repos/external/gh/pallets/click"

    def clone(self, ref: str, workspace_num: int) -> Path:
        return (
            self.linked(workspace_num)
            if ref == LINKED_NAME
            else self.external(workspace_num)
        )

    def open(
        self, ref: str, workspace_num: int | None = None, *, project: str = "demo"
    ) -> int:
        argv = ["repo", "open", ref, "-p", project, "-r", "study the capture code"]
        if workspace_num is not None:
            argv += ["-w", str(workspace_num)]
        with pytest.raises(SystemExit) as exc_info:
            handle_repo_command(create_parser().parse_args(argv))
        return int(exc_info.value.code or 0)

    def legacy_open(self, workspace_num: int) -> int:
        argv = ["workspace", "open", "-p", LINKED_NAME, "-r", "study"]
        with pytest.raises(SystemExit) as exc_info:
            handle_workspace_command(
                create_parser().parse_args([*argv, str(workspace_num)])
            )
        return int(exc_info.value.code or 0)

    def publish(self) -> FinalContextPublication:
        use_config(
            self.monkeypatch,
            config_for({"commit": commit_instance()}, ("commit",)),
        )
        resolve_and_persist_finalizer_plan(
            PromptDirectives(), artifacts_dir=str(self.artifacts)
        )
        return publish_final_context(artifacts_dir=str(self.artifacts))

    def obligated_checkouts(self) -> set[str]:
        """Return the checkouts the finalizer would ask this run to commit."""
        self.publish()
        host = json.loads(
            (self.artifacts / FINAL_CONTEXT_HOST_FILENAME).read_text(encoding="utf-8")
        )
        return {record["path"] for record in host["repositories"]}

    def record_write(self, path: Path) -> None:
        row = {
            "event": "ToolUse",
            "tool_name": "Write",
            "tool_input_summary": {"file_path": str(path)},
        }
        with (self.artifacts / "tool_calls.jsonl").open("a", encoding="utf-8") as log:
            log.write(json.dumps(row) + "\n")


def write_checkout_marker(checkout: Path, *, primary: Path, workspace_num: int) -> None:
    marker = checkout / ".sase" / "checkout.json"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(
        json.dumps(
            {
                "project_name": primary.name,
                "project_key": f"{primary.name}-key",
                "workspace_num": workspace_num,
                "primary_workspace_dir": str(primary),
                "registry_path": str(checkout.parent / "registry.json"),
                "schema_version": 1,
            }
        ),
        encoding="utf-8",
    )


@pytest.fixture
def foreign_open_layout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> ForeignOpenLayout:
    """Bind a run to workspace 11 of ``demo``, with every repo clone in place."""
    isolate_host_config(monkeypatch, tmp_path)
    project_file = tmp_path / "sase-home" / "projects" / "demo" / "demo.sase"
    project_file.parent.mkdir(parents=True)
    primary = tmp_path / "demo"
    project_file.write_text(f"WORKSPACE_DIR: {primary}\n", encoding="utf-8")
    layout = ForeignOpenLayout(
        root=tmp_path,
        artifacts=tmp_path / "artifacts",
        host_ctx=ProjectContext(
            project_name="demo",
            project_file=str(project_file),
            primary_workspace_dir=str(primary),
            store=WorkspaceStore(str(primary)),
        ),
        monkeypatch=monkeypatch,
    )
    for num in WORKSPACES:
        checkout = init_live_repo(layout.checkout(num))
        exclude = checkout / ".git" / "info" / "exclude"
        exclude.write_text("/sase/repos/\n", encoding="utf-8")
        if num > 1:
            write_checkout_marker(checkout, primary=primary, workspace_num=num)
        # A managed checkout without a remote is an obligation of its own kind.
        attach_bare_remote(checkout, tmp_path / "remotes" / f"demo_{num}.git")
        attach_bare_remote(
            init_live_repo(layout.linked(num)),
            tmp_path / "remotes" / f"core_{num}.git",
        )
        external = init_live_repo(layout.external(num))
        run_git(external, "remote", "add", "origin", "git@github.com:pallets/click.git")

    _patch_open_resolution(layout)
    prepare_live_env(monkeypatch, layout.artifacts, layout.checkout(RUN_WORKSPACE))
    monkeypatch.setenv("SASE_AGENT_PROJECT_FILE", str(project_file))
    monkeypatch.setenv("SASE_AGENT_WORKSPACE_NUM", str(RUN_WORKSPACE))
    monkeypatch.setenv("SASE_ACTIVE_PROJECT_DIR", str(layout.checkout(RUN_WORKSPACE)))
    monkeypatch.setenv("SASE_LINKED_REPOS_JSON", "[]")
    return layout


def _patch_open_resolution(layout: ForeignOpenLayout) -> None:
    """Resolve the fixture's repos and checkouts without cloning or config."""
    inventory = RepoInventory(
        (
            _record(layout, "demo", "primary"),
            _record(layout, LINKED_NAME, "linked"),
            _record(layout, EXTERNAL_NAME, "external"),
        )
    )
    # The deprecated spelling resolves the linked repo's own ProjectSpec.
    legacy_ctx = ProjectContext(
        project_name=LINKED_NAME,
        project_file=str(layout.root / "sase-home/projects/core/core.sase"),
        primary_workspace_dir=str(layout.linked(0)),
        store=WorkspaceStore(str(layout.linked(0))),
        is_sibling=True,
        is_configured_linked_repo=True,
        linked_host_primary_workspace_dir=layout.host_ctx.primary_workspace_dir,
    )

    def resolve_checkout(
        ctx: ProjectContext, workspace_num: int, *, materialize: bool
    ) -> str:
        del materialize
        if ctx.project_name == LINKED_NAME:
            return str(layout.linked(workspace_num))
        return str(layout.checkout(workspace_num))

    patch = layout.monkeypatch.setattr
    patch(
        "sase.main.workspace_handler._resolve_project_context",
        lambda project: legacy_ctx if project == LINKED_NAME else layout.host_ctx,
    )
    patch("sase.main.workspace_handler._resolve_checkout_path", resolve_checkout)
    patch("sase.main.repo_handler.collect_repo_inventory", lambda **_kwargs: inventory)
    patch(
        "sase.repo_inventory.collect_repo_inventory", lambda *_a, **_kwargs: inventory
    )
    patch("sase.main.repo_open_external.list_project_records", lambda *_a, **_k: [])
    patch("sase.sdd.files.ensure_bare_git_sdd_initialized", lambda *_a, **_k: None)
    patch("sase.axe.runner_workspace.prepare_workspace", lambda *_a, **_k: True)


def _record(layout: ForeignOpenLayout, name: str, kind: RepoKind) -> RepoRecord:
    paths = {
        num: layout.checkout(num) if kind == "primary" else layout.clone(name, num)
        for num in WORKSPACES
    }
    return RepoRecord(
        name=name,
        kind=kind,
        project="demo",
        project_key="demo",
        path=str(paths[0]),
        exists=True,
        auto_clone=False,
        description=None,
        source="test",
        env_name=None,
        clones=tuple(
            RepoCloneRecord(workspace_num=num, path=str(path), exists=True)
            for num, path in paths.items()
        ),
    )
