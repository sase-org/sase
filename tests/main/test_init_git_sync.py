"""Real-git integration tests for ``sase init`` pre-check rebase/pull sync."""

from __future__ import annotations

from io import StringIO
from pathlib import Path

import pytest

from sase.main import _init_git_sync, init_onboarding
from sase.main._init_git_sync import _GitSyncResult, sync_init_repos
from sase.main.init_memory_handler import plan_init_memory, run_init_memory
from sase.main.init_onboarding import run_init_onboarding, run_init_onboarding_all
from sase.main.init_project_scope import InitProjectInventory
from sase.main.init_registry import InitCommandSpec
from tests.main._init_git_sync_helpers import (
    batch_target,
    git,
    init_args,
    install_dummy_chezmoi,
    memory_init_args,
    memory_spec,
    patch_env_paths,
    setup_bare_and_clones,
)
from tests.main.init_memory_handler_helpers import short_note, write
from tests.main.init_onboarding_helpers import _reject_prompt


def test_real_git_bare_init_and_memory_init_pull_remote_drift(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    patch_env_paths(monkeypatch, tmp_path)
    _bare, clone_a, clone_b = setup_bare_and_clones(tmp_path)

    # Clone A generates and pushes initial memory files; Clone B syncs baseline.
    monkeypatch.chdir(clone_a)
    assert run_init_memory(memory_init_args()) == 0
    git(clone_b, "pull", "-q", "--rebase")

    # Clone A updates memory and pushes; Clone B stays behind.
    write(
        clone_a / "sase" / "memory" / "guide.md",
        short_note("# Guide\n\nRemote core guide.\n"),
    )
    assert run_init_memory(memory_init_args(message="add guide")) == 0
    head_after_guide = git(clone_a, "rev-parse", "HEAD")

    monkeypatch.chdir(clone_b)
    capsys.readouterr()
    assert (
        run_init_onboarding(
            init_args(yes=True),
            specs=(memory_spec(),),
            stdin=StringIO(),
            input_func=_reject_prompt,
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "No init subcommands need to run." in out
    assert git(clone_b, "rev-parse", "HEAD") == head_after_guide
    assert git(clone_b, "status", "--porcelain") == ""

    # Clone A pushes a second update; direct `sase memory init` pulls first too.
    monkeypatch.chdir(clone_a)
    write(
        clone_a / "sase" / "memory" / "guide.md",
        short_note("# Guide\n\nUpdated remote core guide.\n"),
    )
    assert run_init_memory(memory_init_args(message="update guide")) == 0
    head_after_update = git(clone_a, "rev-parse", "HEAD")

    monkeypatch.chdir(clone_b)
    assert run_init_memory(memory_init_args()) == 0
    assert git(clone_b, "rev-parse", "HEAD") == head_after_update
    assert "Updated remote core guide." in (clone_b / "AGENTS.md").read_text(
        encoding="utf-8"
    )


def test_real_git_bare_init_pulls_unrendered_remote_note_then_regenerates(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_env_paths(monkeypatch, tmp_path)
    _bare, clone_a, clone_b = setup_bare_and_clones(tmp_path)

    monkeypatch.chdir(clone_a)
    assert run_init_memory(memory_init_args()) == 0
    git(clone_b, "pull", "-q", "--rebase")

    # Clone A pushes a new core note without regenerating AGENTS.md.
    write(
        clone_a / "sase" / "memory" / "remote_only.md",
        short_note("# Remote Rule\n\nAlways verify before landing.\n"),
    )
    git(clone_a, "add", "sase/memory/remote_only.md")
    git(clone_a, "commit", "-q", "-m", "add remote note")
    git(clone_a, "push", "-q")

    monkeypatch.chdir(clone_b)
    assert (
        run_init_onboarding(
            init_args(yes=True),
            specs=(memory_spec(),),
            stdin=StringIO(),
            input_func=_reject_prompt,
        )
        == 0
    )
    agents_text = (clone_b / "AGENTS.md").read_text(encoding="utf-8")
    assert "Always verify before landing." in agents_text
    assert (clone_b / "CLAUDE.md").read_text(encoding="utf-8") == agents_text

    # Clone B pushed the regenerated projection back to bare remote.
    git(clone_a, "pull", "-q", "--rebase")
    assert "Always verify before landing." in (clone_a / "AGENTS.md").read_text(
        encoding="utf-8"
    )


def test_real_git_autostash_preserves_local_edit_across_rebase_pull(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_env_paths(monkeypatch, tmp_path)
    _bare, clone_a, clone_b = setup_bare_and_clones(tmp_path)

    monkeypatch.chdir(clone_a)
    assert run_init_memory(memory_init_args()) == 0
    git(clone_b, "pull", "-q", "--rebase")

    # Clone A pushes a non-conflicting remote note.
    write(
        clone_a / "sase" / "memory" / "remote_rule.md",
        short_note("# Remote\n\nFrom clone A.\n"),
    )
    assert run_init_memory(memory_init_args(message="add remote rule")) == 0

    # Clone B has an uncommitted local note edit when running memory init.
    write(
        clone_b / "sase" / "memory" / "local_rule.md",
        short_note("# Local\n\nFrom clone B.\n"),
    )
    monkeypatch.chdir(clone_b)
    assert run_init_memory(memory_init_args(message="add local rule")) == 0

    agents_text = (clone_b / "AGENTS.md").read_text(encoding="utf-8")
    assert "From clone A." in agents_text
    assert "From clone B." in agents_text
    assert git(clone_b, "status", "--porcelain") == ""
    assert git(clone_b, "log", "-1", "--format=%s") == "docs(memory): add local rule"


def test_real_git_conflicting_pull_fails_closed_before_planning_or_writes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    patch_env_paths(monkeypatch, tmp_path)
    _bare, clone_a, clone_b = setup_bare_and_clones(tmp_path)

    write(clone_a / "sase" / "memory" / "shared.md", "baseline\n")
    git(clone_a, "add", "sase/memory/shared.md")
    git(clone_a, "commit", "-q", "-m", "add shared")
    git(clone_a, "push", "-q")
    git(clone_b, "pull", "-q", "--rebase")

    write(clone_a / "sase" / "memory" / "shared.md", "from A\n")
    git(clone_a, "add", "sase/memory/shared.md")
    git(clone_a, "commit", "-q", "-m", "update shared from A")
    git(clone_a, "push", "-q")

    write(clone_b / "sase" / "memory" / "shared.md", "from B\n")
    git(clone_b, "add", "sase/memory/shared.md")
    git(clone_b, "commit", "-q", "-m", "update shared from B")

    planned: list[str] = []
    failing_spec = InitCommandSpec(
        name="memory",
        label="Memory",
        plan=lambda _args: planned.append("called") or plan_init_memory(_args),
        run=run_init_memory,
    )
    monkeypatch.chdir(clone_b)
    exit_code = run_init_onboarding(
        init_args(yes=True, enable_project_memory=True),
        specs=(failing_spec,),
        stdin=StringIO(),
        input_func=_reject_prompt,
    )

    assert exit_code == 1
    assert planned == []
    assert "pull failed" in capsys.readouterr().out
    git(clone_b, "rebase", "--abort")

    assert run_init_memory(memory_init_args()) == 1
    assert "pull failed" in capsys.readouterr().err
    git(clone_b, "rebase", "--abort")


def test_real_git_batch_all_isolates_broken_project_from_healthy_project(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    patch_env_paths(monkeypatch, tmp_path)
    _bare_a, alpha_remote_writer, alpha_ws = setup_bare_and_clones(
        tmp_path, name="alpha"
    )
    _bare_b, beta_remote_writer, beta_ws = setup_bare_and_clones(tmp_path, name="beta")

    write(
        alpha_remote_writer / "sase" / "memory" / "alpha_note.md",
        short_note("# Alpha\n\nRemote alpha.\n"),
    )
    git(alpha_remote_writer, "add", "sase/memory/alpha_note.md")
    git(alpha_remote_writer, "commit", "-q", "-m", "alpha remote")
    git(alpha_remote_writer, "push", "-q")

    write(beta_remote_writer / "sase" / "sase.yml", "is_sase_managed: true\n# A\n")
    git(beta_remote_writer, "add", "sase/sase.yml")
    git(beta_remote_writer, "commit", "-q", "-m", "beta remote conflict")
    git(beta_remote_writer, "push", "-q")
    write(beta_ws / "sase" / "sase.yml", "is_sase_managed: true\n# B\n")
    git(beta_ws, "add", "sase/sase.yml")
    git(beta_ws, "commit", "-q", "-m", "beta local conflict")

    original = tmp_path / "outside"
    original.mkdir()
    monkeypatch.chdir(original)
    monkeypatch.setattr(
        init_onboarding,
        "resolve_init_project_inventory",
        lambda: InitProjectInventory(
            (
                batch_target(tmp_path, "beta", beta_ws),
                batch_target(tmp_path, "alpha", alpha_ws),
            )
        ),
    )

    exit_code = run_init_onboarding_all(
        init_args(yes=True, all_projects=True),
        specs=(memory_spec(),),
        stdin=StringIO(),
        input_func=_reject_prompt,
    )

    assert exit_code == 1
    out = capsys.readouterr().out
    assert "pull failed" in out
    assert "2 checked, 1 initialized, 1 failed" in out
    assert "Remote alpha." in (alpha_ws / "AGENTS.md").read_text(encoding="utf-8")
    git(beta_ws, "rebase", "--abort")


def test_real_git_chezmoi_all_syncs_once_before_project_loop(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _bare_cm, chezmoi_a, chezmoi_b = setup_bare_and_clones(
        tmp_path, name="chezmoi", sase_yml="use_chezmoi: true\n"
    )
    chezmoi_home_a = chezmoi_a / "home"
    chezmoi_home_b = chezmoi_b / "home"
    (chezmoi_home_a / "dot_config" / "sase").mkdir(parents=True)
    write(
        chezmoi_home_a / "dot_config" / "sase" / "sase.yml",
        'use_chezmoi: true\nmemory:\n  h1_title: "Home Instructions"\n',
    )
    git(chezmoi_a, "add", "home/dot_config/sase/sase.yml")
    git(chezmoi_a, "commit", "-q", "-m", "chezmoi config")
    git(chezmoi_a, "push", "-q")

    install_dummy_chezmoi(tmp_path, monkeypatch)
    outside = tmp_path / "outside"
    outside.mkdir()

    # Initialize baseline tracked chezmoi files from chezmoi_a, then clone-sync b.
    patch_env_paths(
        monkeypatch, tmp_path, use_chezmoi=True, chezmoi_home=chezmoi_home_a
    )
    monkeypatch.chdir(outside)
    assert run_init_memory(memory_init_args(no_commit=True)) == 0
    git(chezmoi_a, "push", "-q")
    git(chezmoi_b, "pull", "-q", "--rebase")

    # Push a new home note from chezmoi_a; chezmoi_b is behind.
    write(
        chezmoi_home_a / "sase" / "memory" / "home_note.md",
        short_note("# Home\n\nRemote home note.\n"),
    )
    git(chezmoi_a, "add", "home/sase/memory/home_note.md")
    git(chezmoi_a, "commit", "-q", "-m", "add home note")
    git(chezmoi_a, "push", "-q")

    patch_env_paths(
        monkeypatch, tmp_path, use_chezmoi=True, chezmoi_home=chezmoi_home_b
    )
    _bare_p1, _p1_a, p1_b = setup_bare_and_clones(tmp_path, name="p1")
    _bare_p2, _p2_a, p2_b = setup_bare_and_clones(tmp_path, name="p2")

    monkeypatch.chdir(outside)
    monkeypatch.setattr(
        init_onboarding,
        "resolve_init_project_inventory",
        lambda: InitProjectInventory(
            (batch_target(tmp_path, "p1", p1_b), batch_target(tmp_path, "p2", p2_b))
        ),
    )

    real_pull = _init_git_sync._rebase_pull_repo
    pull_calls: list[tuple[Path, str]] = []

    def spy_pull(repo_path: Path, *, command_label: str) -> _GitSyncResult:
        pull_calls.append((repo_path.resolve(strict=False), command_label))
        return real_pull(repo_path, command_label=command_label)

    monkeypatch.setattr(_init_git_sync, "_rebase_pull_repo", spy_pull)

    exit_code = run_init_onboarding_all(
        init_args(yes=True, all_projects=True),
        specs=(memory_spec(),),
        stdin=StringIO(),
        input_func=_reject_prompt,
    )

    assert exit_code == 0
    assert pull_calls == [
        (chezmoi_b.resolve(strict=False), "init --all"),
        (p1_b.resolve(strict=False), "init"),
        (p2_b.resolve(strict=False), "init"),
    ]
    assert "Remote home note." in (chezmoi_home_b / "AGENTS.md").read_text(
        encoding="utf-8"
    )


def test_cwd_inside_chezmoi_repo_pulls_chezmoi_only_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _bare, chezmoi_a, chezmoi_b = setup_bare_and_clones(
        tmp_path, name="chezmoi", sase_yml="use_chezmoi: true\n"
    )
    chezmoi_home_b = chezmoi_b / "home"
    chezmoi_home_b.mkdir()
    patch_env_paths(
        monkeypatch, tmp_path, use_chezmoi=True, chezmoi_home=chezmoi_home_b
    )
    (chezmoi_a / "home").mkdir()
    write(chezmoi_a / "home" / "README.md", "hi\n")
    git(chezmoi_a, "add", "home/README.md")
    git(chezmoi_a, "commit", "-q", "-m", "readme")
    git(chezmoi_a, "push", "-q")

    real_pull = _init_git_sync._rebase_pull_repo
    pull_calls: list[Path] = []

    def spy_pull(repo_path: Path, *, command_label: str) -> _GitSyncResult:
        pull_calls.append(repo_path.resolve(strict=False))
        return real_pull(repo_path, command_label=command_label)

    monkeypatch.setattr(_init_git_sync, "_rebase_pull_repo", spy_pull)
    monkeypatch.chdir(chezmoi_home_b)

    results = sync_init_repos(
        init_args(),
        command_label="init",
        include_project=True,
        include_chezmoi=True,
    )

    assert len(results) == 1
    assert results[0].status == "synced"
    assert pull_calls == [chezmoi_home_b.resolve(strict=False)]


def test_real_git_opt_in_pulls_before_mutating_sase_yml(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_env_paths(monkeypatch, tmp_path)
    _bare, clone_a, clone_b = setup_bare_and_clones(
        tmp_path,
        sase_yml="# remote comment\ncustom_key: value\n",
    )

    # Clone A adds another line to sase/sase.yml while Clone B is still behind.
    write(
        clone_a / "sase" / "sase.yml",
        "# remote comment\ncustom_key: value\nremote_key: from_a\n",
    )
    git(clone_a, "add", "sase/sase.yml")
    git(clone_a, "commit", "-q", "-m", "update sase.yml")
    git(clone_a, "push", "-q")

    monkeypatch.chdir(clone_b)
    exit_code = run_init_onboarding(
        init_args(yes=True, enable_project_memory=True),
        specs=(memory_spec(),),
        stdin=StringIO(),
        input_func=_reject_prompt,
    )

    assert exit_code == 0
    sase_yml = (clone_b / "sase" / "sase.yml").read_text(encoding="utf-8")
    assert "remote_key: from_a" in sase_yml
    assert "is_sase_managed: true" in sase_yml
    assert git(clone_b, "status", "--porcelain") == ""
