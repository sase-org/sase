from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml  # type: ignore[import-untyped]

from tests._github_actions_ci_helpers import REPO_ROOT
from tests._github_actions_ci_helpers import write_executable


pytestmark = pytest.mark.contract


def _load_setup_sase_action() -> dict[str, Any]:
    action_path = REPO_ROOT / ".github" / "actions" / "setup-sase" / "action.yml"
    return yaml.safe_load(action_path.read_text())


def _setup_sase_install_script() -> str:
    steps = _load_setup_sase_action()["runs"]["steps"]
    return next(
        step["run"] for step in steps if step.get("name") == "Install dependencies"
    )


def test_setup_sase_action_installs_downloaded_core_artifacts() -> None:
    steps = _load_setup_sase_action()["runs"]["steps"]

    assert any(
        step.get("uses") == "actions/download-artifact@v4"
        and step.get("with", {}).get("name") == "sase-core-wheel"
        for step in steps
    )
    install_script = _setup_sase_install_script()
    assert 'SASE_CORE_WHEEL="${wheels[0]}" just "$INSTALL_RECIPE"' in install_script
    assert "sase-core-sha.txt" in install_script
    assert "sase-macro-lsp" in install_script
    assert 'lsp_tmp="$(mktemp "${lsp_dest}.tmp.XXXXXX")"' in install_script
    assert '"$lsp_dest" --version' in install_script


def test_setup_sase_action_creates_the_venv_with_the_requested_python() -> None:
    """`uv venv` alone takes any interpreter that satisfies requires-python."""
    steps = _load_setup_sase_action()["runs"]["steps"]
    install = next(step for step in steps if step.get("name") == "Install dependencies")

    assert install["env"]["UV_PYTHON"] == "${{ inputs.python-version }}"


def test_setup_sase_action_exports_wheel_for_the_whole_job() -> None:
    """Later `just` recipes must still see the wheel build-core produced.

    Every recipe re-enters `_setup`, and `_core-overrides-arg` only lifts the
    published sase-core-rs pin when SASE_CORE_WHEEL is set. Scoping the
    variable to the install step alone lets the editable install silently
    re-resolve sase-core-rs back onto the pyproject pin.
    """
    install_script = _setup_sase_install_script()

    assert 'echo "SASE_CORE_WHEEL=${wheels[0]}" >> "$GITHUB_ENV"' in install_script


def test_setup_sase_install_script_records_the_wheel_in_github_env(
    tmp_path: Path,
) -> None:
    """Run the action's install script the way a runner would."""
    artifact_dir = tmp_path / "sase-core-wheel"
    artifact_dir.mkdir()
    wheel = artifact_dir / "sase_core_rs-0.18.1-cp312-abi3-manylinux_2_39_x86_64.whl"
    wheel.touch()
    (artifact_dir / "sase-core-sha.txt").write_text("deadbeef\n", encoding="utf-8")
    write_executable(
        artifact_dir / "sase-macro-lsp",
        '#!/bin/sh\nprintf "lsp %s\\n" "$1"\n',
    )

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    write_executable(
        bin_dir / "just",
        (
            "#!/bin/sh\n"
            "mkdir -p .venv/bin\n"
            'printf "just %s SASE_CORE_WHEEL=%s\\n" "$1" "$SASE_CORE_WHEEL"\n'
        ),
    )

    github_env = tmp_path / "github_env"
    github_env.touch()
    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "CORE_ARTIFACT_DIR": str(artifact_dir),
        "INSTALL_RECIPE": "install-venv",
        "GITHUB_ENV": str(github_env),
    }

    result = subprocess.run(
        ["bash", "-e", "-c", _setup_sase_install_script()],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    )

    assert f"just install-venv SASE_CORE_WHEEL={wheel}" in result.stdout
    assert "lsp --version" in result.stdout
    installed_lsp = tmp_path / ".venv" / "bin" / "sase-macro-lsp"
    assert installed_lsp.is_file()
    assert installed_lsp.stat().st_mode & stat.S_IXUSR


def _setup_sase_verify_script() -> str:
    steps = _load_setup_sase_action()["runs"]["steps"]
    return next(
        step["run"]
        for step in steps
        if step.get("name") == "Verify installed core version"
    )


def test_setup_sase_action_declares_an_optional_expected_core_version() -> None:
    inputs = _load_setup_sase_action()["inputs"]
    assert inputs["expected-core-version"]["required"] is False
    assert inputs["expected-core-version"]["default"] == ""


def test_setup_sase_verify_step_runs_only_when_an_expected_version_is_set() -> None:
    steps = _load_setup_sase_action()["runs"]["steps"]
    verify = next(
        step for step in steps if step.get("name") == "Verify installed core version"
    )
    assert verify["if"] == "inputs.expected-core-version != ''"
    install_index = next(
        index
        for index, step in enumerate(steps)
        if step.get("name") == "Install dependencies"
    )
    verify_index = next(
        index
        for index, step in enumerate(steps)
        if step.get("name") == "Verify installed core version"
    )
    assert install_index < verify_index
    script = verify["run"]
    assert 'importlib.metadata.version("sase-core-rs")' in script
    assert "installed sase-core-rs" in script
    assert "matches expected" in script


def _write_verify_python(tmp_path: Path, version: str) -> None:
    write_executable(
        tmp_path / ".venv" / "bin" / "python",
        f'#!/bin/sh\nprintf "%s\\n" "{version}"\n',
    )


def test_setup_sase_verify_script_accepts_the_expected_core_version(
    tmp_path: Path,
) -> None:
    _write_verify_python(tmp_path, "0.42.0")
    script = _setup_sase_verify_script().replace(
        "${{ inputs.expected-core-version }}", "0.42.0"
    )

    result = subprocess.run(
        ["bash", "-e", "-c", script],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0
    assert "sase-core-rs 0.42.0 matches expected 0.42.0" in result.stdout


def test_setup_sase_verify_script_refuses_a_version_drift(
    tmp_path: Path,
) -> None:
    _write_verify_python(tmp_path, "0.41.0")
    script = _setup_sase_verify_script().replace(
        "${{ inputs.expected-core-version }}", "0.42.0"
    )

    result = subprocess.run(
        ["bash", "-e", "-c", script],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 1
    assert "installed sase-core-rs 0.41.0 != expected 0.42.0" in result.stderr


def test_setup_sase_install_script_installs_macro_lsp_under_its_own_name(
    tmp_path: Path,
) -> None:
    artifact_dir = tmp_path / "sase-core-wheel"
    artifact_dir.mkdir()
    wheel = artifact_dir / "sase_core_rs-0.18.1-cp312-abi3-manylinux_2_39_x86_64.whl"
    wheel.touch()
    (artifact_dir / "sase-core-sha.txt").write_text("deadbeef\n", encoding="utf-8")
    write_executable(
        artifact_dir / "sase-macro-lsp",
        '#!/bin/sh\nprintf "lsp %s\\n" "$1"\n',
    )

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    write_executable(
        bin_dir / "just",
        (
            "#!/bin/sh\n"
            "mkdir -p .venv/bin\n"
            'printf "just %s SASE_CORE_WHEEL=%s\\n" "$1" "$SASE_CORE_WHEEL"\n'
        ),
    )

    github_env = tmp_path / "github_env"
    github_env.touch()
    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "CORE_ARTIFACT_DIR": str(artifact_dir),
        "INSTALL_RECIPE": "install-venv",
        "GITHUB_ENV": str(github_env),
    }

    result = subprocess.run(
        ["bash", "-e", "-c", _setup_sase_install_script()],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    )

    assert result.returncode == 0
    installed_lsp = tmp_path / ".venv" / "bin" / "sase-macro-lsp"
    assert installed_lsp.is_file()
    assert installed_lsp.stat().st_mode & stat.S_IXUSR
    assert (
        f"SASE_CORE_WHEEL={wheel}"
        in github_env.read_text(encoding="utf-8").splitlines()
    )


@pytest.mark.parametrize(
    ("lsp_count", "diagnostic"),
    [
        (
            0,
            "error: expected exactly one LSP binary (sase-macro-lsp), found 0",
        ),
        (
            2,
            "error: expected exactly one LSP binary (sase-macro-lsp), found 2",
        ),
    ],
)
def test_setup_sase_install_script_rejects_missing_or_duplicate_lsp_artifacts(
    tmp_path: Path,
    lsp_count: int,
    diagnostic: str,
) -> None:
    artifact_dir = tmp_path / "sase-core-wheel"
    artifact_dir.mkdir()
    (artifact_dir / "sase_core_rs-0.18.1-cp312-abi3-manylinux_2_39_x86_64.whl").touch()
    (artifact_dir / "sase-core-sha.txt").write_text("deadbeef\n", encoding="utf-8")
    for index in range(lsp_count):
        write_executable(
            artifact_dir / f"lsp-{index}" / "sase-macro-lsp",
            '#!/bin/sh\nprintf "lsp\\n"\n',
        )

    github_env = tmp_path / "github_env"
    github_env.touch()
    env = {
        **os.environ,
        "CORE_ARTIFACT_DIR": str(artifact_dir),
        "INSTALL_RECIPE": "install-venv",
        "GITHUB_ENV": str(github_env),
    }

    result = subprocess.run(
        ["bash", "-e", "-c", _setup_sase_install_script()],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 1
    assert diagnostic in result.stderr


@pytest.mark.parametrize(
    ("provenance_count", "diagnostic"),
    [
        (0, "error: expected exactly one sase-core-sha.txt provenance file, found 0"),
        (2, "error: expected exactly one sase-core-sha.txt provenance file, found 2"),
    ],
)
def test_setup_sase_install_script_rejects_missing_or_duplicate_provenance(
    tmp_path: Path,
    provenance_count: int,
    diagnostic: str,
) -> None:
    artifact_dir = tmp_path / "sase-core-wheel"
    artifact_dir.mkdir()
    (artifact_dir / "sase_core_rs-0.18.1-cp312-abi3-manylinux_2_39_x86_64.whl").touch()
    write_executable(
        artifact_dir / "sase-macro-lsp",
        '#!/bin/sh\nprintf "lsp\\n"\n',
    )
    for index in range(provenance_count):
        provenance_dir = artifact_dir / f"sha-{index}"
        provenance_dir.mkdir()
        (provenance_dir / "sase-core-sha.txt").write_text(
            "deadbeef\n",
            encoding="utf-8",
        )

    github_env = tmp_path / "github_env"
    github_env.touch()
    env = {
        **os.environ,
        "CORE_ARTIFACT_DIR": str(artifact_dir),
        "INSTALL_RECIPE": "install-venv",
        "GITHUB_ENV": str(github_env),
    }

    result = subprocess.run(
        ["bash", "-e", "-c", _setup_sase_install_script()],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 1
    assert diagnostic in result.stderr
