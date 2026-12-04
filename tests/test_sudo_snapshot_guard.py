"""Ownership- and directory-aware executable guard for sudo requests."""

from __future__ import annotations

import os
import shutil
import stat
from pathlib import Path

import pytest

from sase.sudo.snapshot import (
    _resolve_executable,
    _UnresolvableExecutable,
    snapshot_executable,
)

_AGENT_UID = 1000
_ROOT_UID = 0


class _FakeStat:
    def __init__(self, uid: int, mode: int) -> None:
        self.st_uid = uid
        self.st_mode = mode


def _make_fake(
    *,
    entries: dict[str, tuple[int, int]],
    symlinks: dict[str, tuple[int, str]] | None = None,
    writable: set[str] | None = None,
):
    links = symlinks or {}
    writable_paths = writable or set()

    def fake_lstat(path: str):
        if path in links:
            uid, _target = links[path]
            return _FakeStat(uid, stat.S_IFLNK | 0o777)
        if path in entries:
            uid, mode = entries[path]
            return _FakeStat(uid, mode)
        raise FileNotFoundError(path)

    def fake_access(path: str, mode: int) -> bool:
        del mode
        return path in writable_paths

    def fake_readlink(path: str) -> str:
        if path in links:
            return links[path][1]
        raise OSError(f"not a link: {path}")

    return fake_lstat, fake_access, fake_readlink


def _executable_mutability_problem(path: str, **seams) -> str | None:
    _resolved, problem = _resolve_executable(path, **seams)
    return problem


def _dir(uid: int, mode: int = 0o755) -> tuple[int, int]:
    return (uid, stat.S_IFDIR | mode)


def _file(uid: int, mode: int = 0o755) -> tuple[int, int]:
    return (uid, stat.S_IFREG | mode)


def test_root_owned_file_in_sticky_world_writable_dir_is_accepted() -> None:
    lstat, access, readlink = _make_fake(
        entries={
            "/": _dir(_ROOT_UID),
            "/tmp": _dir(_ROOT_UID, 0o1777),
            "/tmp/tool": _file(_ROOT_UID),
        },
        writable={"/tmp"},
    )
    assert (
        _executable_mutability_problem(
            "/tmp/tool", uid=_AGENT_UID, lstat=lstat, access=access, readlink=readlink
        )
        is None
    )


def test_user_owned_file_in_sticky_dir_is_rejected() -> None:
    lstat, access, readlink = _make_fake(
        entries={
            "/": _dir(_ROOT_UID),
            "/tmp": _dir(_ROOT_UID, 0o1777),
            "/tmp/tool": _file(_AGENT_UID, 0o555),
        },
        writable={"/tmp"},
    )
    problem = _executable_mutability_problem(
        "/tmp/tool", uid=_AGENT_UID, lstat=lstat, access=access, readlink=readlink
    )
    assert problem is not None
    assert "/tmp" in problem


def test_root_owned_file_in_group_writable_non_sticky_dir_is_rejected() -> None:
    lstat, access, readlink = _make_fake(
        entries={
            "/": _dir(_ROOT_UID),
            "/Applications": _dir(_ROOT_UID, 0o775),
            "/Applications/tool": _file(_ROOT_UID),
        },
        writable={"/Applications"},
    )
    problem = _executable_mutability_problem(
        "/Applications/tool",
        uid=_AGENT_UID,
        lstat=lstat,
        access=access,
        readlink=readlink,
    )
    assert problem is not None
    assert "/Applications" in problem


def test_intermediate_symlink_hop_in_writable_dir_is_rejected() -> None:
    lstat, access, readlink = _make_fake(
        entries={
            "/": _dir(_ROOT_UID),
            "/work": _dir(_ROOT_UID),
            "/work/tmp": _dir(_AGENT_UID),
            "/bin": _dir(_ROOT_UID),
            "/bin/true": _file(_ROOT_UID),
        },
        symlinks={"/work/tmp/link": (_AGENT_UID, "/bin/true")},
        writable={"/work/tmp"},
    )
    problem = _executable_mutability_problem(
        "/work/tmp/link", uid=_AGENT_UID, lstat=lstat, access=access, readlink=readlink
    )
    assert problem is not None
    assert "/work/tmp" in problem


def test_symlink_loop_is_snapshot_error() -> None:
    lstat, access, readlink = _make_fake(
        entries={
            "/": _dir(_ROOT_UID),
        },
        symlinks={"/a": (_ROOT_UID, "/b"), "/b": (_ROOT_UID, "/a")},
    )
    with pytest.raises(_UnresolvableExecutable):
        _executable_mutability_problem(
            "/a", uid=_AGENT_UID, lstat=lstat, access=access, readlink=readlink
        )


def test_more_than_40_hops_is_snapshot_error() -> None:
    links = {f"/l{i}": (_ROOT_UID, f"/l{i + 1}") for i in range(45)}
    links["/l45"] = (_ROOT_UID, "/bin/true")
    lstat, access, readlink = _make_fake(
        entries={
            "/": _dir(_ROOT_UID),
            "/bin": _dir(_ROOT_UID),
            "/bin/true": _file(_ROOT_UID),
        },
        symlinks=links,
    )
    with pytest.raises(_UnresolvableExecutable):
        _executable_mutability_problem(
            "/l0", uid=_AGENT_UID, lstat=lstat, access=access, readlink=readlink
        )


def test_owned_0555_temp_file_is_rejected_with_ownership_message(
    tmp_path: Path,
) -> None:
    target = tmp_path / "owned-tool"
    target.write_bytes(b"#!/bin/sh\n")
    target.chmod(0o555)
    result = snapshot_executable(str(target))
    assert result.error_code == "agent_writable_executable"
    assert result.sha256 is None
    assert result.message is not None
    assert "owned" in result.message.lower()


def test_symlink_in_owned_temp_dir_to_system_binary_is_rejected(
    tmp_path: Path,
) -> None:
    executable = shutil.which("true")
    assert executable is not None
    link = tmp_path / "link-to-true"
    link.symlink_to(executable)
    result = snapshot_executable(str(link))
    assert result.error_code == "agent_writable_executable"
    assert result.sha256 is None


def test_real_system_binary_is_still_accepted() -> None:
    if os.geteuid() == 0:
        pytest.skip("root can write everything, so the guard cannot accept")
    executable = shutil.which("true")
    assert executable is not None
    result = snapshot_executable(executable)
    assert result.error_code is None
    assert result.sha256 is not None


def test_dotdot_after_symlink_resolves_against_link_target() -> None:
    # /opt/app/current -> /srv/release, so /opt/app/current/../tool is
    # /srv/tool for the kernel, not the textual /opt/app/tool.
    lstat, access, readlink = _make_fake(
        entries={
            "/": _dir(_ROOT_UID),
            "/opt": _dir(_ROOT_UID),
            "/opt/app": _dir(_ROOT_UID),
            "/opt/app/tool": _file(_ROOT_UID),
            "/srv": _dir(_AGENT_UID),
            "/srv/release": _dir(_ROOT_UID),
            "/srv/tool": _file(_ROOT_UID),
        },
        symlinks={"/opt/app/current": (_ROOT_UID, "/srv/release")},
    )
    resolved, problem = _resolve_executable(
        "/opt/app/current/../tool",
        uid=_AGENT_UID,
        lstat=lstat,
        access=access,
        readlink=readlink,
    )
    assert problem is not None
    assert "directory /srv " in problem
    assert resolved == "/srv/release"


def test_relative_symlink_to_root_owned_file_is_accepted() -> None:
    lstat, access, readlink = _make_fake(
        entries={
            "/": _dir(_ROOT_UID),
            "/usr": _dir(_ROOT_UID),
            "/usr/bin": _dir(_ROOT_UID),
            "/usr/bin/tool": _file(_ROOT_UID),
            "/usr/sbin": _dir(_ROOT_UID),
        },
        symlinks={"/usr/sbin/tool": (_ROOT_UID, "../bin/tool")},
    )
    assert _resolve_executable(
        "/usr/sbin/tool",
        uid=_AGENT_UID,
        lstat=lstat,
        access=access,
        readlink=readlink,
    ) == ("/usr/bin/tool", None)


def test_writable_root_directory_is_rejected() -> None:
    lstat, access, readlink = _make_fake(
        entries={
            "/": _dir(_ROOT_UID, 0o777),
            "/tool": _file(_ROOT_UID),
        },
        writable={"/"},
    )
    problem = _executable_mutability_problem(
        "/tool", uid=_AGENT_UID, lstat=lstat, access=access, readlink=readlink
    )
    assert problem is not None
    assert "directory / " in problem
