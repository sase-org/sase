"""Tests for the symlink-resolving path containment helper."""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.core.paths import is_under


def test_root_contains_itself(tmp_path: Path) -> None:
    assert is_under(tmp_path, tmp_path)


def test_missing_child_is_under_its_root(tmp_path: Path) -> None:
    assert is_under(tmp_path / "missing" / "child", tmp_path)


def test_parent_is_not_under_its_child(tmp_path: Path) -> None:
    assert not is_under(tmp_path, tmp_path / "child")


def test_sibling_sharing_a_prefix_is_outside(tmp_path: Path) -> None:
    assert not is_under(tmp_path / "bc", tmp_path / "b")


def test_path_through_a_symlinked_parent_is_inside(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)

    assert is_under(link / "file.txt", real)
    assert is_under(real / "file.txt", link)


def test_symlink_escaping_the_root_is_outside(tmp_path: Path) -> None:
    root = tmp_path / "root"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    escape = root / "escape"
    escape.symlink_to(outside, target_is_directory=True)

    assert (escape / "file.txt").is_relative_to(root)
    assert not is_under(escape / "file.txt", root)


def test_parent_segments_are_resolved(tmp_path: Path) -> None:
    root = tmp_path / "root"

    assert is_under(root / "a" / ".." / "b", root)
    assert not is_under(root / ".." / "elsewhere", root)


def test_home_is_expanded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))

    assert is_under(Path("~/notes"), tmp_path)
    assert is_under(tmp_path / "notes", Path("~"))


@pytest.mark.parametrize(
    "unresolvable",
    [
        pytest.param(Path("/a\0b"), id="nul-byte"),
        pytest.param(Path("~sase-no-such-user/x"), id="unknown-user"),
    ],
)
def test_unresolvable_path_is_outside(tmp_path: Path, unresolvable: Path) -> None:
    assert not is_under(unresolvable, tmp_path)
    assert not is_under(tmp_path, unresolvable)


@pytest.mark.parametrize("error", [OSError, RuntimeError, ValueError])
def test_resolve_failure_is_outside(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error: type[Exception],
) -> None:
    """``resolve`` raises ``RuntimeError`` on a symlink loop before Python 3.13."""

    def fail(self: Path, strict: bool = False) -> Path:
        raise error("cannot resolve")

    monkeypatch.setattr(Path, "resolve", fail)

    assert not is_under(tmp_path, tmp_path)
