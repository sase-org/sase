"""Local agent URL resolution through the CLI and file-hook entry points."""

from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import subprocess
from unittest.mock import MagicMock

import pytest

from sase.agents_sync.models import ProjectTarget, TargetSelection
from sase.core.agent_identity_facade import AgentIdentitySnapshot, AgentOwnerIdentity
from sase.core.paths import sase_projects_dir
from sase.file_hooks.engine import emit_file_hook_events
from sase.main.agent_handler import handle_agent_command
from sase.main.parser import create_parser
from sase.sdd.agent_urls import AgentUrlLookup, valid_agent_url
from sase.workspace_provider.marker import CheckoutMarker
from tests.file_hook_engine.helpers import event, hook

_BLOB = "https://github.com/org/demo--agents/blob/topic%2Fwork/"
_PROJECT = "gh_org__demo"


@pytest.fixture
def target(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ProjectTarget:
    """A numbered workspace, its research checkout and a local agents clone."""
    root = tmp_path / "demo_3"
    (root / "sase/repos/research/reports").mkdir(parents=True)
    (root / ".sase").mkdir()
    primary = tmp_path / "demo"
    primary.mkdir()
    marker = CheckoutMarker(
        "shortname", _PROJECT, 3, str(primary), str(tmp_path / "registry.json")
    )
    (root / ".sase/checkout.json").write_text(json.dumps(marker.to_dict()))
    project = sase_projects_dir() / _PROJECT
    project.mkdir(parents=True)
    (project / f"{_PROJECT}.sase").write_text(
        f"PROJECT_NAME: Display\nPROJECT_ALIASES: shortname\nWORKSPACE_DIR: {primary}\n"
    )
    sidecar = tmp_path / "agents"
    (sidecar / ".git").mkdir(parents=True)
    target = ProjectTarget(
        _PROJECT,
        "Display",
        primary,
        (primary, root),
        sidecar,
        "git@github.com:org/demo--agents.git",
    )

    def select(projects: tuple[str, ...]) -> TargetSelection:
        if projects != (_PROJECT,):
            pytest.fail(f"Expected the canonical project, got {projects}")
        return TargetSelection((target,), ())

    def local_git(
        cwd: Path, args: list[str], *, network: bool = False, op: str = ""
    ) -> subprocess.CompletedProcess[str]:
        if (
            network
            or cwd != sidecar
            or args != ["symbolic-ref", "--quiet", "--short", "HEAD"]
        ):
            pytest.fail(f"Unexpected git operation {op} {args} in {cwd}")
        return subprocess.CompletedProcess(args, 0, "topic/work\n", "")

    identity = AgentIdentitySnapshot(
        AgentOwnerIdentity("alice", "athena"),
        ("athena", "apollo"),
        ("alice.athena", "alice.apollo", "athena", "apollo"),
    )
    monkeypatch.setattr(
        AgentIdentitySnapshot, "current", classmethod(lambda cls: identity)
    )
    monkeypatch.setattr("sase.agents_sync.targets.resolve_sync_targets", select)
    monkeypatch.setattr("sase.agents_sync.git.run_git", local_git)
    monkeypatch.setattr(
        "sase.agent.names.get_reserved_agent_session_names_for_display",
        lambda: {"research.9n.final"},
    )
    monkeypatch.chdir(tmp_path)
    return target


def test_session_identity_and_foreign_owners(
    target: ProjectTarget, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = MagicMock(return_value={"reserved"})
    monkeypatch.setattr(
        "sase.agent.names.get_reserved_agent_session_names_for_display", registry
    )
    for folder, name in (("sessions", "existing"), ("families", "legacy")):
        page = target.sidecar_path / folder / f"alice.athena.{name}.md"
        page.parent.mkdir()
        page.touch()
    lookup = AgentUrlLookup()
    root = target.primary_roots[-1]
    for name, path in (
        ("solo", "agents/alice.athena.solo/README.md"),
        ("reserved", "sessions/alice.athena.reserved.md"),
        ("existing", "sessions/alice.athena.existing.md"),
        ("legacy", "families/alice.athena.legacy.md"),
        ("topic--code", "sessions/alice.athena.topic.md"),
        ("alice.apollo.topic--code", "sessions/alice.apollo.topic.md"),
        ("apollo.solo", "agents/alice.apollo.solo/README.md"),
    ):
        assert lookup.resolve(name, directory=str(root)) == _BLOB + path
    registry.assert_called_once_with()
    registry.return_value = {"solo"}
    assert (
        AgentUrlLookup().resolve("solo", directory=str(root))
        == _BLOB + "sessions/alice.athena.solo.md"
    )
    assert registry.call_count == 2


@pytest.mark.parametrize("option", ["-C", "--cwd", None])
def test_cli_and_hook_share_nested_sidecar_owner(
    target: ProjectTarget,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    option: str | None,
) -> None:
    from sase.sdd.store import resolve_sdd_store

    store = MagicMock(wraps=resolve_sdd_store)
    monkeypatch.setattr("sase.sdd.store.resolve_sdd_store", store)
    workspace = target.primary_roots[-1]
    research = workspace / "sase/repos/research"
    name = "research.9n.final"
    expected = f"{_BLOB}sessions/alice.athena.{name}.md"
    batch = emit_file_hook_events(
        [event(research, agent_name=name, project="Display")],
        hooks=[hook("render")],
        popen=MagicMock(),
    )
    assert batch is not None
    run = json.loads(batch.read_text())["runs"][0]
    assert run["project"] == "Display"
    assert run["agent_url"] == expected
    store.assert_called_once_with(workspace, 3)
    argv = ["agent", "url", name]
    if option:
        argv.extend([option, str(research / "reports")])
    else:
        monkeypatch.chdir(research / "reports")
    args = create_parser(only="agent").parse_args(argv)
    with pytest.raises(SystemExit) as caught:
        handle_agent_command(args)
    assert caught.value.code == 0
    assert capsys.readouterr() == (expected + "\n", "")


@pytest.mark.parametrize(
    "missing", ["owner", "branch", "remote", "project", "ambiguous", "mismatch"]
)
def test_unavailable_hosting_is_quiet(
    target: ProjectTarget,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    missing: str,
) -> None:
    roots = target.primary_roots
    if missing == "owner":
        monkeypatch.setattr(
            AgentIdentitySnapshot, "current", AgentIdentitySnapshot.unconfigured
        )
    elif missing == "branch":
        monkeypatch.setattr(
            "sase.agents_sync.git.run_git",
            MagicMock(return_value=subprocess.CompletedProcess([], 1, "", "")),
        )
    elif missing == "project":
        monkeypatch.setattr(
            "sase.bead.project_name.infer_project_name_from_cwd", lambda cwd: None
        )
    else:
        if missing == "remote":
            targets = (replace(target, remote_url=""),)
        elif missing == "mismatch":
            targets = (replace(target, primary_roots=(roots[0],)),)
        else:
            targets = (target, target)
        monkeypatch.setattr(
            "sase.agents_sync.targets.resolve_sync_targets",
            lambda projects: TargetSelection(targets, ()),
        )
    args = create_parser(only="agent").parse_args(
        ["agent", "url", "solo", "-C", str(roots[-1])]
    )
    with pytest.raises(SystemExit) as caught:
        handle_agent_command(args)
    assert caught.value.code == 1
    assert capsys.readouterr() == ("", "")


def test_missing_event_root_never_uses_cwd(
    target: ProjectTarget, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(target.primary_roots[-1])
    assert AgentUrlLookup().resolve("solo", directory="") is None


def test_missing_name_is_an_argument_error(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as caught:
        create_parser(only="agent").parse_args(["agent", "url"])
    assert caught.value.code == 2
    assert "NAME" in capsys.readouterr().err


@pytest.mark.parametrize(
    "bad",
    [
        "http://example.org/page",
        "https:///page",
        "https://a@host.example/page",
        "https://host.example:invalid/page",
        "https://host.example/path\\bad",
        "https://host.example/bad%zz",
        "https://host.example/a b",
        "https://host.example/page\nmore",
        "https://host.example/\u202epage",
    ],
)
def test_unsafe_urls_are_not_exported(bad: str) -> None:
    assert valid_agent_url(bad) is None
