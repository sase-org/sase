"""The MEMORY lane starts git only after HEAD or a note file changed.

These tests run the real history service against real repositories and
count the ``git`` processes it starts through a logging ``git`` on
``PATH`` (the Rust core finds git there too).
"""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sase.ace.tui.memory_history import AceMemoryHistory, ace_memory_history
from sase.ace.tui.memory_reads import MemoryReadDisplayEvent
from sase.ace.tui.widgets.prompt_panel._agent_display_async import (
    AgentDisplayWorkerMixin,
)
from sase.ace.tui.widgets.prompt_panel._agent_display_state import (
    DetailHeaderSummary,
)
from sase.ace.tui.widgets.prompt_panel._agent_memory_versions import (
    resolve_event_chips,
    resolve_launch_row,
)
from sase.memory.history.scopes import git_repo_root
from sase.memory.history.service import HistoryService
from sase.memory.read_log import READ_LOG_SCHEMA_VERSION, MemoryReadEvent

_NOTE = "sase/memory/tui.md"


class _GitCounter:
    """Counts git processes started since the last call."""

    def __init__(self, log: Path) -> None:
        self._log = log
        self._seen = 0

    def __call__(self) -> int:
        lines = self._log.read_text().splitlines() if self._log.exists() else []
        started = len(lines) - self._seen
        self._seen = len(lines)
        return started


@pytest.fixture
def git_starts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _GitCounter:
    real_git = shutil.which("git")
    assert real_git is not None
    log = tmp_path / "git.log"
    shim = tmp_path / "bin" / "git"
    shim.parent.mkdir()
    shim.write_text(f'#!/bin/sh\necho x >> "{log}"\nexec "{real_git}" "$@"\n')
    shim.chmod(0o755)
    monkeypatch.setenv("PATH", str(shim.parent), prepend=":")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    return _GitCounter(log)


def _git(repo: Path, *args: str) -> str:
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.com")
    return subprocess.run(
        ["git", *identity, *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _commit(repo: Path, text: str) -> str:
    """Commit *text* as the note and return its blob OID."""
    note = repo / _NOTE
    note.parent.mkdir(parents=True, exist_ok=True)
    note.write_text(text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", text.strip())
    return _git(repo, "rev-parse", f"HEAD:{_NOTE}")


def _new_repo(path: Path, *init_args: str) -> Path:
    path.mkdir()
    _git(path, "init", "-b", "main", *init_args)
    return path


def _loose(tmp_path: Path) -> Path:
    return _new_repo(tmp_path / "repo")


def _packed(tmp_path: Path) -> Path:
    repo = _new_repo(tmp_path / "repo")
    _commit(repo, "zero\n")
    _git(repo, "pack-refs", "--all")
    assert not (repo / ".git/refs/heads/main").exists()
    return repo


def _worktree(tmp_path: Path) -> Path:
    main = _new_repo(tmp_path / "main")
    _commit(main, "zero\n")
    _git(main, "worktree", "add", "-b", "side", str(tmp_path / "side"))
    return tmp_path / "side"


def _packed_worktree(tmp_path: Path) -> Path:
    side = _worktree(tmp_path)
    _git(side, "pack-refs", "--all")
    return side


def _reftable(tmp_path: Path) -> Path:
    try:
        return _new_repo(tmp_path / "repo", "--ref-format=reftable")
    except subprocess.CalledProcessError:
        pytest.skip("this git has no reftable support")


_LAYOUTS = [_loose, _packed, _worktree, _packed_worktree, _reftable]


def _event(repo: Path, oid: str, selector: str = "tui.md") -> SimpleNamespace:
    return SimpleNamespace(
        id=selector,
        project="",
        cwd=str(repo),
        selectors=(selector,),
        canonical_path=selector,
        blob_oid=oid,
        included_blob_oids=(),
    )


def _chip(history: AceMemoryHistory, event: Any) -> str | None:
    chip, _pins = resolve_event_chips(event, history=history, service=history.service)
    return chip.text if chip is not None else None


def _history() -> tuple[AceMemoryHistory, list[float]]:
    clock = [1000.0]
    return AceMemoryHistory(HistoryService(), _clock=lambda: clock[0]), clock


@pytest.mark.parametrize("layout", _LAYOUTS)
def test_lane_runs_git_only_after_a_commit_or_an_edit(
    layout: Callable[[Path], Path], tmp_path: Path, git_starts: _GitCounter
) -> None:
    repo = layout(tmp_path)
    oid = _commit(repo, "one\n")
    if layout in (_packed, _packed_worktree):
        _git(repo, "pack-refs", "--all")
    event = _event(repo, oid)
    history, clock = _history()

    git_starts()
    assert _chip(history, event) == "≡ now"
    assert git_starts() > 0

    # Unchanged: no git, however much time passes.
    for _ in range(3):
        clock[0] += 3600.0
        assert _chip(history, event) == "≡ now"
    assert git_starts() == 0

    # An edited note drops the "now" chip on the very next refresh.
    (repo / _NOTE).write_text("two\n")
    edited = _chip(history, event)
    assert edited is not None and edited != "≡ now"
    assert git_starts() > 0
    assert _chip(history, event) == edited
    assert git_starts() == 0

    # So does the commit, which leaves the note file itself untouched.
    _git(repo, "commit", "-am", "two")
    git_starts()
    committed = _chip(history, event)
    assert committed is not None and committed.endswith("⟲ 1 newer")
    assert git_starts() > 0
    clock[0] += 3600.0
    assert _chip(history, event) == committed
    assert git_starts() == 0


def test_commit_in_another_branch_starts_no_git(
    tmp_path: Path, git_starts: _GitCounter
) -> None:
    side = _worktree(tmp_path)
    event = _event(side, _commit(side, "one\n"))
    history, _ = _history()
    _chip(history, event)

    _commit(tmp_path / "main", "elsewhere\n")
    git_starts()
    assert _chip(history, event) == "≡ now"
    assert git_starts() == 0


def test_checkouts_sharing_a_scope_key_keep_their_own_answers(
    tmp_path: Path, git_starts: _GitCounter
) -> None:
    side = _worktree(tmp_path)
    main = tmp_path / "main"
    oid = _git(side, "rev-parse", f"HEAD:{_NOTE}")
    (main / _NOTE).write_text("dirty\n")
    history, _ = _history()
    scopes = [
        SimpleNamespace(**{**scope.to_dict(), "scope_key": "project:shared"})
        for scope in map(history.service.project_scope, (main, side))
    ]
    history._service = SimpleNamespace(
        timeline=lambda scope, selector, include_hidden: HistoryService().timeline(
            SimpleNamespace(to_dict=lambda: vars(scope)),  # type: ignore[arg-type]
            selector,
            include_hidden=include_hidden,
        )
    )

    answers = [
        history.version_for_blob(scope, "tui.md", oid)["now_matches"]
        for scope in scopes
    ]
    assert answers == [False, True]


def test_failed_lookup_is_not_retried_on_every_refresh(
    tmp_path: Path, git_starts: _GitCounter
) -> None:
    repo = _loose(tmp_path)
    event = _event(repo, _commit(repo, "one\n"), "missing.md")
    history, clock = _history()
    assert _chip(history, event) is None

    git_starts()
    clock[0] += 5.0
    assert _chip(history, event) is None
    assert git_starts() == 0

    # A failure can be a passing git error, so it is retried, ever slower.
    clock[0] += 30.0
    assert _chip(history, event) is None
    assert git_starts() > 0
    clock[0] += 31.0
    assert _chip(history, event) is None
    assert git_starts() == 0

    # A new commit may add the note, so it retries at once.
    (repo / "sase/memory/missing.md").write_text("here\n")
    _commit(repo, "two\n")
    assert _chip(history, event) == "◌ uncommitted at read"


def test_passing_git_error_keeps_the_last_answer(
    tmp_path: Path, git_starts: _GitCounter, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _loose(tmp_path)
    event = _event(repo, _commit(repo, "one\n"))
    history, clock = _history()
    assert _chip(history, event) == "≡ now"
    _commit(repo, "two\n")

    def _fail(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        raise ValueError("git timed out")

    with monkeypatch.context() as patch:
        patch.setattr(history.service, "timeline", _fail)
        assert _chip(history, event) == "≡ now"
    clock[0] += 30.0
    chip = _chip(history, event)
    assert chip is not None and chip.endswith("⟲ 1 newer")


def test_launch_row_from_workspace_head_is_memoized(
    tmp_path: Path, git_starts: _GitCounter
) -> None:
    repo = _loose(tmp_path)
    (repo / "AGENTS.md").write_text("# Agents\n")
    _commit(repo, "one\n")
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    head = _git(repo, "rev-parse", "HEAD")
    (artifacts / "agent_meta.json").write_text(f'{{"workspace_head": "{head}"}}')
    agent = SimpleNamespace(
        workspace_dir=str(repo), get_artifacts_dir=lambda: str(artifacts)
    )
    history, clock = _history()

    def chip() -> str:
        row = resolve_launch_row(agent, history=history, service=history.service)
        assert row is not None and row.chip is not None
        return row.chip.text

    assert chip() == "≡ now"
    git_starts()
    clock[0] += 3600.0
    assert chip() == "≡ now"
    assert git_starts() == 0

    (repo / "AGENTS.md").write_text("# Agents, again\n")
    _commit(repo, "two\n")
    assert chip() == "v1 ⟲ 1 newer since launch"


def test_folder_outside_git_starts_no_git(
    tmp_path: Path, git_starts: _GitCounter
) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    history, _ = _history()
    assert git_repo_root(plain) is None
    assert _chip(history, _event(plain, "a" * 40)) is None
    assert git_starts() == 0


def test_lane_refreshes_share_the_app_history(
    tmp_path: Path, git_starts: _GitCounter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real refresh path keeps its memo from one refresh to the next."""
    repo = _loose(tmp_path)
    oid = _commit(repo, "one\n")
    read = MemoryReadEvent(
        schema_version=READ_LOG_SCHEMA_VERSION,
        id="read",
        timestamp="2026-05-24T14:20:08+00:00",
        project="",
        cwd=str(repo),
        canonical_path="tui.md",
        resolved_path=str(repo / _NOTE),
        agent_name="alpha",
        agent_source="SASE_AGENT_NAME",
        artifacts_dir=None,
        reason="needed it",
        byte_count=4,
        frontmatter_stripped=False,
        selectors=("tui.md",),
        blob_oid=oid,
    )
    monkeypatch.setattr(
        "sase.ace.tui.widgets.prompt_panel._agent_display_async"
        ".build_detail_header_summary",
        lambda _agent, *, lanes: DetailHeaderSummary(
            memory_reads=(MemoryReadDisplayEvent(event=read),), ready_lanes=lanes
        ),
    )
    app = SimpleNamespace()
    panel = SimpleNamespace(app=app)
    panel._memory_history = lambda: AgentDisplayWorkerMixin._memory_history(
        panel  # type: ignore[arg-type]
    )
    agent = SimpleNamespace(workspace_dir=None, get_artifacts_dir=lambda: None)

    def refresh() -> str:
        summary = AgentDisplayWorkerMixin._build_detail_header_summary(
            panel,  # type: ignore[arg-type]
            agent,  # type: ignore[arg-type]
            lanes=frozenset({"memory"}),
            publish=lambda _summary: None,
        )
        assert isinstance(summary, DetailHeaderSummary)
        return summary.memory_version_chips["read"].text

    assert refresh() == "≡ now"
    git_starts()
    assert refresh() == "≡ now"
    assert git_starts() == 0
    assert isinstance(ace_memory_history(app), AceMemoryHistory)
