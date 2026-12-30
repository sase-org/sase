"""Exercise explicit artifact queries against isolated project and Git state."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from sase.artifact_cli.open import handle_open
from sase.artifact_cli.path import handle_path
from sase.artifact_cli.read import handle_read
from sase.artifact_cli.show import handle_show
from sase.artifact_read_log import read_artifact_read_events
from sase.config import core as config_core
from sase.core.paths import sase_projects_dir
from sase.linked_repos import hidden_sidecar_clone_dir, sidecar_repo_clone_dir
from sase.main.parser import create_parser
from sase.sdd._git import run_sdd_git
from sase.sdd._artifact_link_outbox_io import read_artifact_link_outbox_entries
from sase.sdd._artifact_link_store_support import sidecar_index_path
from sase.sdd.store import write_sdd_store_record
from tests._conftest_environment import redirect_sase_home
from tests.sdd_store._helpers import clone, commit_all, git, init_bare_repo


_REPORT = "202608/report.md"
_REF = f"research:{_REPORT}"
_ATLAS = "gh_example__atlas"
_ORBIT = "gh_example__orbit"


def _report(root: Path, text: str) -> None:
    report = root / _REPORT
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(f"# {text}\n", encoding="utf-8")
    index = sidecar_index_path(root, _REF)
    index.parent.mkdir(parents=True, exist_ok=True)
    row = {
        "source_ref": f"research:202609/{text}-new.md",
        "relation": "supersedes",
        "target_ref": _REF,
    }
    index.write_text(
        json.dumps({"schema_version": 2, "artifact_ref": _REF, "rows": [row]}),
        encoding="utf-8",
    )


def _project(tmp_path: Path, name: str, key: str) -> Path:
    primary = tmp_path / name
    primary.mkdir()
    project = sase_projects_dir() / key
    project.mkdir(parents=True)
    (project / f"{key}.sase").write_text(
        f"PROJECT_NAME: {name}\nPROJECT_ALIASES: {name}-alias\nWORKSPACE_DIR: {primary}\n",
        encoding="utf-8",
    )
    remote = tmp_path / f"{name}.git"
    seed = tmp_path / f"{name}-seed"
    init_bare_repo(remote)
    clone(remote, seed)
    _report(seed, name)
    commit_all(seed, "Publish report")
    git(["push", "-u", "origin", "main"], seed)
    write_sdd_store_record(
        primary,
        {
            "schema_version": 2,
            "storage": "sidecar_repos",
            "provider": "github",
            "sidecars": {
                role: {"repo": f"example/{name}--{role}", "remote_url": str(remote)}
                for role in ("plans", "research")
            },
        },
    )
    return primary


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    redirect_sase_home(monkeypatch, tmp_path / ".sase")
    primary = _project(tmp_path, "atlas", _ATLAS)
    # A state-only directory must not shadow the display name.
    (sase_projects_dir() / "atlas" / "goals").mkdir(parents=True)
    root = tmp_path / "atlas_2"
    marker = root / ".sase" / "checkout.json"
    marker.parent.mkdir(parents=True)
    marker.write_text(
        json.dumps(
            {
                "project_name": "atlas",
                "project_key": _ATLAS,
                "workspace_num": 2,
                "primary_workspace_dir": str(primary),
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.chdir(root)
    monkeypatch.setenv("SASE_AGENT", "1")
    monkeypatch.setenv("SASE_AGENT_WORKSPACE_NUM", "2")
    monkeypatch.setenv("SASE_AGENT_NAME", "reader")
    return root


def _args(project: str | None = None, ref: str = _REF) -> argparse.Namespace:
    return argparse.Namespace(
        reference=ref, project=project, reason="Check the measurements", json=True
    )


@pytest.mark.parametrize("project", [None, "atlas"])
def test_fresh_workspace_reads_and_queues_local_link(
    workspace: Path, project: str | None, capsys: pytest.CaptureFixture[str]
) -> None:
    hidden = Path(hidden_sidecar_clone_dir(_ATLAS, "research"))
    assert not hidden.exists()
    assert handle_read(_args(project)) == 0
    captured = capsys.readouterr()
    assert captured.out == "# atlas\n"
    assert "warning: superseded by research:202609/atlas-new.md" in captured.err
    assert not Path(sidecar_repo_clone_dir(workspace, "research")).exists()
    [event] = read_artifact_read_events(project=_ATLAS)
    assert event.resolved_path == str(hidden / _REPORT)
    assert event.target_project is None and event.recorded_link
    [queued] = read_artifact_link_outbox_entries(_ATLAS)
    assert queued.row is not None and queued.row["target_ref"] == _REF


def test_workspace_hit_precedes_hidden_clone(
    workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _report(Path(sidecar_repo_clone_dir(workspace, "research")), "draft")
    assert handle_read(_args("atlas-alias")) == 0
    assert capsys.readouterr().out == "# draft\n"
    assert not Path(hidden_sidecar_clone_dir(_ATLAS, "research")).exists()


def test_other_project_uses_its_hidden_report_links_and_audit_only(
    workspace: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    other = _project(tmp_path, "orbit", _ORBIT)
    # A nested primary must not inherit its enclosing checkout's remote.
    outer_marker = tmp_path / ".sase" / "checkout.json"
    outer_marker.write_bytes((workspace / ".sase" / "checkout.json").read_bytes())
    _report(Path(sidecar_repo_clone_dir(workspace, "research")), "local")
    _report(Path(sidecar_repo_clone_dir(other, "research")), "stale")
    hidden = Path(hidden_sidecar_clone_dir(_ORBIT, "research")) / _REPORT
    args = create_parser(only="artifact").parse_args(
        ["artifact", "read", "-p", "orbit", _REF, "Check the measurements"]
    )
    assert handle_read(args) == 0
    captured = capsys.readouterr()
    assert captured.out == "# orbit\n"
    assert "warning: superseded by research:202609/orbit-new.md" in captured.err
    assert "Links:" in captured.err
    assert "local-new" not in captured.err and "stale-new" not in captured.err
    assert "another project" in captured.err and "no SASE agent" not in captured.err
    [event] = read_artifact_read_events(project=_ATLAS)
    assert event.target_project == _ORBIT and not event.recorded_link
    assert event.resolved_path == str(hidden)
    assert not read_artifact_read_events(project=_ORBIT)
    assert not read_artifact_link_outbox_entries(_ATLAS)
    assert not read_artifact_link_outbox_entries(_ORBIT)

    # A local hit must work even when the remote has gone offline.
    (tmp_path / "orbit.git").rename(tmp_path / "offline")
    assert handle_show(_args(_ORBIT)) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["links"][0]["source_ref"] == "research:202609/orbit-new.md"
    assert payload["resolution"]["candidates"] == [str(hidden)]
    assert handle_path(_args("ORBIT-ALIAS")) == 0
    assert capsys.readouterr().out.strip() == str(hidden)
    opened: list[Path] = []

    def viewer(path: Path, _result: object) -> list[str]:
        opened.append(path)
        return ["true"]

    monkeypatch.setattr("sase.artifact_cli.open._viewer_command", viewer)
    assert handle_open(_args("orbit")) == 0
    assert opened == [hidden]
    assert read_artifact_read_events(project=_ATLAS) == (event,)


def test_stale_clone_refreshes_once_then_explains_offline_miss(
    workspace: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    remote = tmp_path / "atlas.git"
    hidden = Path(hidden_sidecar_clone_dir(_ATLAS, "research"))
    clone(remote, hidden)
    seed = tmp_path / "atlas-seed"
    (seed / "202608/recent.md").write_text("new report\n", encoding="utf-8")
    commit_all(seed, "Add a new report")
    git(["push"], seed)
    assert handle_read(_args(ref="research:202608/recent.md")) == 0
    assert capsys.readouterr().out == "new report\n"
    remote.rename(tmp_path / "offline")
    assert handle_read(_args(ref="research:202608/missing.md")) == 1
    captured = capsys.readouterr()
    assert not captured.out
    assert "status 'missing'" in captured.err
    assert "Hidden clone lookup failed:" in captured.err
    assert "remote" in captured.err


def test_document_transfer_progress_cannot_extend_the_read_deadline(
    workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Simulate a transfer whose progress keeps resetting the Git stall timer.
    script = (
        "for i in 1 2 3 4 5 6 7 8 9 10; do "
        "printf 'Receiving objects: %s\\r' \"$i\" >&2; sleep 0.05; done"
    )

    def slow_clone(*_args: object, **_kwargs: object) -> None:
        monkeypatch.setattr(
            "sase.sdd._git_runner.sdd_git_command",
            lambda _argv: ["sh", "-c", script],
        )
        run_sdd_git(
            ["clone", "source", "target"],
            cwd=workspace,
            op="test.clone",
            timeout=5.0,
            check=True,
            capture_output=True,
        )
        pytest.fail("Git finished after the reader deadline")

    monkeypatch.setenv("SASE_SDD_GIT_NETWORK_TRANSFER_CEILING", "10")
    monkeypatch.setattr("sase.artifact_cli.project_query._CLONE_BUDGET_SECONDS", 0.15)
    monkeypatch.setattr(
        "sase.artifact_cli.project_query.ensure_hidden_sidecar_clone_root", slow_clone
    )
    assert handle_read(_args()) == 1
    captured = capsys.readouterr()
    assert not captured.out
    assert "status 'missing'" in captured.err
    assert "exceeded streaming ceiling" in captured.err
    assert not read_artifact_read_events(project=_ATLAS)


@pytest.mark.parametrize("command", ["read", "show", "path", "open"])
def test_project_help_and_unknown_project(
    command: str, capsys: pytest.CaptureFixture[str]
) -> None:
    parser = create_parser(only="artifact")
    with pytest.raises(SystemExit) as exit_info:
        parser.parse_args(["artifact", command, "--help"])
    assert exit_info.value.code == 0
    help_text = capsys.readouterr().out
    assert "-p PROJECT" in help_text and "--project PROJECT" in help_text
    args = parser.parse_args(
        ["artifact", command, "--project", "unknown-atlas", _REF]
        + (["Inspect report"] if command == "read" else [])
    )
    handlers = {
        "read": handle_read,
        "show": handle_show,
        "path": handle_path,
        "open": handle_open,
    }
    assert handlers[command](args) == 1
    assert "unknown-atlas" in capsys.readouterr().err


def test_project_not_set_up_here_names_its_setup_command(
    workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = Path(config_core.CONFIG_DIR) / "sase.yml"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(
        "projects: {fleet: {repo: git:tools, aliases: [net]}}\n", encoding="utf-8"
    )
    config_core.clear_config_cache()
    assert handle_read(_args("net")) == 1
    assert "`sase project add fleet`" in capsys.readouterr().err


def test_wrong_hidden_remote_never_supplies_a_report(
    workspace: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _project(tmp_path, "orbit", _ORBIT)
    hidden = Path(hidden_sidecar_clone_dir(_ORBIT, "research"))
    clone(tmp_path / "atlas.git", hidden)
    assert handle_read(_args("orbit")) == 1
    captured = capsys.readouterr()
    assert not captured.out
    assert "status 'missing'" in captured.err
    assert "remote mismatch" in captured.err
    assert (hidden / _REPORT).read_text(encoding="utf-8") == "# atlas\n"
    assert not read_artifact_read_events(project=_ATLAS)


def test_ambiguous_workspace_result_does_not_try_the_hidden_clone(
    workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = Path(sidecar_repo_clone_dir(workspace, "research"))
    for month in ("202606", "202607"):
        (root / month).mkdir(parents=True)
        (root / month / "report.md").write_text(month, encoding="utf-8")
    assert handle_path(_args("atlas")) == 1
    assert "status 'ambiguous'" in capsys.readouterr().err
    assert not Path(hidden_sidecar_clone_dir(_ATLAS, "research")).exists()


def test_cross_project_audit_failure_withholds_body(
    workspace: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _project(tmp_path, "orbit", _ORBIT)

    def fail_audit(*_args: object, **_kwargs: object) -> None:
        raise OSError("audit failed")

    monkeypatch.setattr("sase.artifact_cli.read.append_artifact_read_event", fail_audit)
    assert handle_read(_args("orbit")) == 1
    captured = capsys.readouterr()
    assert "audit failed" in captured.err
    assert not captured.out
    assert not read_artifact_link_outbox_entries(_ATLAS)
