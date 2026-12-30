"""Current-project seeding precedence for the Memory panel's initial load."""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.ace.tui.memory_panel_catalog import (
    MemoryScopeRef,
    MemoryScopeSnapshot,
)
from sase.ace.tui.modals import memory_panel_load as mpl
from sase.current_project import CurrentProject
from sase.memory.read_log import memory_read_log_path, read_memory_read_events


def _scope(key: str, display_name: str) -> MemoryScopeRef:
    return MemoryScopeRef(
        kind="project",
        key=key,
        display_name=display_name,
        content_root="",
        memory_read_root=None,
        has_memory=True,
    )


def _snapshot(ref: MemoryScopeRef) -> MemoryScopeSnapshot:
    return MemoryScopeSnapshot(
        scope=ref,
        notes=(),
        tree=(),
        digests={},
        stats={},
        shadowed_stems=frozenset(),
        generated_paths=frozenset(),
        read_summaries={},
        diagnostics=(),
    )


def _install(
    monkeypatch: pytest.MonkeyPatch,
    *,
    ring: tuple[MemoryScopeRef, ...] = (),
    current_project: CurrentProject | None,
) -> None:
    monkeypatch.setattr(mpl, "build_memory_scope_ring", lambda _workspace: ring)
    monkeypatch.setattr(mpl, "load_memory_scope_snapshot", _snapshot)

    def fake_resolve(**_kwargs: object) -> CurrentProject | None:
        return current_project

    monkeypatch.setattr(mpl, "resolve_current_project", fake_resolve)


def _current(project_key: str) -> CurrentProject:
    return CurrentProject(
        project_key=project_key,
        display_name=project_key,
        origin="project",
        origin_ref=project_key,
        workflow_type="gh",
    )


def test_seeds_from_current_project_when_no_initial_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ring = (_scope("alpha", "Alpha"), _scope("beta", "Beta"))
    _install(monkeypatch, ring=ring, current_project=_current("beta"))

    result = mpl.load_memory_panel_initial_state(
        launch_workspace=None, initial_scope_key=None
    )

    assert result.scope_index == 1


def test_initial_scope_key_wins_over_current_project(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ring = (_scope("alpha", "Alpha"), _scope("beta", "Beta"))
    _install(monkeypatch, ring=ring, current_project=_current("beta"))

    result = mpl.load_memory_panel_initial_state(
        launch_workspace=None, initial_scope_key="alpha"
    )

    assert result.scope_index == 0


def test_session_scope_key_wins_over_current_project(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ring = (_scope("alpha", "Alpha"), _scope("beta", "Beta"))
    _install(monkeypatch, ring=ring, current_project=_current("beta"))

    result = mpl.load_memory_panel_initial_state(
        launch_workspace=None,
        session_scope_key="alpha",
    )

    assert result.scope_index == 0


def test_initial_scope_key_wins_over_session_scope_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ring = (_scope("alpha", "Alpha"), _scope("beta", "Beta"))
    _install(monkeypatch, ring=ring, current_project=_current("beta"))

    result = mpl.load_memory_panel_initial_state(
        launch_workspace=None,
        initial_scope_key="alpha",
        session_scope_key="beta",
    )

    assert result.scope_index == 0


def test_vanished_initial_scope_key_falls_back_to_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ring = (_scope("alpha", "Alpha"), _scope("beta", "Beta"))
    _install(monkeypatch, ring=ring, current_project=None)

    result = mpl.load_memory_panel_initial_state(
        launch_workspace=None,
        initial_scope_key="gone",
        session_scope_key="beta",
    )

    assert result.scope_index == 1


def test_seed_disabled_flag_keeps_default_index(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ring = (_scope("alpha", "Alpha"), _scope("beta", "Beta"))
    _install(monkeypatch, ring=ring, current_project=_current("beta"))

    result = mpl.load_memory_panel_initial_state(
        launch_workspace=None,
        initial_scope_key=None,
        seed_from_current_project=False,
    )

    assert result.scope_index == 0


def test_current_project_not_in_ring_falls_back_to_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ring = (_scope("alpha", "Alpha"), _scope("beta", "Beta"))
    _install(monkeypatch, ring=ring, current_project=_current("gamma"))

    result = mpl.load_memory_panel_initial_state(
        launch_workspace=None, initial_scope_key=None
    )

    assert result.scope_index == 0


def test_current_project_resolve_failure_falls_back_to_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ring = (_scope("alpha", "Alpha"), _scope("beta", "Beta"))
    monkeypatch.setattr(mpl, "build_memory_scope_ring", lambda _workspace: ring)
    monkeypatch.setattr(mpl, "load_memory_scope_snapshot", _snapshot)

    def raising_resolve(**_kwargs: object) -> CurrentProject | None:
        raise RuntimeError("boom")

    monkeypatch.setattr(mpl, "resolve_current_project", raising_resolve)

    result = mpl.load_memory_panel_initial_state(
        launch_workspace=None, initial_scope_key=None
    )

    assert result.scope_index == 0


def test_empty_ring_returns_no_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(monkeypatch, ring=(), current_project=_current("alpha"))

    result = mpl.load_memory_panel_initial_state(launch_workspace=None)

    assert result.ring == ()
    assert result.scope_index == 0
    assert result.snapshot is None


def test_record_strand_read_uses_memory_read_audit_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    memory_root = tmp_path / "sase" / "memory"
    memory_root.mkdir(parents=True)
    (memory_root / "decisions.md").write_text(
        "---\ntype: core\nweb: true\n---\nDescriptor.\n",
        encoding="utf-8",
    )
    strand_dir = memory_root / "decisions"
    strand_dir.mkdir()
    (strand_dir / "alpha.md").write_text(
        "---\nkeyword: Alpha\nsummary: Alpha summary.\n---\nAlpha body.\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("SASE_AGENT_NAME", "agent-a")
    monkeypatch.chdir(tmp_path)
    scope = MemoryScopeRef(
        kind="project",
        key="gh_demo__demo",
        display_name="Demo",
        content_root=str(tmp_path),
        memory_read_root=str(memory_root),
        has_memory=True,
    )

    result = mpl.record_memory_panel_strand_read(
        scope,
        web_slug="decisions",
        strand_slug="alpha",
    )

    assert result.identity == "decisions:alpha"
    events = read_memory_read_events(log_path=memory_read_log_path(cwd=tmp_path))
    assert len(events) == 1
    assert events[0].kind == "strand"
    assert events[0].selectors == ("decisions:alpha",)
    assert events[0].resolved_targets == ("decisions:alpha",)
    assert events[0].included_targets == ()
    assert events[0].agent_name == "agent-a"


def test_record_strand_read_falls_back_to_interactive_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    memory_root = tmp_path / "sase" / "memory"
    memory_root.mkdir(parents=True)
    (memory_root / "decisions.md").write_text(
        "---\ntype: core\nweb: true\n---\nDescriptor.\n",
        encoding="utf-8",
    )
    strand_dir = memory_root / "decisions"
    strand_dir.mkdir()
    (strand_dir / "alpha.md").write_text(
        "---\nkeyword: Alpha\nsummary: Alpha summary.\n---\nAlpha body.\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("SASE_AGENT_NAME", raising=False)
    monkeypatch.delenv("SASE_ARTIFACTS_DIR", raising=False)
    monkeypatch.chdir(tmp_path)
    scope = MemoryScopeRef(
        kind="project",
        key="gh_demo__demo",
        display_name="Demo",
        content_root=str(tmp_path),
        memory_read_root=str(memory_root),
        has_memory=True,
    )

    result = mpl.record_memory_panel_strand_read(
        scope,
        web_slug="decisions",
        strand_slug="alpha",
    )

    assert result.identity == "decisions:alpha"
    events = read_memory_read_events(log_path=memory_read_log_path(cwd=tmp_path))
    assert len(events) == 1
    assert events[0].kind == "strand"
    assert events[0].selectors == ("decisions:alpha",)
    assert events[0].resolved_targets == ("decisions:alpha",)
    assert events[0].included_targets == ()
    assert events[0].agent_source == "interactive"


def _seed_decisions_strand(root: Path) -> Path:
    memory_root = root / "sase" / "memory"
    memory_root.mkdir(parents=True, exist_ok=True)
    (memory_root / "decisions.md").write_text(
        "---\nweb: true\n---\nDescriptor.\n",
        encoding="utf-8",
    )
    strand_dir = memory_root / "decisions"
    strand_dir.mkdir(exist_ok=True)
    (strand_dir / "alpha.md").write_text(
        "---\nkeyword: Alpha\nsummary: Alpha summary.\n---\nAlpha body.\n",
        encoding="utf-8",
    )
    return memory_root


def test_record_strand_read_files_under_panel_project_when_cwd_differs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sase_home = tmp_path / "sase-home"
    sase_dir = tmp_path / "primary" / "sase"
    bob_dir = tmp_path / "primary" / "bob"
    sase_dir.mkdir(parents=True)
    bob_memory = _seed_decisions_strand(bob_dir)
    for key, name, checkout in (
        ("gh_demo__sase", "sase", sase_dir),
        ("gh_demo__bob", "bob", bob_dir),
    ):
        spec = sase_home / "projects" / key / f"{key}.sase"
        spec.parent.mkdir(parents=True, exist_ok=True)
        spec.write_text(
            f"WORKSPACE_DIR: {checkout}\nPROJECT_NAME: {name}\n",
            encoding="utf-8",
        )
    monkeypatch.setenv("SASE_HOME", str(sase_home))
    monkeypatch.delenv("SASE_AGENT_NAME", raising=False)
    monkeypatch.delenv("SASE_ARTIFACTS_DIR", raising=False)
    monkeypatch.delenv("SASE_AGENT_PROJECT_FILE", raising=False)
    monkeypatch.chdir(sase_dir)

    scope = MemoryScopeRef(
        kind="project",
        key="gh_demo__bob",
        display_name="bob",
        content_root=str(bob_dir),
        memory_read_root=str(bob_memory),
        has_memory=True,
    )
    result = mpl.record_memory_panel_strand_read(
        scope, web_slug="decisions", strand_slug="alpha"
    )

    assert result.event.project == "bob"
    assert result.event.target_project is None
    assert not memory_read_log_path("gh_demo__sase").exists()
    (event,) = read_memory_read_events(log_path=memory_read_log_path("gh_demo__bob"))
    assert event == result.event


def test_record_strand_read_for_home_scope_files_under_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sase_home = tmp_path / "sase-home"
    home_root = tmp_path / "user-home"
    home_memory = _seed_decisions_strand(home_root)
    monkeypatch.setenv("SASE_HOME", str(sase_home))
    monkeypatch.setattr(Path, "home", lambda: home_root)
    monkeypatch.delenv("SASE_AGENT_NAME", raising=False)
    monkeypatch.delenv("SASE_ARTIFACTS_DIR", raising=False)
    monkeypatch.delenv("SASE_AGENT_PROJECT_FILE", raising=False)
    monkeypatch.chdir(tmp_path)

    scope = MemoryScopeRef(
        kind="home",
        key="home",
        display_name="Home",
        content_root=str(home_root),
        memory_read_root=str(home_memory),
        has_memory=True,
    )
    result = mpl.record_memory_panel_strand_read(
        scope, web_slug="decisions", strand_slug="alpha"
    )

    assert result.event.project == "home"
    (event,) = read_memory_read_events(log_path=memory_read_log_path("home"))
    assert event == result.event
    assert not (sase_home / "projects" / "user-home").exists()
