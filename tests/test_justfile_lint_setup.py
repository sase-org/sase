"""Justfile setup and Rust-install wiring."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests._justfile_lint_helpers import (
    ROOT,
    clean_sase_core_env,
    copy_justfile,
    dry_run,
)

pytestmark = pytest.mark.contract


_SASE_BACKED_FIX_RECIPES = (
    "docs-gen",
    "docs-gen-check",
    "sync-footprint-catalog",
    "sync-footprint-catalog-check",
    "sync-completion-spec",
    "sync-completion-spec-check",
)


def _install_spy_python(root: Path) -> None:
    python = root / ".venv/bin/python"
    python.parent.mkdir(parents=True)
    python.write_text(
        '#!/bin/sh\nprintf \'%s\\n\' "$@" > "$JUST_SPY_FILE"\nexit 0\n',
        encoding="utf-8",
    )
    python.chmod(0o755)


def _install_probe_spy_python(root: Path) -> None:
    python = root / ".venv/bin/python"
    python.parent.mkdir(parents=True)
    python.write_text(
        "#!/bin/sh\n"
        'printf \'%s\\n\' "$@" >> "$JUST_SPY_FILE"\n'
        'for arg in "$@"; do\n'
        '  if [ "$arg" = "-I" ]; then\n'
        '    exit "${JUST_PROBE_EXIT:-0}"\n'
        "  fi\n"
        "done\n"
        "exit 0\n",
        encoding="utf-8",
    )
    python.chmod(0o755)


@pytest.mark.parametrize("recipe", _SASE_BACKED_FIX_RECIPES)
def test_sase_backed_fix_recipes_probe_then_delegate_to_setup(recipe: str) -> None:
    output = dry_run(recipe)

    assert "-I -c" in output
    assert "importlib.metadata" in output
    assert "m.distribution('sase')" in output
    assert "import yaml" in output
    assert "--set venv_dir" in output
    assert "--set sase_core_dir" in output
    assert " _setup" in output


@pytest.mark.parametrize("probe_succeeds", [False, True])
def test_setup_app_import_delegates_to_setup_only_when_probe_fails(
    tmp_path: Path, probe_succeeds: bool
) -> None:
    copy_justfile(tmp_path)
    _install_probe_spy_python(tmp_path)
    probe_log = tmp_path / "python-called"
    setup_log = tmp_path / "just-setup"
    spy_bin = tmp_path / "bin"
    spy_bin.mkdir()
    (spy_bin / "just").write_text(
        '#!/bin/sh\nprintf \'%s\\n\' "$*" >> "$JUST_SETUP_SPY"\nexit 0\n',
        encoding="utf-8",
    )
    (spy_bin / "just").chmod(0o755)
    just_bin = shutil.which("just")
    assert just_bin is not None

    result = subprocess.run(
        [
            just_bin,
            "--justfile",
            str(tmp_path / "Justfile"),
            "--set",
            "venv_dir",
            ".venv",
            "_setup-app-import",
        ],
        cwd=tmp_path,
        env=clean_sase_core_env()
        | {
            "JUST_SPY_FILE": str(probe_log),
            "JUST_SETUP_SPY": str(setup_log),
            "JUST_PROBE_EXIT": "0" if probe_succeeds else "1",
            "PATH": f"{spy_bin}{os.pathsep}{os.environ.get('PATH', '')}",
        },
        check=True,
        capture_output=True,
        text=True,
    )

    assert "-I" in probe_log.read_text(encoding="utf-8")
    if probe_succeeds:
        assert "[setup] App venv is missing sase" not in result.stdout
        assert not setup_log.exists()
    else:
        assert "[setup] App venv is missing sase; running full _setup." in result.stdout
        assert "_setup" in setup_log.read_text(encoding="utf-8")


def test_setup_is_fatal_on_the_core_version_behind_bit() -> None:
    output = dry_run("_setup")

    assert "if [ $((validation_status & 16)) -ne 0 ]" in output
    assert (
        "[setup] ERROR: the sase-core checkout is behind the sase-core-rs pin" in output
    )
    assert "sase repo open sase-core" in output
    assert 'if [ "${SASE_ALLOW_STALE_CORE:-}" = "1" ]' in output


def test_setup_notes_the_core_version_ahead_bit_as_normal() -> None:
    output = dry_run("_setup")

    assert "if [ $((validation_status & 1)) -ne 0 ]" in output
    assert (
        "[setup] Note: the sase-core checkout is ahead of the published "
        "sase-core-rs pin in pyproject.toml" in output
    )
    assert "no action is needed here" in output


def test_format_tool_setup_reinstalls_a_stale_ruff_version() -> None:
    output = dry_run("_setup-format-tools")

    assert 'ruff" --version 2>/dev/null)' in output
    assert '!= "ruff 0.17.3"' in output
    assert "--group format-tools" in output


def test_setup_propagates_the_post_rebuild_bindings_check_exit_status() -> None:
    """Without this, `_setup` silently swallows a still-stale rebuilt extension.

    `just` runs recipes under `sh -cu` (no `-e`), so a failing command that
    isn't checked doesn't fail the recipe on its own.
    """
    output = dry_run("_setup")

    assert "tools/validate_sase_core_rs --sase-core-dir" in output
    assert "|| exit $?" in output


def test_refresh_sase_core_checkout_skips_fetch_when_stale_core_is_allowed(
    tmp_path: Path,
) -> None:
    copy_justfile(tmp_path)
    marker = tmp_path / "python-called"
    _install_spy_python(tmp_path)

    subprocess.run(
        [
            "just",
            "--justfile",
            str(tmp_path / "Justfile"),
            "--set",
            "venv_dir",
            ".venv",
            "--set",
            "sase_core_dir",
            str(tmp_path / "sase-core"),
            "_refresh-sase-core-checkout",
        ],
        cwd=tmp_path,
        env=clean_sase_core_env()
        | {
            "JUST_SPY_FILE": str(marker),
            "SASE_ALLOW_STALE_CORE": "1",
        },
        check=True,
        capture_output=True,
        text=True,
    )

    assert not marker.exists()


def test_refresh_sase_core_checkout_fetches_when_stale_core_is_not_allowed(
    tmp_path: Path,
) -> None:
    copy_justfile(tmp_path)
    marker = tmp_path / "python-called"
    _install_spy_python(tmp_path)

    subprocess.run(
        [
            "just",
            "--justfile",
            str(tmp_path / "Justfile"),
            "--set",
            "venv_dir",
            ".venv",
            "--set",
            "sase_core_dir",
            str(tmp_path / "sase-core"),
            "_refresh-sase-core-checkout",
        ],
        cwd=tmp_path,
        env=clean_sase_core_env() | {"JUST_SPY_FILE": str(marker)},
        check=True,
        capture_output=True,
        text=True,
    )

    assert "tools/refresh_linked_checkout" in marker.read_text(encoding="utf-8")


@pytest.mark.parametrize("recipe", ["rust-install", "rust-dev-install"])
def test_rust_install_recipes_skip_refresh_helper_when_stale_core_is_allowed(
    recipe: str,
) -> None:
    output = dry_run(recipe, "/tmp/fake-venv")

    assert 'if [ "${SASE_ALLOW_STALE_CORE:-}" != "1" ]; then' in output
    assert "_refresh-sase-core-checkout" in output
    assert "maturin" in output


def test_rust_dev_install_disables_cargo_incremental_cache() -> None:
    output = dry_run("rust-dev-install", "/tmp/fake-venv")

    assert output.count("CARGO_INCREMENTAL=0") >= 2
    assert (
        output.count(
            'rm -rf "$py_target_dir/build/$profile/incremental" '
            '"$py_target_dir/$profile/incremental"'
        )
        == 1
    )
    assert (
        output.count(
            'rm -rf "$lsp_target_dir/build/$profile/incremental" '
            '"$lsp_target_dir/$profile/incremental"'
        )
        == 1
    )
    assert output.count('"$py_target_dir/$profile/incremental"') == 1
    assert output.count('"$py_target_dir/build/$profile/incremental"') == 1
    assert output.count('"$lsp_target_dir/$profile/incremental"') == 1
    assert output.count('"$lsp_target_dir/build/$profile/incremental"') == 1


def test_rust_dev_install_isolates_cargo_build_dir_with_target() -> None:
    output = dry_run("rust-dev-install", "/tmp/fake-venv")

    assert 'CARGO_BUILD_BUILD_DIR="$py_target_dir/build"' in output
    assert 'CARGO_BUILD_BUILD_DIR="$lsp_target_dir/build"' in output


def test_rust_lsp_install_isolates_cargo_build_dir_with_target() -> None:
    output = dry_run("rust-lsp-install", "/tmp/fake-venv")

    assert 'CARGO_BUILD_BUILD_DIR="$lsp_target_dir/build"' in output


def test_rust_install_also_refreshes_the_macro_lsp_binary() -> None:
    """`just install-venv` must never leave a stale `sase-macro-lsp` behind.

    The extension and the LSP server both compile the same directive contract,
    and the ACE/LSP parity tests compare them, so rebuilding only the extension
    fails those tests with a confusing completion diff.
    """
    output = dry_run("rust-install", "/tmp/fake-venv")

    assert 'rust-lsp-install "/tmp/fake-venv"' in output


def test_rust_install_consults_sase_core_wheel_cache() -> None:
    output = dry_run("rust-install", "/tmp/fake-venv")

    assert 'cache_tool="' in output
    assert 'sase_core_wheel_cache"; cached_wheel=' in output
    assert '"$cache_tool" lookup' in output
    assert "--reinstall-package sase-core-rs" in output
    assert '"$cache_tool" store' in output
    assert "tools/dev_install_sase_core_rs" in output
    assert '--profile release && "/tmp/fake-venv/bin/python"' in output


def test_rust_lsp_install_consults_sase_core_artifact_cache() -> None:
    output = dry_run("rust-lsp-install", "/tmp/fake-venv")

    assert 'cache_tool="' in output
    assert '"$cache_tool" lookup --kind lsp --profile "$profile"' in output
    assert '"$cache_tool" store --kind lsp --profile "$profile"' in output
    assert '--cargo-target-dir "$lsp_target_dir"' in output
    assert "[rust-lsp-install] Installing cached LSP binary from " in output
    assert 'lsp_bin="$(basename "$src")"' in output
    assert '"$lsp_pkg"' in output
    assert '"$lsp_target_dir/$profile/sase-macro-lsp"' in output


def test_rust_install_is_fatal_on_a_behind_status() -> None:
    output = dry_run("rust-install", "/tmp/fake-venv")

    assert 'if [ "$status" -eq 3 ]' in output
    assert (
        "[rust-install] ERROR: the sase-core checkout is behind the sase-core-rs pin"
        in output
    )
    assert "sase repo open sase-core" in output
    assert 'if [ "${SASE_ALLOW_STALE_CORE:-}" = "1" ]' in output


def test_rust_install_notes_other_nonzero_status_as_normal() -> None:
    output = dry_run("rust-install", "/tmp/fake-venv")

    assert 'elif [ "$status" -ne 0 ]' in output
    assert (
        "[rust-install] Note: the sase-core checkout is ahead of the published "
        "sase-core-rs pin in pyproject.toml" in output
    )
    assert "no action is needed here" in output


def test_rust_dev_install_writes_the_core_source_stamp() -> None:
    """`rust-dev-install` leaves the same freshness stamp as `rust-install`.

    The identity is captured after the checkout refresh and before the
    build, and the stamp lands only after both the extension and the LSP
    install succeed, so an edit made mid-build still reads as stale.
    """
    output = dry_run("rust-dev-install", "/tmp/fake-venv")

    assert "tools/_sase_core_source_identity.py" in output
    assert ".sase-core-rs-source.json.pending" in output
    assert 'mv -f "$pending"' in output
    assert output.index("_sase_core_source_identity.py") < output.index(
        "tools/dev_install_sase_core_rs"
    )
    assert output.index("[rust-dev-install] installed") < output.index(
        'mv -f "$pending"'
    )


@pytest.mark.parametrize(
    ("recipe", "steps"),
    [
        (
            "rust-dev-install",
            (
                "tools/_sase_core_source_identity.py",
                "tools/dev_install_sase_core_rs",
                "tools/purge_sase_core_rs_extensions",
                'cargo build --profile "$profile" -p "$lsp_pkg"',
                'mv -f "$tmp" "$dest"',
                'mv -f "$pending"',
            ),
        ),
        (
            "rust-install",
            (
                "tools/_sase_core_source_identity.py",
                "tools/dev_install_sase_core_rs",
                "tools/purge_sase_core_rs_extensions",
                '> "/tmp/fake-venv/.sase-core-rs-source.json"',
                'rust-lsp-install "/tmp/fake-venv"',
            ),
        ),
    ],
)
def test_rust_source_builds_swap_the_extension_in_order(
    recipe: str, steps: tuple[str, ...]
) -> None:
    """Both source builds go through the atomic installer, never ``develop``.

    ``maturin develop`` deletes the live extension and copies the new one over
    it, so a concurrent import dies of SIGBUS or finds no module.
    """
    output = dry_run(recipe, "/tmp/fake-venv")

    assert '/bin/maturin" develop' not in output
    positions = [output.index(step) for step in steps]
    assert positions == sorted(positions)


@pytest.mark.parametrize(
    "recipe",
    ["rust-install-uv-tool", "rust-dev-install-uv-tool", "rust-lsp-install-uv-tool"],
)
def test_rust_uv_tool_recipes_fail_when_prerequisites_are_missing(
    recipe: str,
) -> None:
    """The uv-tool wrappers must fail, not silently succeed, without uv.

    A missing `uv` or tool venv previously exited 0, so callers (`sase
    update`, the mode switch, and later the installer) could believe the
    rebuild happened.
    """
    output = dry_run(recipe)

    assert output.count("exit 1") == 2
    assert "exit 0" not in output


def test_rust_recipes_are_grouped_and_documented() -> None:
    result = subprocess.run(
        ["just", "--justfile", str(ROOT / "Justfile"), "--list"],
        cwd=ROOT,
        env=clean_sase_core_env(),
        check=True,
        capture_output=True,
        text=True,
    )

    output = result.stdout + result.stderr
    assert "[rust]" in output
    documented = {
        "rust-install ": "Build and install sase_core_rs into a venv",
        "rust-install-uv-tool": "Install sase_core_rs into the uv-tool venv",
        "rust-dev-install ": "Build dev-profile Rust artifacts",
        "rust-dev-install-uv-tool": "Install dev-profile Rust artifacts",
        "rust-lsp-install ": "Build and install the sase-macro-lsp server",
        "rust-lsp-install-uv-tool": "Install sase-macro-lsp into the uv-tool venv",
        "rust-test": "Run cargo test across the sase-core workspace",
        "rust-fmt ": "Format Rust sources in sase-core",
        "rust-fmt-check": "Check Rust formatting in sase-core",
        "rust-clippy": "Run clippy with warnings-as-errors",
        "rust-bench": "Run the Rust direct-parser benchmark",
        "rust-check": "Run Rust fmt-check, clippy, and tests",
    }
    for recipe, doc in documented.items():
        assert recipe in output
        assert doc in output


_UV_TOOL_RECIPES = (
    "rust-install-uv-tool",
    "rust-dev-install-uv-tool",
    "rust-lsp-install-uv-tool",
)


def _prepare_uv_tool_spy(tmp_path: Path) -> tuple[dict[str, str], Path]:
    copy_justfile(tmp_path)
    tool_dir = tmp_path / "uv-tools"
    python = tool_dir / "sase" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    python.chmod(0o755)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "uv").write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "tool" ] && [ "$2" = "dir" ]; then\n'
        f'  printf "%s\\n" "{tool_dir}"\n'
        "  exit 0\n"
        "fi\n"
        "exit 1\n",
        encoding="utf-8",
    )
    (bindir / "uv").chmod(0o755)
    spy_file = tmp_path / "just-spy.txt"
    (bindir / "just").write_text(
        "#!/bin/sh\n"
        f'printf "SASE_RUSTC_PRIORITY=%s\\n" "${{SASE_RUSTC_PRIORITY-unset}}" '
        f'> "{spy_file}"\n'
        f'printf "args=%s\\n" "$*" >> "{spy_file}"\n'
        "exit 0\n",
        encoding="utf-8",
    )
    (bindir / "just").chmod(0o755)
    env = clean_sase_core_env()
    env["PATH"] = f"{bindir}{os.pathsep}{env.get('PATH', '')}"
    for name in (
        "SASE_AGENT",
        "SASE_AGENT_NAME",
        "SASE_MONITOR_ID",
        "SASE_RUSTC_PRIORITY",
    ):
        env.pop(name, None)
    return env, spy_file


def _run_uv_tool_recipe(tmp_path: Path, recipe: str, env: dict[str, str]) -> None:
    just = shutil.which("just")
    assert just is not None
    subprocess.run(
        [just, "--justfile", str(tmp_path / "Justfile"), recipe],
        cwd=tmp_path,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )


@pytest.mark.parametrize("recipe", _UV_TOOL_RECIPES)
def test_uv_tool_recipes_default_high_priority_when_unmarked(
    tmp_path: Path, recipe: str
) -> None:
    env, spy_file = _prepare_uv_tool_spy(tmp_path)
    _run_uv_tool_recipe(tmp_path, recipe, env)
    text = spy_file.read_text(encoding="utf-8")
    assert "SASE_RUSTC_PRIORITY=high" in text


@pytest.mark.parametrize("recipe", _UV_TOOL_RECIPES)
def test_uv_tool_recipes_preserve_explicit_priority(
    tmp_path: Path, recipe: str
) -> None:
    env, spy_file = _prepare_uv_tool_spy(tmp_path)
    env["SASE_RUSTC_PRIORITY"] = "low"
    _run_uv_tool_recipe(tmp_path, recipe, env)
    text = spy_file.read_text(encoding="utf-8")
    assert "SASE_RUSTC_PRIORITY=low" in text


@pytest.mark.parametrize("marker", ["SASE_AGENT", "SASE_AGENT_NAME", "SASE_MONITOR_ID"])
@pytest.mark.parametrize("recipe", _UV_TOOL_RECIPES)
def test_uv_tool_recipes_skip_default_high_when_agent_marked(
    tmp_path: Path, recipe: str, marker: str
) -> None:
    env, spy_file = _prepare_uv_tool_spy(tmp_path)
    env[marker] = "1"
    _run_uv_tool_recipe(tmp_path, recipe, env)
    text = spy_file.read_text(encoding="utf-8")
    assert "SASE_RUSTC_PRIORITY=unset" in text


@pytest.mark.parametrize(
    "recipe", ["rust-install", "rust-dev-install", "rust-lsp-install"]
)
def test_workspace_rust_recipes_do_not_set_rustc_priority(recipe: str) -> None:
    output = dry_run(recipe, "/tmp/fake-venv")
    assert "SASE_RUSTC_PRIORITY" not in output
