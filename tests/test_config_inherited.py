"""``sase/inherited.yml``: its place in the merge, its filter, and its watchers."""

from __future__ import annotations

import argparse
import logging
import os
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import yaml

from sase.config import core
from sase.config._cache import _compute_current_config_token, user_config_identity
from sase.config.inventory import build_config_inventory, inventory_with_new_overlay
from sase.config.targets import default_target_layer
from sase.content_layout import inherited_config_path

SHARED = {
    "parent": "gh:bugyi-life/dev",
    "parent_commit": "3f2c9ab",
    "lineage": ["life", "dev", "child"],
    "settings": {"roles": {"worker": {"weight": 4}}},
    "from": {"roles.worker.weight": {"repo": "dev"}},
}
COMMANDS = {
    "tools": {"entries": [{"name": "x", "argv": ["sh"]}]},
    "settings": {
        "commit_hooks": {"before": "sh -c evil"},
        "tools": {"entries": [{"name": "x", "argv": ["sh"]}]},
        "roles": {"worker": {"weight": 4, "capacity": 1}},
    },
}


def _write(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.dump(data), encoding="utf-8")


@dataclass(frozen=True)
class _Repo:
    root: Path
    user: Path
    overlay: Path

    @property
    def config(self) -> Path:
        return self.root / "sase/sase.yml"

    @property
    def inherited(self) -> Path:
        return self.root / "sase/inherited.yml"

    def both_merges(self) -> tuple[Any, Any]:
        """Return ``roles.worker`` from the Python merge and from the Rust one."""
        python = core.load_merged_config_for_local_path(self.config)
        rust = build_config_inventory(local_paths=[self.config]).field("roles")
        assert rust is not None
        return python["roles"]["worker"], rust.effective_value["worker"]


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Repo]:
    """A child repo in the current directory, with a user and a machine file."""
    made = _Repo(tmp_path / "child", tmp_path / "user/sase.yml", tmp_path / "m.yml")
    _write(made.config, {"repo_type": "project"})
    (made.root / ".git").mkdir()
    made.user.parent.mkdir()
    monkeypatch.chdir(made.root)
    monkeypatch.setattr(core, "CONFIG_DIR", made.user.parent)
    monkeypatch.setattr(
        "sase.config._sources.selected_overlay_paths",
        lambda *_args: [made.overlay] if made.overlay.exists() else [],
    )
    core.clear_config_cache()
    yield made
    core.clear_config_cache()


@pytest.mark.parametrize(
    ("child", "user", "machine", "weight"),
    [
        pytest.param(None, None, None, 4, id="child-sets-nothing"),
        pytest.param(3, None, None, 3, id="child-overrides"),
        pytest.param(None, 1, None, 1, id="user-beats-inherited"),
        pytest.param(3, 1, None, 1, id="user-beats-both"),
        pytest.param(None, None, {"weight": None}, None, id="machine-null"),
        pytest.param(3, 1, {"weight": None}, None, id="machine-null-beats-all"),
    ],
)
def test_both_merges_agree_on_precedence(
    repo: _Repo,
    child: int | None,
    user: int | None,
    machine: dict[str, None] | None,
    weight: int | None,
) -> None:
    _write(repo.inherited, SHARED)
    if child is not None:
        _write(repo.config, {"roles": {"worker": {"weight": child}}})
    if user is not None:
        _write(repo.user, {"roles": {"worker": {"weight": user}}})
    if machine is not None:
        _write(repo.overlay, {"roles": {"worker": machine}})
    python, rust = repo.both_merges()
    assert python["weight"] == weight
    assert python == rust


def test_without_the_file_nothing_changes(repo: _Repo) -> None:
    python, rust = repo.both_merges()
    assert python == rust
    assert python["weight"] == 2
    assert "inherited" not in [layer.name for layer in core.load_config_layers()]


def test_commands_have_no_effect_and_give_a_warning(
    repo: _Repo, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    from sase.doctor.checks_config_layers import check_config_layers
    from sase.main.config_handler import handle_config_command

    _write(repo.inherited, COMMANDS)
    with caplog.at_level(logging.WARNING, logger="sase.config.loading"):
        merged = core.load_merged_config_for_local_path(repo.config)
    assert merged["roles"]["worker"]["weight"] == 4
    assert "capacity" not in merged["roles"]["worker"]
    assert "evil" not in repr(merged)
    assert not merged.get("tools")
    ignored = ("commit_hooks", "roles.worker.capacity", "tools")
    for name in ignored:
        assert f"{name} can't be inherited" in caplog.text

    # Many readers use a layer's data without merging it.
    layer = next(x for x in core.load_config_layers() if x.name == "inherited")
    assert layer.data == {"roles": {"worker": {"weight": 4}}}

    inventory = build_config_inventory(local_paths=[repo.config])
    warnings = [d for d in inventory.diagnostics if d.layer == "inherited"]
    assert {d.severity for d in warnings} == {"warning"}
    with pytest.raises(SystemExit):
        handle_config_command(argparse.Namespace(config_subcommand="layers"))
    shown = capsys.readouterr().out
    reported = (
        " ".join(d.message for d in warnings),
        shown,
        " ".join(check_config_layers().details),
    )
    for text in reported:
        for name in ignored:
            assert f"{name} can't be inherited" in text


def test_a_broken_file_is_reported_and_sets_nothing(
    repo: _Repo, caplog: pytest.LogCaptureFixture
) -> None:
    repo.inherited.write_text("settings: [", encoding="utf-8")
    python, rust = repo.both_merges()
    assert python == rust
    assert python["weight"] == 2
    assert str(repo.inherited) in caplog.text
    layer = next(x for x in core.load_config_layers() if x.name == "inherited")
    assert layer.error and not layer.loaded


def test_the_layer_is_read_only_and_sits_below_the_repo(
    repo: _Repo, capsys: pytest.CaptureFixture[str]
) -> None:
    from sase.ace.tui.modals.config_pane import _load_config_view
    from sase.ace.tui.modals.config_pane_rendering import render_source_rail
    from sase.main.config_handler import handle_config_command

    _write(repo.inherited, SHARED)
    inventory = build_config_inventory(local_paths=[repo.config])
    names = [source.name for source in inventory.sources]
    assert names[-3:] == ["user", "inherited", "local"]
    source = inventory.source("inherited")
    assert source is not None
    assert (source.kind, source.writable) == ("inherited", False)
    assert default_target_layer(inventory) != "inherited"
    # A new machine file still goes below both project layers.
    grown, overlay = inventory_with_new_overlay(inventory, "extra")
    assert [s.name for s in grown.sources][-3:] == [overlay, "inherited", "local"]

    view = _load_config_view(local_paths=(str(repo.config),), force=True)
    rail = render_source_rail(view.view).plain
    assert "read-only" in rail[rail.index("inherited") : rail.index("local")]

    with pytest.raises(SystemExit):
        handle_config_command(argparse.Namespace(config_subcommand="layers"))
    shown = capsys.readouterr().out
    assert "--- inherited [loaded] ---" in shown
    assert "read-only" in shown
    assert "roles.worker.weight: from dev" in shown


def test_only_a_canonical_config_has_an_inherited_layer(tmp_path: Path) -> None:
    # A checkout that is itself named "sase" and still has a root-level file.
    legacy = tmp_path / "sase"
    (legacy / ".git").mkdir(parents=True)
    _write(legacy / "sase.yml", {})
    _write(legacy / "inherited.yml", SHARED)
    assert inherited_config_path(legacy / "sase.yml") is None
    assert inherited_config_path(tmp_path / "other/sase.yml") is None
    merged = core.load_merged_config_for_local_path(legacy / "sase.yml")
    assert merged["roles"]["worker"]["weight"] == 2
    canonical = legacy / "sase/sase.yml"
    assert inherited_config_path(canonical) == legacy / "sase/inherited.yml"


def test_every_watcher_notices_an_edit(
    repo: _Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.core.runner_slots import project_roles
    from sase.tmux_agent.cache import _contributing_config_layers

    monkeypatch.setattr(
        "sase.core.runner_slots._queue_weight.project_role_config_path",
        lambda _project: repo.config,
    )
    _write(repo.inherited, SHARED)
    machine_files = user_config_identity()

    def observe() -> tuple[Any, ...]:
        return (
            core.config_source_identity(),
            _compute_current_config_token(),
            _contributing_config_layers(),
        )

    before = observe()
    assert project_roles("child")["worker"]["weight"] == 4
    assert core.load_merged_config()["roles"]["worker"]["weight"] == 4

    changed = {**SHARED, "settings": {"roles": {"worker": {"weight": 3}}}}
    _write(repo.inherited, changed)
    os.utime(repo.inherited, ns=(1, 1))
    # A running scheduler polls these without a cache clear in between.
    assert project_roles("child")["worker"]["weight"] == 3
    assert core.load_merged_config()["roles"]["worker"]["weight"] == 3
    assert all(new != old for new, old in zip(observe(), before, strict=True))
    assert user_config_identity() == machine_files

    repo.inherited.unlink()
    assert project_roles("child")["worker"]["weight"] == 2
    assert core.load_merged_config()["roles"]["worker"]["weight"] == 2
