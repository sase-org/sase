"""Justfile wiring for the sase-core freshness gate (sase-core-revision.txt).

``tests/test_ensure_sase_core_checkout_tool.py`` covers the resolution rule
itself; these tests pin where the Justfile calls it and that an agent-opened
checkout with no reachable sase-core fails before anything installs the
published ``sase-core-rs`` wheel.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests._justfile_lint_helpers import ROOT, clean_sase_core_env, dry_run
from tests._test_selection_manifest import sase_core_directory


_TOOL = "tools/ensure_sase_core_checkout"


def _evaluate(root: Path, name: str, env_vars: dict[str, str]) -> str:
    result = subprocess.run(
        ["just", "--justfile", str(root / "Justfile"), "--evaluate", name],
        cwd=root,
        env=clean_sase_core_env() | env_vars,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def test_checkout_local_core_beats_primary_for_a_foreign_workspace_env(
    tmp_path: Path,
) -> None:
    shutil.copyfile(ROOT / "Justfile", tmp_path / "Justfile")
    (tmp_path / "sase/repos/linked/sase-core").mkdir(parents=True)
    env_vars = {
        "SASE_LINKED_REPO_SASE_CORE_DIR": str(tmp_path.parent / "host/sase-core"),
        "SASE_LINKED_REPO_SASE_CORE_PRIMARY_DIR": str(tmp_path.parent / "primary"),
    }

    assert (
        _evaluate(tmp_path, "sase_core_dir", env_vars) == "sase/repos/linked/sase-core"
    )
    assert (
        sase_core_directory(tmp_path, env_vars)
        == tmp_path / "sase/repos/linked/sase-core"
    )


def test_fallback_args_list_open_dir_primaries_and_sibling(tmp_path: Path) -> None:
    shutil.copyfile(ROOT / "Justfile", tmp_path / "Justfile")

    args = _evaluate(
        tmp_path,
        "sase_core_fallback_args",
        {"SASE_LINKED_REPO_SASE_CORE_PRIMARY_DIR": "/tmp/primary-core"},
    )

    assert args == (
        '--open-dir "sase/repos/linked/sase-core" '
        '--candidate "/tmp/primary-core" --candidate "" --candidate "" '
        '--candidate "../sase-core"'
    )


@pytest.mark.parametrize(
    ("recipe", "label", "requires_cargo"),
    [
        ("install-venv", "install-venv", True),
        ("install-venv-visual", "install-venv", True),
        ("install-venv-terminal-smoke", "install-venv", True),
        ("_setup", "setup", False),
    ],
)
def test_install_recipes_gate_the_core_before_building(
    recipe: str, label: str, requires_cargo: bool
) -> None:
    output = dry_run(recipe)

    gate = f"{_TOOL} --label {label}"
    assert gate in output
    assert ("--require-cargo" in output) is requires_cargo
    assert '--open-dir "sase/repos/linked/sase-core"' in output
    assert ')" || exit $?' in output
    assert output.index(gate) < output.index("rust-install")
    assert "treating as absent" not in output


def test_rust_install_refuses_a_checkout_without_the_ci_pin() -> None:
    output = dry_run("rust-install", "/tmp/fake-venv")

    assert f'{_TOOL}" --label rust-install --strict' in output
    assert output.index("--label rust-install --strict") < output.index(
        "validate_sase_core_rs_version"
    )


def test_core_overrides_arg_protects_a_locally_built_extension(
    tmp_path: Path,
) -> None:
    shutil.copyfile(ROOT / "Justfile", tmp_path / "Justfile")
    venv = tmp_path / ".venv"
    venv.mkdir()
    (venv / ".sase-core-rs-source.json").write_text("{}\n", encoding="utf-8")

    result = subprocess.run(
        ["just", "--justfile", str(tmp_path / "Justfile"), "_core-overrides-arg"],
        cwd=tmp_path,
        env=clean_sase_core_env() | {"SASE_CORE_DIR": str(tmp_path / "absent")},
        check=True,
        capture_output=True,
        text=True,
    )

    assert result.stdout.strip() == "--overrides .venv/sase-core-rs-overrides.txt"


def _fixture_checkout(tmp_path: Path) -> Path:
    """A sase checkout opened under another host, with nothing beside it."""
    checkout = tmp_path / "host/sase/repos/external/projects/sase"
    (checkout / "tools").mkdir(parents=True)
    shutil.copyfile(ROOT / "Justfile", checkout / "Justfile")
    for name in (
        "ensure_sase_core_checkout",
        "_sase_install_core.py",
        "_sase_install_env.py",
    ):
        shutil.copy2(ROOT / "tools" / name, checkout / "tools" / name)
    (checkout / "sase-core-revision.txt").write_text("a" * 40 + "\n", encoding="utf-8")
    python = checkout / ".venv/bin/python"
    python.parent.mkdir(parents=True)
    python.symlink_to(sys.executable)
    return checkout


def _spy_bin(tmp_path: Path) -> Path:
    """``uv`` records any call (it must not run); ``cargo`` only has to exist."""
    bin_dir = tmp_path / "spy-bin"
    bin_dir.mkdir()
    (bin_dir / "uv").write_text(
        '#!/bin/sh\nprintf \'%s\\n\' "$*" >> "$UV_SPY_FILE"\nexit 0\n',
        encoding="utf-8",
    )
    (bin_dir / "cargo").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    for name in ("uv", "cargo"):
        (bin_dir / name).chmod(0o755)
    return bin_dir


def test_install_venv_fails_before_installing_when_no_core_is_reachable(
    tmp_path: Path,
) -> None:
    checkout = _fixture_checkout(tmp_path)
    uv_log = tmp_path / "uv-calls"
    just_bin = shutil.which("just")
    assert just_bin is not None

    result = subprocess.run(
        [just_bin, "--justfile", str(checkout / "Justfile"), "install-venv"],
        cwd=checkout,
        env=clean_sase_core_env()
        | {
            "HOME": str(tmp_path / "home"),
            "PATH": f"{_spy_bin(tmp_path)}{os.pathsep}{os.environ.get('PATH', '')}",
            "SASE_INSTALL_CORE_REMOTE": str(tmp_path / "unreachable.git"),
            "UV_SPY_FILE": str(uv_log),
        },
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 1
    assert "[install-venv] ERROR: no sase-core checkout contains" in result.stderr
    assert "sase repo open sase-core" in result.stderr
    assert not uv_log.exists()
    assert not (checkout / "sase/repos/linked/sase-core").exists()
