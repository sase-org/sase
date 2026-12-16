"""Freshness rule for the sase-core checkout a dev venv builds from.

Every case uses real temporary git repos: a bare "remote" whose ``master``
gains the pinned commit, plus clones that are fresh, behind, dirty, or absent.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from importlib.machinery import SourceFileLoader
from pathlib import Path
from types import ModuleType

import pytest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tools" / "ensure_sase_core_checkout"


def _load_tool() -> ModuleType:
    loader = SourceFileLoader("ensure_sase_core_checkout_tool", str(SCRIPT))
    spec = importlib.util.spec_from_file_location(
        "ensure_sase_core_checkout_tool", SCRIPT, loader=loader
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def tool() -> ModuleType:
    return _load_tool()


def _git(cwd: Path, *args: str) -> str:
    completed = subprocess.run(
        [
            "git",
            "-c",
            "user.name=sase-test",
            "-c",
            "user.email=sase-test@example.com",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout.strip()


@dataclass(frozen=True)
class CoreRemote:
    """A bare sase-core remote that starts at ``base`` and can gain ``pin``."""

    bare: Path
    work: Path
    base: str
    pin: str

    def publish_pin(self) -> None:
        _git(self.work, "push", "--quiet", "origin", "master")

    def clone(self, dest: Path) -> Path:
        _git(dest.parent, "clone", "--quiet", str(self.bare), str(dest))
        return dest


def _core_remote(tmp_path: Path) -> CoreRemote:
    """Return a remote at a base commit, with the pin commit ready to push."""
    bare = tmp_path / "remote" / "sase-core.git"
    bare.parent.mkdir(parents=True)
    _git(bare.parent, "init", "--quiet", "--bare", "-b", "master", str(bare))
    work = tmp_path / "remote" / "work"
    work.mkdir()
    _git(work, "init", "--quiet", "-b", "master")
    (work / "Cargo.toml").write_text(
        '[workspace]\n[workspace.package]\nversion = "0.1.0"\n', encoding="utf-8"
    )
    _git(work, "add", "-A")
    _git(work, "commit", "--quiet", "-m", "core manifest")
    base = _git(work, "rev-parse", "HEAD")
    _git(work, "remote", "add", "origin", str(bare))
    _git(work, "push", "--quiet", "-u", "origin", "master")
    (work / "binding.rs").write_text("// newer binding\n", encoding="utf-8")
    _git(work, "add", "-A")
    _git(work, "commit", "--quiet", "-m", "add binding")
    pin = _git(work, "rev-parse", "HEAD")
    return CoreRemote(bare=bare, work=work, base=base, pin=pin)


def _sase_checkout(tmp_path: Path, pin: str) -> Path:
    checkout = tmp_path / "host" / "sase"
    checkout.mkdir(parents=True)
    (checkout / "sase-core-revision.txt").write_text(f"{pin}\n", encoding="utf-8")
    return checkout


def _env(tmp_path: Path, **extra: str) -> dict[str, str]:
    """Hermetic env: no user gitconfig, no inherited SASE_* core settings."""
    env = {
        "HOME": str(tmp_path / "home"),
        "PATH": os.environ.get("PATH", ""),
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    env.update(extra)
    return env


def _resolve(
    tool: ModuleType,
    checkout: Path,
    sase_core_dir: Path,
    env: Mapping[str, str],
    *,
    open_dir: Path | None = None,
    candidates: tuple[Path, ...] = (),
    strict: bool = False,
    require_cargo: bool = False,
) -> tuple[int, str]:
    code, path = tool.resolve(
        checkout_root=checkout,
        sase_core_dir=str(sase_core_dir),
        open_dir=str(open_dir) if open_dir is not None else None,
        candidates=[str(candidate) for candidate in candidates],
        strict=strict,
        require_cargo=require_cargo,
        label="setup",
        env=env,
    )
    return code, path


def _head(repo: Path) -> str:
    return _git(repo, "rev-parse", "HEAD")


def _make_dirty(repo: Path) -> None:
    (repo / "Cargo.toml").write_text("# local edit\n", encoding="utf-8")


def test_checkout_containing_the_pin_is_printed_unchanged(
    tool: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    remote = _core_remote(tmp_path)
    remote.publish_pin()
    core = remote.clone(tmp_path / "sase-core")
    checkout = _sase_checkout(tmp_path, remote.pin)

    assert _resolve(tool, checkout, core, _env(tmp_path)) == (0, str(core))
    assert capsys.readouterr().err == ""


def test_checkout_strictly_behind_is_fetched_and_fast_forwarded(
    tool: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    remote = _core_remote(tmp_path)
    core = remote.clone(tmp_path / "sase-core")
    remote.publish_pin()
    checkout = _sase_checkout(tmp_path, remote.pin)

    assert _resolve(tool, checkout, core, _env(tmp_path)) == (0, str(core))
    assert _head(core) == remote.pin
    assert "Fast-forwarded sase-core" in capsys.readouterr().err


def test_dirty_stale_checkout_falls_back_to_a_fresh_candidate(
    tool: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    remote = _core_remote(tmp_path)
    stale = remote.clone(tmp_path / "stale-core")
    remote.publish_pin()
    fresh = remote.clone(tmp_path / "fresh-core")
    _make_dirty(stale)
    checkout = _sase_checkout(tmp_path, remote.pin)

    result = _resolve(tool, checkout, stale, _env(tmp_path), candidates=(fresh,))

    assert result == (0, str(fresh))
    assert _head(stale) == remote.base
    err = capsys.readouterr().err
    assert f"Using sase-core at {fresh}" in err
    assert "dirty" in err


def test_missing_checkout_is_cloned_into_the_open_dir(
    tool: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    remote = _core_remote(tmp_path)
    remote.publish_pin()
    checkout = _sase_checkout(tmp_path, remote.pin)
    open_dir = checkout / "sase/repos/linked/sase-core"
    env = _env(tmp_path, SASE_INSTALL_CORE_REMOTE=str(remote.bare))

    result = _resolve(
        tool,
        checkout,
        tmp_path / "host" / "sase-core",
        env,
        open_dir=open_dir,
        candidates=(tmp_path / "primary-sase-core",),
    )

    assert result == (0, str(open_dir))
    assert _head(open_dir) == remote.pin
    assert sorted(path.name for path in open_dir.parent.iterdir()) == ["sase-core"]
    assert f"Cloned sase-core from {remote.bare}" in capsys.readouterr().err


def test_clone_uses_a_stale_candidates_origin_and_leaves_it_alone(
    tool: ModuleType, tmp_path: Path
) -> None:
    remote = _core_remote(tmp_path)
    primary = remote.clone(tmp_path / "primary-sase-core")
    remote.publish_pin()
    _make_dirty(primary)
    checkout = _sase_checkout(tmp_path, remote.pin)
    open_dir = checkout / "sase/repos/linked/sase-core"

    result = _resolve(tool, checkout, primary, _env(tmp_path), open_dir=open_dir)

    assert result == (0, str(open_dir))
    assert _git(open_dir, "remote", "get-url", "origin") == str(remote.bare)
    assert _head(primary) == remote.base
    assert _git(primary, "status", "--porcelain") != ""


def test_an_empty_open_dir_is_cloned_into(tool: ModuleType, tmp_path: Path) -> None:
    remote = _core_remote(tmp_path)
    remote.publish_pin()
    checkout = _sase_checkout(tmp_path, remote.pin)
    open_dir = checkout / "sase/repos/linked/sase-core"
    open_dir.mkdir(parents=True)
    env = _env(tmp_path, SASE_INSTALL_CORE_REMOTE=str(remote.bare))

    assert _resolve(tool, checkout, open_dir, env, open_dir=open_dir) == (
        0,
        str(open_dir),
    )
    assert _head(open_dir) == remote.pin


def test_unfixable_checkout_fails_loudly_with_remedies(
    tool: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    remote = _core_remote(tmp_path)
    checkout = _sase_checkout(tmp_path, remote.pin)
    open_dir = remote.clone(tmp_path / "workspace-core")
    remote.publish_pin()
    _make_dirty(open_dir)

    code, path = _resolve(tool, checkout, open_dir, _env(tmp_path), open_dir=open_dir)

    assert (code, path) == (1, "")
    assert _head(open_dir) == remote.base
    err = capsys.readouterr().err
    assert f"pin {remote.pin[:9]}" in err
    assert f"{open_dir}: HEAD {remote.base[:9]} lacks pin" in err
    assert "dirty" in err
    assert "sase repo open sase-core" in err
    assert "SASE_ALLOW_STALE_CORE=1" in err


@pytest.mark.parametrize("via_env", [False, True])
def test_strict_mode_ignores_fallbacks_and_never_clones(
    tool: ModuleType, tmp_path: Path, via_env: bool
) -> None:
    remote = _core_remote(tmp_path)
    stale = remote.clone(tmp_path / "stale-core")
    remote.publish_pin()
    fresh = remote.clone(tmp_path / "fresh-core")
    _make_dirty(stale)
    checkout = _sase_checkout(tmp_path, remote.pin)
    open_dir = tmp_path / "never-cloned"
    env = _env(tmp_path, SASE_CORE_DIR=str(stale)) if via_env else _env(tmp_path)

    code, _path = _resolve(
        tool,
        checkout,
        stale,
        env,
        open_dir=open_dir,
        candidates=(fresh,),
        strict=not via_env,
    )

    assert code == 1
    assert not open_dir.exists()


def test_failed_clone_is_reported(
    tool: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    checkout = _sase_checkout(tmp_path, "a" * 40)
    open_dir = checkout / "sase/repos/linked/sase-core"
    env = _env(tmp_path, SASE_INSTALL_CORE_REMOTE=str(tmp_path / "absent.git"))

    code, _path = _resolve(tool, checkout, open_dir, env, open_dir=open_dir)

    assert code == 1
    assert not open_dir.exists()
    assert f"opening {open_dir}: git clone" in capsys.readouterr().err


def test_non_git_checkout_cannot_prove_the_pin(
    tool: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    core = tmp_path / "sase-core"
    core.mkdir()
    (core / "Cargo.toml").write_text("[workspace]\n", encoding="utf-8")
    checkout = _sase_checkout(tmp_path, "a" * 40)

    assert _resolve(tool, checkout, core, _env(tmp_path), strict=True) == (1, "")
    assert "not a git checkout" in capsys.readouterr().err


def _git_only_path(tmp_path: Path) -> str:
    bin_dir = tmp_path / "git-only-bin"
    bin_dir.mkdir()
    git = subprocess.run(
        ["sh", "-c", "command -v git"], check=True, capture_output=True, text=True
    ).stdout.strip()
    (bin_dir / "git").symlink_to(git)
    return str(bin_dir)


def test_require_cargo_fails_loudly_without_cargo(
    tool: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    remote = _core_remote(tmp_path)
    remote.publish_pin()
    core = remote.clone(tmp_path / "sase-core")
    checkout = _sase_checkout(tmp_path, remote.pin)
    env = _env(tmp_path, PATH=_git_only_path(tmp_path))

    assert _resolve(tool, checkout, core, env, require_cargo=True) == (1, "")
    err = capsys.readouterr().err
    assert "cargo is not on PATH" in err
    assert "SASE_ALLOW_STALE_CORE=1" in err

    stale_env = {**env, "SASE_ALLOW_STALE_CORE": "1"}
    assert _resolve(tool, checkout, core, stale_env, require_cargo=True) == (0, "")
    assert "published sase-core-rs wheel" in capsys.readouterr().err


def test_stale_allowed_builds_the_stale_checkout_without_touching_it(
    tool: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    remote = _core_remote(tmp_path)
    core = remote.clone(tmp_path / "sase-core")
    remote.publish_pin()
    checkout = _sase_checkout(tmp_path, remote.pin)
    env = _env(tmp_path, SASE_ALLOW_STALE_CORE="1")

    assert _resolve(tool, checkout, core, env) == (0, str(core))
    assert _head(core) == remote.base
    unfetched = subprocess.run(
        ["git", "-C", str(core), "cat-file", "-e", f"{remote.pin}^{{commit}}"],
        check=False,
        capture_output=True,
    )
    assert unfetched.returncode != 0
    assert "proceeding because SASE_ALLOW_STALE_CORE=1" in capsys.readouterr().err


def test_stale_allowed_without_a_checkout_selects_the_published_wheel(
    tool: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    checkout = _sase_checkout(tmp_path, "a" * 40)
    open_dir = checkout / "sase/repos/linked/sase-core"
    env = _env(tmp_path, SASE_ALLOW_STALE_CORE="1")

    assert _resolve(tool, checkout, open_dir, env, open_dir=open_dir) == (0, "")
    assert not open_dir.exists()
    assert "using the published sase-core-rs wheel" in capsys.readouterr().err


def test_missing_pin_file_is_a_usage_error(tool: ModuleType, tmp_path: Path) -> None:
    checkout = tmp_path / "host" / "sase"
    checkout.mkdir(parents=True)

    code, _path = _resolve(tool, checkout, tmp_path / "sase-core", _env(tmp_path))

    assert code == 2


def test_cli_prints_only_the_resolved_checkout_on_stdout(tmp_path: Path) -> None:
    remote = _core_remote(tmp_path)
    core = remote.clone(tmp_path / "sase-core")
    remote.publish_pin()
    checkout = _sase_checkout(tmp_path, remote.pin)

    completed = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--checkout-root",
            str(checkout),
            "--sase-core-dir",
            str(core),
            "--candidate",
            "",
            "--label",
            "install-venv",
        ],
        check=False,
        capture_output=True,
        text=True,
        env=_env(tmp_path),
    )

    assert completed.returncode == 0
    assert completed.stdout == f"{core}\n"
    assert completed.stderr.startswith("[install-venv] Fast-forwarded sase-core")
