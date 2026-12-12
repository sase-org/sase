"""A pytest process must never touch the account's real completion state."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import pytest

from sase.completion.install import install_completion
from sase.completion.install_models import ExpectedCompletion
from sase.completion.install_stamp import (
    InstallStamp,
    OWNER_CHEZMOI,
    REPRESENTATION_LOADER,
    write_stamp,
)
from sase.completion.runtime_cache import ensure_cached_grammar
from sase.core.paths import sase_subdir


def _expected(shells: Sequence[str]) -> dict[str, ExpectedCompletion]:
    return {shell: ExpectedCompletion(f"# {shell}\n", "digest") for shell in shells}


def _treat_as_account(monkeypatch: pytest.MonkeyPatch, account: Path) -> None:
    """Make *account* the OS account home the write guard protects."""
    monkeypatch.setattr("sase.core.state_write_guard._account_home", lambda: account)


@pytest.fixture
def account(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A stand-in account whose ``.sase`` is the active, unisolated state root."""
    home = tmp_path / "account"
    monkeypatch.setenv("SASE_HOME", str(home / ".sase"))
    return home


def _chezmoi_stamp(loader: Path) -> InstallStamp:
    return InstallStamp(
        shell="bash",
        version="0.16.0",
        digest="digest",
        target=str(loader),
        timestamp="2026-12-12T07:05:28Z",
        owner=OWNER_CHEZMOI,
        representation=REPRESENTATION_LOADER,
    )


def test_unisolated_install_refuses_before_touching_the_live_loader(
    tmp_path: Path, account: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loader = account / "completions" / "sase"
    loader.parent.mkdir(parents=True)
    loader.write_text("# live loader\n", encoding="utf-8")
    stamp_path = write_stamp(_chezmoi_stamp(loader))
    stamp_before = stamp_path.read_bytes()
    _treat_as_account(monkeypatch, account)
    new_target = tmp_path / "elsewhere"

    with pytest.raises(RuntimeError, match="completion install.*Set SASE_HOME"):
        install_completion(
            requested="bash",
            target=new_target,
            home=tmp_path,
            parent=None,
            force=True,
            emit_fn=lambda _shell: pytest.fail("guard must precede emission"),
        )

    assert loader.read_bytes() == b"# live loader\n"
    assert stamp_path.read_bytes() == stamp_before
    assert not new_target.exists()


def test_unisolated_stamp_write_is_refused(
    tmp_path: Path, account: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _treat_as_account(monkeypatch, account)

    with pytest.raises(RuntimeError, match="completion install.*Set SASE_HOME"):
        write_stamp(_chezmoi_stamp(tmp_path / "sase"))

    assert not account.exists()


def test_unisolated_grammar_generation_is_refused(
    account: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _treat_as_account(monkeypatch, account)

    with pytest.raises(RuntimeError, match="grammar cache.*Set SASE_HOME"):
        ensure_cached_grammar(
            "bash",
            expected_fn=lambda _shells: pytest.fail("guard must precede generation"),
        )

    assert not account.exists()


def test_unisolated_grammar_guard_leaves_the_live_cache_and_warm_path_alone(
    account: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    grammar = ensure_cached_grammar("bash", expected_fn=_expected)
    root = sase_subdir("completion") / "grammar"
    before = {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}
    _treat_as_account(monkeypatch, account)

    assert ensure_cached_grammar("bash") == grammar
    with pytest.raises(RuntimeError, match="grammar cache.*Set SASE_HOME"):
        ensure_cached_grammar("bash", force=True, expected_fn=_expected)

    after = {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}
    assert after == before
