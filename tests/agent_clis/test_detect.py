from __future__ import annotations

import json
import os
from pathlib import Path

from sase.agent_clis.detect import (
    _NpmEnvironment,
    _detect_install_method,
    _parse_version,
    _probe_npm_environment,
    detect_agent_cli_statuses,
)
from sase.agent_clis.models import InstallMethod, VersionCompare
from sase.agent_clis.runner import CommandResult


def _result(argv: tuple[str, ...], stdout: str, returncode: int = 0) -> CommandResult:
    return CommandResult(argv, returncode, stdout=stdout)


def test_parse_version_uses_semver_and_provider_override() -> None:
    assert _parse_version("codex-cli 1.2.3") == "1.2.3"
    assert _parse_version("build=release_42", r"release_(?P<version>\d+)") == "42"
    assert _parse_version("no version here") is None


def test_npm_evidence_beats_self_update_strategy() -> None:
    npm = _NpmEnvironment(
        root="/prefix/lib/node_modules",
        prefix="/prefix",
        installed_packages=frozenset({"tool-package"}),
        root_writable=True,
    )

    method = _detect_install_method(
        "/prefix/bin/tool",
        manager="npm",
        package="tool-package",
        self_update_argv=("update",),
        npm=npm,
    )

    assert method is InstallMethod.NPM


def test_orphaned_npm_package_does_not_mask_self_managed_install() -> None:
    npm = _NpmEnvironment(
        root="/prefix/lib/node_modules",
        prefix="/prefix",
        installed_packages=frozenset({"tool-package"}),
        root_writable=True,
    )

    method = _detect_install_method(
        "/other/tool",
        manager="npm",
        package="tool-package",
        self_update_argv=("update",),
        npm=npm,
    )

    assert method is InstallMethod.SELF_MANAGED


def test_listed_npm_package_is_evidence_when_tree_location_is_unknown() -> None:
    npm = _NpmEnvironment(
        root=None,
        prefix=None,
        installed_packages=frozenset({"tool-package"}),
        root_writable=None,
    )

    method = _detect_install_method(
        "/other/tool",
        manager="npm",
        package="tool-package",
        self_update_argv=("update",),
        npm=npm,
    )

    assert method is InstallMethod.NPM


def test_unknown_install_never_becomes_self_managed_without_declared_command() -> None:
    assert (
        _detect_install_method(
            "/opt/vendor/tool", manager=None, package=None, self_update_argv=()
        )
        is InstallMethod.UNKNOWN
    )


def test_probe_npm_environment_runs_root_prefix_and_one_package_query() -> None:
    calls: list[tuple[str, ...]] = []

    def run(argv: tuple[str, ...], **_kwargs: object) -> CommandResult:
        calls.append(argv)
        if argv[1:3] == ("root", "-g"):
            return _result(argv, "/npm/root\n")
        if argv[1:3] == ("prefix", "-g"):
            return _result(argv, "/npm\n")
        return _result(
            argv,
            json.dumps({"dependencies": {"one": {"version": "1.0.0"}}}),
        )

    npm = _probe_npm_environment(
        ["one", "two", "one"], run_fn=run, writable_fn=lambda *_: False
    )

    assert calls == [
        ("npm", "root", "-g"),
        ("npm", "prefix", "-g"),
        ("npm", "ls", "-g", "--json", "one", "two"),
    ]
    assert npm.installed_packages == frozenset({"one"})
    assert npm.root_writable is False


def test_detection_honors_provider_path_override_and_parses_version(
    tmp_path: Path,
) -> None:
    executable = tmp_path / "special-tool"
    executable.write_text("", encoding="utf-8")
    executable.chmod(0o755)
    providers = {
        "special": {
            "autodetect_cli_name": "tool",
            "install": {
                "manager": "native",
                "display_name": "Special Tool",
                "docs_url": "https://example.test/docs",
                "self_update_argv": ["update"],
            },
        }
    }

    def run(argv: tuple[str, ...], **_kwargs: object) -> CommandResult:
        if argv[0] == "npm":
            return _result(argv, "", returncode=1)
        return _result(argv, "Special Tool v3.4.5")

    statuses = detect_agent_cli_statuses(
        providers,
        env={"SASE_SPECIAL_PATH": str(executable), "PATH": ""},
        run_fn=run,
    )

    assert len(statuses) == 1
    status = statuses[0]
    assert status.executable == str(executable)
    assert status.installed_version == "3.4.5"
    assert status.install_method is InstallMethod.SELF_MANAGED


def test_detection_ignores_orphaned_npm_package_for_native_executable(
    tmp_path: Path,
) -> None:
    native_bin = tmp_path / "native" / "bin"
    native_bin.mkdir(parents=True)
    executable = native_bin / "claude"
    executable.write_text("", encoding="utf-8")
    executable.chmod(0o755)
    npm_prefix = tmp_path / "npm"
    npm_root = npm_prefix / "lib" / "node_modules"
    providers = {
        "claude": {
            "autodetect_cli_name": "claude",
            "install": {
                "manager": "npm",
                "package": "@anthropic-ai/claude-code",
                "self_update_argv": ["update"],
            },
        }
    }

    def run(argv: tuple[str, ...], **_kwargs: object) -> CommandResult:
        if argv[1:3] == ("root", "-g"):
            return _result(argv, f"{npm_root}\n")
        if argv[1:3] == ("prefix", "-g"):
            return _result(argv, f"{npm_prefix}\n")
        if argv[:4] == ("npm", "ls", "-g", "--json"):
            return _result(
                argv,
                json.dumps(
                    {
                        "dependencies": {
                            "@anthropic-ai/claude-code": {"version": "1.0.0"}
                        }
                    }
                ),
            )
        return _result(argv, "Claude Code v2.0.0")

    statuses = detect_agent_cli_statuses(
        providers,
        env={"PATH": str(native_bin)},
        run_fn=run,
    )

    assert statuses[0].executable == str(executable)
    assert statuses[0].install_method is InstallMethod.SELF_MANAGED


def test_not_installed_provider_does_not_probe_npm() -> None:
    providers = {
        "missing": {
            "autodetect_cli_name": "missing-cli",
            "install": {"manager": "npm", "package": "missing-package"},
        }
    }

    statuses = detect_agent_cli_statuses(
        providers,
        env={"PATH": ""},
        run_fn=lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("must not invoke a subprocess")
        ),
    )

    assert statuses[0].install_method is InstallMethod.NOT_INSTALLED


def test_channel_install_metadata_is_read_and_hints_the_install_subcommand(
    tmp_path: Path,
) -> None:
    executable = tmp_path / "muse"
    executable.write_text("", encoding="utf-8")
    executable.chmod(0o755)
    providers = {
        "muse": {
            "autodetect_cli_name": "muse",
            "install": {
                "manager": "script",
                "display_name": "Muse Code",
                "docs_url": "https://example.test/muse",
                "version_regex": r"\((?P<version>[^)]+)\)",
                "latest_version_url": "https://api.example.test/channels/stable",
                "latest_version_json_field": "version",
                "version_compare": "exact",
                "self_update_argv": ["--version"],
                "self_update_env": {"MUSE_SYNC_UPDATE": "1"},
                "install_script_url": "https://example.test/install.sh",
                "install_env": {"MUSE_UPGRADE_MODE": "1"},
                "install_dir": "~/.local/bin",
                "install_dir_env": "MUSE_INSTALL_DIR",
            },
        }
    }

    status = detect_agent_cli_statuses(
        providers,
        env={"PATH": str(tmp_path)},
        run_fn=lambda argv, **_kwargs: _result(argv, "Muse Code 0.1.0 (0.1.0-R708.1)"),
    )[0]

    assert status.installed_version == "0.1.0-R708.1"
    assert status.install_manager == "script"
    assert status.installs_from_script is True
    assert status.install_script_url == "https://example.test/install.sh"
    assert status.install_env == (("MUSE_UPGRADE_MODE", "1"),)
    assert status.install_dir == "~/.local/bin"
    assert status.install_dir_env == "MUSE_INSTALL_DIR"
    assert status.self_update_env == (("MUSE_SYNC_UPDATE", "1"),)
    assert status.latest_version_url == "https://api.example.test/channels/stable"
    assert status.latest_version_json_field == "version"
    assert status.version_compare is VersionCompare.EXACT
    assert status.install_hint == "run `sase agent-cli install muse`"
    # A script-installed CLI that updates itself is still self-managed.
    assert status.install_method is InstallMethod.SELF_MANAGED


def test_npm_hint_points_at_the_install_subcommand() -> None:
    providers = {
        "qwen": {
            "autodetect_cli_name": "qwen",
            "install": {
                "manager": "npm",
                "package": "@qwen-code/qwen-code",
                "display_name": "Qwen Code",
            },
        }
    }

    statuses = detect_agent_cli_statuses(
        providers,
        env={"PATH": ""},
        run_fn=lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("must not invoke a subprocess")
        ),
    )

    assert statuses[0].install_hint == (
        "run `sase agent-cli install qwen` (npm install -g @qwen-code/qwen-code)"
    )


def test_natural_version_compare_parses(tmp_path: Path) -> None:
    executable = tmp_path / "muse"
    executable.write_text("", encoding="utf-8")
    executable.chmod(0o755)
    providers = {
        "muse": {
            "autodetect_cli_name": "muse",
            "install": {
                "manager": "script",
                "version_compare": "natural",
                "self_update_argv": ["--version"],
            },
        }
    }

    status = detect_agent_cli_statuses(
        providers,
        env={"PATH": str(tmp_path)},
        run_fn=lambda argv, **_kwargs: _result(argv, "muse 1.4.28"),
    )[0]

    assert status.version_compare is VersionCompare.NATURAL


def test_version_env_reaches_main_and_shadow_probes(tmp_path: Path) -> None:
    first = tmp_path / "first"
    second = tmp_path / "second"
    exe1 = _write_executable(first, "muse")
    exe2 = _write_executable(second, "muse")
    overlays: list[object] = []

    def run(argv: tuple[str, ...], **kwargs: object) -> CommandResult:
        overlays.append(kwargs.get("env_overlay"))
        if argv[0] == str(exe1):
            return _result(argv, "muse 1.0.0")
        if argv[0] == str(exe2):
            return _result(argv, "muse 2.0.0")
        raise AssertionError(argv)

    status = detect_agent_cli_statuses(
        {
            "muse": {
                "autodetect_cli_name": "muse",
                "install": {
                    "manager": "native",
                    "self_update_argv": ["update"],
                    "version_env": {"MUSE_NO_AUTO_UPDATE": "1"},
                },
            }
        },
        env={"PATH": os.pathsep.join((str(first), str(second)))},
        run_fn=run,
    )[0]

    assert status.version_env == (("MUSE_NO_AUTO_UPDATE", "1"),)
    assert overlays == [
        {"MUSE_NO_AUTO_UPDATE": "1"},
        {"MUSE_NO_AUTO_UPDATE": "1"},
    ]
    assert status.other_installs[0].executable == str(exe2)


def test_missing_version_env_omits_env_overlay_kwarg(tmp_path: Path) -> None:
    executable = tmp_path / "tool"
    executable.write_text("", encoding="utf-8")
    executable.chmod(0o755)

    def run(argv: tuple[str, ...], *, timeout: float | None = None) -> CommandResult:
        del timeout
        return _result(argv, "tool 1.0.0")

    status = detect_agent_cli_statuses(
        {
            "tool": {
                "autodetect_cli_name": "tool",
                "install": {"manager": "native", "self_update_argv": ["update"]},
            }
        },
        env={"PATH": str(tmp_path)},
        run_fn=run,
    )[0]

    assert status.version_env == ()
    assert status.installed_version == "1.0.0"


def test_unknown_version_compare_and_malformed_env_fall_back_to_defaults(
    tmp_path: Path,
) -> None:
    executable = tmp_path / "tool"
    executable.write_text("", encoding="utf-8")
    executable.chmod(0o755)
    providers = {
        "tool": {
            "autodetect_cli_name": "tool",
            "install": {
                "manager": "script",
                "version_compare": "semver",
                "self_update_env": ["MUSE_SYNC_UPDATE=1"],
                "install_env": {"": "ignored", "KEEP": 1},
            },
        }
    }

    status = detect_agent_cli_statuses(
        providers,
        env={"PATH": str(tmp_path)},
        run_fn=lambda argv, **_kwargs: _result(argv, "tool 1.0.0"),
    )[0]

    assert status.version_compare is VersionCompare.PEP440
    assert status.self_update_env == ()
    assert status.install_env == (("KEEP", "1"),)
    assert status.installs_from_script is False


def _write_executable(directory: Path, name: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text("", encoding="utf-8")
    path.chmod(0o755)
    return path


def _tool_providers() -> dict[str, dict[str, object]]:
    return {
        "tool": {
            "autodetect_cli_name": "tool",
            "install": {
                "manager": "native",
                "self_update_argv": ["update"],
            },
        }
    }


def test_detection_reports_shadowed_install_version_skew(tmp_path: Path) -> None:
    first = tmp_path / "first"
    second = tmp_path / "second"
    exe1 = _write_executable(first, "tool")
    exe2 = _write_executable(second, "tool")

    def run(argv: tuple[str, ...], **_kwargs: object) -> CommandResult:
        if argv[0] == str(exe1):
            return _result(argv, "tool 1.0.0")
        if argv[0] == str(exe2):
            return _result(argv, "tool 2.0.0")
        raise AssertionError(argv)

    status = detect_agent_cli_statuses(
        _tool_providers(),
        env={"PATH": os.pathsep.join((str(first), str(second)))},
        run_fn=run,
    )[0]

    assert status.executable == str(exe1)
    assert status.installed_version == "1.0.0"
    assert len(status.other_installs) == 1
    assert status.other_installs[0].executable == str(exe2)
    assert status.other_installs[0].version == "2.0.0"
    assert status.has_version_skew is True


def test_detection_lists_matching_shadowed_installs_without_skew(
    tmp_path: Path,
) -> None:
    first = tmp_path / "first"
    second = tmp_path / "second"
    exe1 = _write_executable(first, "tool")
    exe2 = _write_executable(second, "tool")

    def run(argv: tuple[str, ...], **_kwargs: object) -> CommandResult:
        if argv[0] in {str(exe1), str(exe2)}:
            return _result(argv, "tool 1.0.0")
        raise AssertionError(argv)

    status = detect_agent_cli_statuses(
        _tool_providers(),
        env={"PATH": os.pathsep.join((str(first), str(second)))},
        run_fn=run,
    )[0]

    assert status.other_installs[0].executable == str(exe2)
    assert status.other_installs[0].version == "1.0.0"
    assert status.has_version_skew is False


def test_detection_dedupes_shadowed_installs_by_realpath(tmp_path: Path) -> None:
    real_dir = tmp_path / "real"
    link_dir = tmp_path / "link"
    real_exe = _write_executable(real_dir, "tool")
    link_dir.mkdir()
    link_exe = link_dir / "tool"
    link_exe.symlink_to(real_exe)

    def run(argv: tuple[str, ...], **_kwargs: object) -> CommandResult:
        if argv[0] in {str(real_exe), str(link_exe)}:
            return _result(argv, "tool 1.0.0")
        raise AssertionError(argv)

    status = detect_agent_cli_statuses(
        _tool_providers(),
        env={"PATH": os.pathsep.join((str(link_dir), str(real_dir)))},
        run_fn=run,
    )[0]

    assert status.executable == str(link_exe)
    assert status.other_installs == ()
    assert status.has_version_skew is False


def test_detection_includes_nvm_bin_shadow_candidate(tmp_path: Path) -> None:
    path_dir = tmp_path / "path"
    nvm_dir = tmp_path / "nvm"
    path_exe = _write_executable(path_dir, "tool")
    nvm_exe = _write_executable(nvm_dir, "tool")

    def run(argv: tuple[str, ...], **_kwargs: object) -> CommandResult:
        if argv[0] == str(path_exe):
            return _result(argv, "tool 1.0.0")
        if argv[0] == str(nvm_exe):
            return _result(argv, "tool 9.9.9")
        raise AssertionError(argv)

    status = detect_agent_cli_statuses(
        _tool_providers(),
        env={"PATH": str(path_dir), "NVM_BIN": str(nvm_dir)},
        run_fn=run,
    )[0]

    assert status.executable == str(path_exe)
    assert status.other_installs[0].executable == str(nvm_exe)
    assert status.other_installs[0].version == "9.9.9"
    assert status.has_version_skew is True
