"""AGENTS.md and reference-memory hint tests for ``sase repo open``."""

from __future__ import annotations

import argparse
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from sase.main.repo_handler_open import handle_open_command
from sase.main.repo_handler_common import RepoMatchResolution
from sase.main.workspace_handler_context import ProjectContext
from sase.repo_inventory import RepoInventory, RepoRecord
from tests.main.repo_handler_helpers import (
    project_context,
    project_record,
    repo_record,
    set_git_origin,
)

_TAILNET_REF = "gh:bbugyi200/tailnet"
_TAILNET_HTTPS = "https://github.com/bbugyi200/tailnet.git"
_TAILNET_SSH = "git@github.com:bbugyi200/tailnet.git"


def _read_line(path: Path | str) -> str:
    return (
        f"Read {path}/AGENTS.md now, before reading or editing other files. "
        "It may not be loaded automatically.\n"
    )


def _project_line(name: str) -> str:
    return (
        f"For {name}'s reference notes, run "
        f'`sase memory read -p {name} <note> -r "<why>"`.\n'
    )


def _checkout_line(name: str, quoted_path: Path | str) -> str:
    return (
        f"For {name}'s reference notes, run "
        f'`(cd {quoted_path} && sase memory read <note> -r "<why>")`.\n'
    )


def _write_agents_md(root: Path | str) -> None:
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    (root / "AGENTS.md").write_text("# instructions\n", encoding="utf-8")


def _add_memory(root: Path | str) -> None:
    (Path(root) / "sase" / "memory").mkdir(parents=True)


def _open(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    host_ctx: ProjectContext,
    *,
    requested: str,
    path: Path | str,
    record: RepoRecord | None = None,
) -> str:
    """Open *path*, assert success and path-only stdout, and return stderr.

    A *record* opens as a configured repo; without one the open is external,
    with *requested* as its canonical name.
    """
    monkeypatch.setattr(
        "sase.main.workspace_handler_list.prepare_opened_checkout",
        lambda *_args, **_kwargs: str(path),
    )
    monkeypatch.setattr(
        "sase.main.repo_open_external.resolve_external_project_reference",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        "sase.main.repo_open_external.open_external_repo",
        lambda *_args, **_kwargs: SimpleNamespace(
            canonical_name=requested, path=str(path)
        ),
    )
    rc = handle_open_command(
        argparse.Namespace(
            repo=requested, project="demo", workspace=0, reason="phase test"
        ),
        collect_inventory=lambda **_kwargs: RepoInventory(
            () if record is None else (record,)
        ),
        resolve_project_context=lambda _project: host_ctx,
        resolve_checkout=lambda *_args, **_kwargs: str(path),
        resolve_workspace_num=lambda _ctx, _ws: 0,
        match_repo=lambda *_args, **_kwargs: RepoMatchResolution(
            record=record, requested=requested, match_reason=None
        ),
        target_context=lambda _ctx, _repo: host_ctx,
        record_repo_open=lambda **_kwargs: None,
    )

    output = capsys.readouterr()
    assert rc == 0
    assert output.out == f"{path}\n"
    return output.err


def _register_tailnet(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    origin: str | None = _TAILNET_SSH,
    memory: bool = True,
) -> Path:
    """Register one enabled project whose key differs from its display name."""
    primary = tmp_path / "registered" / "tailnet"
    primary.mkdir(parents=True)
    if memory:
        _add_memory(primary)
    if origin is not None:
        set_git_origin(primary, origin)
    record = replace(
        project_record("gh_bbugyi200__tailnet", primary), display_name="tailnet"
    )
    monkeypatch.setattr(
        "sase.macro.glossary_catalog.enabled_project_records",
        lambda *_args, **_kwargs: (record,),
    )
    return primary


def _opened_tailnet(tmp_path: Path, *, origin: str | None = _TAILNET_HTTPS) -> Path:
    opened = tmp_path / "opened" / "tailnet"
    _write_agents_md(opened)
    _add_memory(opened)
    if origin is not None:
        set_git_origin(opened, origin)
    return opened


def test_open_linked_with_agents_md_only_prints_one_line(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    linked = repo_record(tmp_path, name="sase-core", kind="linked")
    _write_agents_md(linked.path)

    err = _open(
        monkeypatch,
        capsys,
        project_context(tmp_path),
        requested="sase-core",
        path=linked.path,
        record=linked,
    )

    assert err == _read_line(linked.path)


def test_open_external_with_agents_md_only_prints_one_line(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    opened = tmp_path / "external-click"
    _write_agents_md(opened)

    err = _open(
        monkeypatch,
        capsys,
        project_context(tmp_path),
        requested="gh:pallets/click",
        path=opened,
    )

    assert err == _read_line(opened)


def test_open_ignores_a_legacy_top_level_memory_directory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    opened = tmp_path / "external-click"
    _write_agents_md(opened)
    (opened / "memory").mkdir()

    err = _open(
        monkeypatch,
        capsys,
        project_context(tmp_path),
        requested="gh:pallets/click",
        path=opened,
    )

    assert err == _read_line(opened)


@pytest.mark.parametrize("memory", [False, True])
def test_open_without_agents_md_leaves_stderr_empty(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    memory: bool,
) -> None:
    linked = repo_record(tmp_path, name="sase-core", kind="linked")
    if memory:
        _add_memory(linked.path)

    err = _open(
        monkeypatch,
        capsys,
        project_context(tmp_path),
        requested="sase-core",
        path=linked.path,
        record=linked,
    )

    assert err == ""


def test_open_provider_ref_uses_the_registered_display_name(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _register_tailnet(monkeypatch, tmp_path)
    opened = _opened_tailnet(tmp_path)

    err = _open(
        monkeypatch,
        capsys,
        project_context(tmp_path),
        requested=_TAILNET_REF,
        path=opened,
    )

    assert err == _read_line(opened) + _project_line("tailnet")


def test_open_configured_name_uses_the_registered_display_name(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _register_tailnet(monkeypatch, tmp_path)
    linked = repo_record(tmp_path, name="tailnet", kind="linked")
    _write_agents_md(linked.path)
    _add_memory(linked.path)
    set_git_origin(Path(linked.path), _TAILNET_HTTPS)

    err = _open(
        monkeypatch,
        capsys,
        project_context(tmp_path),
        requested="tailnet",
        path=linked.path,
        record=linked,
    )

    assert err == _read_line(linked.path) + _project_line("tailnet")


def test_open_unregistered_repo_with_memory_prints_the_checkout_form(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _register_tailnet(monkeypatch, tmp_path)
    linked = repo_record(tmp_path, name="chezmoi", kind="linked")
    _write_agents_md(linked.path)
    _add_memory(linked.path)

    err = _open(
        monkeypatch,
        capsys,
        project_context(tmp_path),
        requested="chezmoi",
        path=linked.path,
        record=linked,
    )

    assert err == _read_line(linked.path) + _checkout_line("chezmoi", linked.path)


def test_open_survives_a_resolver_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def fail(_ref: str) -> None:
        raise OSError("registry unavailable")

    monkeypatch.setattr("sase.memory.cli_common.resolve_memory_cli_project", fail)
    opened = _opened_tailnet(tmp_path)

    err = _open(
        monkeypatch,
        capsys,
        project_context(tmp_path),
        requested=_TAILNET_REF,
        path=opened,
    )

    assert err == _read_line(opened) + _checkout_line(_TAILNET_REF, opened)


@pytest.mark.parametrize(
    ("requested", "opened_origin", "registered_origin", "registered_memory"),
    [
        pytest.param(
            _TAILNET_REF, None, _TAILNET_SSH, True, id="opened-origin-missing"
        ),
        pytest.param(
            _TAILNET_REF, _TAILNET_HTTPS, None, True, id="registered-origin-missing"
        ),
        pytest.param(
            "gh:someone-else/tailnet",
            "https://github.com/someone-else/tailnet.git",
            _TAILNET_SSH,
            True,
            id="origins-differ",
        ),
        pytest.param(
            _TAILNET_REF,
            _TAILNET_HTTPS,
            _TAILNET_SSH,
            False,
            id="registered-root-has-no-memory",
        ),
    ],
)
def test_open_unverified_project_prints_the_checkout_form(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    requested: str,
    opened_origin: str | None,
    registered_origin: str | None,
    registered_memory: bool,
) -> None:
    _register_tailnet(
        monkeypatch, tmp_path, origin=registered_origin, memory=registered_memory
    )
    opened = _opened_tailnet(tmp_path, origin=opened_origin)

    err = _open(
        monkeypatch,
        capsys,
        project_context(tmp_path),
        requested=requested,
        path=opened,
    )

    assert err == _read_line(opened) + _checkout_line(requested, opened)


def test_open_quotes_a_path_with_a_space_in_the_checkout_form(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _register_tailnet(monkeypatch, tmp_path)
    opened = tmp_path / "my notes"
    _write_agents_md(opened)
    _add_memory(opened)

    err = _open(
        monkeypatch,
        capsys,
        project_context(tmp_path),
        requested="gh:acme/notes",
        path=opened,
    )

    assert err == _read_line(opened) + _checkout_line("gh:acme/notes", f"'{opened}'")


def test_open_own_primary_checkout_with_agents_md_prints_no_hint(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    host_ctx = project_context(tmp_path)
    primary_path = host_ctx.primary_workspace_dir
    _write_agents_md(primary_path)
    primary = replace(
        repo_record(tmp_path, name="demo", kind="primary"), path=primary_path
    )

    err = _open(
        monkeypatch,
        capsys,
        host_ctx,
        requested="demo",
        path=primary_path,
        record=primary,
    )

    assert err == ""


@pytest.mark.parametrize("subdirectory", [".", "src/demo"])
def test_open_own_workspace_clone_prints_no_hint(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    subdirectory: str,
) -> None:
    clone = tmp_path / "workspaces" / "demo_3"
    _write_agents_md(clone)
    _add_memory(clone)
    cwd = clone / subdirectory
    cwd.mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(cwd)

    err = _open(
        monkeypatch,
        capsys,
        project_context(tmp_path),
        requested="demo",
        path=clone,
        record=repo_record(tmp_path, name="demo", kind="primary"),
    )

    assert err == ""


def test_open_linked_from_inside_that_checkout_still_prints_the_hint(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    linked = repo_record(tmp_path, name="sase-core", kind="linked")
    _write_agents_md(linked.path)
    monkeypatch.chdir(linked.path)

    err = _open(
        monkeypatch,
        capsys,
        project_context(tmp_path),
        requested="sase-core",
        path=linked.path,
        record=linked,
    )

    assert err == _read_line(linked.path)
