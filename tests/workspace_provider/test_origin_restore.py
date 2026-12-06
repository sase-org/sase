"""Origin-restore: missing origin is re-added from the primary's URL."""

from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from sase.workspace_provider._utils_git import (
    is_origin_missing,
    origin_read_error,
)
from sase.workspace_provider._utils_origin import (
    heal_clone_origin_if_needed,
    reconcile_managed_checkout_origin,
)
from sase.workspace_provider.utils import (
    ensure_git_clone_at,
    non_interactive_git_env,
)


def _run_git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
        env=non_interactive_git_env(),
        stdin=subprocess.DEVNULL,
    )
    return result.stdout.strip()


def _make_primary(tmp_path: Path) -> tuple[Path, Path]:
    bare = tmp_path / "remote.git"
    primary = tmp_path / "primary"
    _run_git(tmp_path, "init", "--bare", str(bare))
    _run_git(tmp_path, "init", str(primary))
    _run_git(primary, "config", "user.email", "test@example.com")
    _run_git(primary, "config", "user.name", "Test User")
    (primary / "README.md").write_text("initial\n", encoding="utf-8")
    _run_git(primary, "add", "README.md")
    _run_git(primary, "commit", "-m", "initial")
    _run_git(primary, "branch", "-M", "main")
    _run_git(primary, "remote", "add", "origin", str(bare))
    _run_git(primary, "push", "-u", "origin", "main")
    return primary, bare


def test_missing_origin_is_restored_and_local_commit_survives(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    primary, bare = _make_primary(tmp_path)
    target = tmp_path / "primary_2"
    _run_git(tmp_path, "clone", str(primary), str(target))
    _run_git(target, "config", "user.email", "test@example.com")
    _run_git(target, "config", "user.name", "Test User")
    # Remove origin entirely, keep a local-only commit on main.
    _run_git(target, "remote", "remove", "origin")
    (target / "local.txt").write_text("local-only\n", encoding="utf-8")
    _run_git(target, "add", "local.txt")
    _run_git(target, "commit", "-m", "local-only commit")
    local_head = _run_git(target, "rev-parse", "HEAD")

    assert is_origin_missing(str(target))

    result = ensure_git_clone_at(
        str(primary),
        2,
        str(target),
        assume_managed_checkout=True,
    )

    assert result == str(target)
    assert _run_git(target, "remote", "get-url", "origin") == str(bare)
    # Local-only commit is still reachable from main.
    assert _run_git(target, "rev-parse", "HEAD") == local_head
    assert local_head in _run_git(target, "rev-list", "main")
    captured = capsys.readouterr()
    assert "Restored missing origin for managed checkout" in captured.err


def test_heal_clone_origin_adds_missing_origin(tmp_path: Path) -> None:
    primary, bare = _make_primary(tmp_path)
    target = tmp_path / "clone"
    _run_git(tmp_path, "clone", str(primary), str(target))
    _run_git(target, "remote", "remove", "origin")

    heal_clone_origin_if_needed(
        primary_workspace_dir=str(primary),
        target_checkout_dir=str(target),
    )

    assert _run_git(target, "remote", "get-url", "origin") == str(bare)


def test_origin_read_error_names_primary_only_for_primary() -> None:
    primary_result = MagicMock(returncode=1, stdout="", stderr="boom")
    managed_result = MagicMock(returncode=1, stdout="", stderr="boom")

    primary_message = origin_read_error(
        "/work/primary", primary_result, is_primary=True
    )
    managed_message = origin_read_error("/work/ws_2", managed_result)

    assert "primary workspace" in primary_message.lower()
    assert "primary workspace" not in managed_message.lower()
    assert "/work/ws_2" in managed_message


def test_is_origin_missing_false_when_config_succeeds(tmp_path: Path) -> None:
    primary, _ = _make_primary(tmp_path)
    assert not is_origin_missing(str(primary))


def test_unreadable_origin_without_missing_evidence_still_fails(
    tmp_path: Path,
) -> None:
    primary, _ = _make_primary(tmp_path)
    checkout = tmp_path / "checkout"
    _run_git(tmp_path, "clone", str(primary), str(checkout))

    with (
        patch(
            "sase.workspace_provider._utils_origin._run_git_remote_get_url"
        ) as mock_get_url,
        patch(
            "sase.workspace_provider._utils_origin._is_origin_missing",
            return_value=False,
        ),
    ):
        primary_ok = MagicMock(returncode=0, stdout="git@github.com:u/r.git\n")
        checkout_fail = MagicMock(returncode=128, stdout="", stderr="locked")
        mock_get_url.side_effect = [primary_ok, checkout_fail]

        with pytest.raises(RuntimeError, match="could not be read"):
            reconcile_managed_checkout_origin(
                str(checkout),
                primary_workspace_dir=str(primary),
                assume_managed_checkout=True,
            )
