"""On-disk state checks, diffs, and writes for platform units."""

from __future__ import annotations

import difflib
import plistlib
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from sase.core.atomic_json import write_text_atomic
from sase.service.env import (
    ServiceEnvironmentError,
    environment_files_match,
    parse_service_environment_text,
    render_service_environment,
)
from sase.service.platform_models import NativeServiceDefinition
from sase.service.platform_units import render_launchd_plist


def content_current(path: Path, desired: str) -> tuple[bool, bool]:
    try:
        current = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return False, False
    except OSError:
        return True, False
    return True, current == desired


def environment_current(path: Path, desired: Mapping[str, str]) -> tuple[bool, bool]:
    try:
        current_text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return False, False
    except OSError:
        return True, False
    try:
        current = parse_service_environment_text(current_text)
    except ValueError:
        return True, False
    return True, environment_files_match(current, desired)


def combined_diff(
    definition_path: Path,
    definition_content: str,
    env_path: Path,
    env_content: str,
) -> str:
    chunks: list[str] = []
    definition_current = _read_text_or_empty(definition_path)
    chunks.extend(
        difflib.unified_diff(
            definition_current.splitlines(keepends=True),
            definition_content.splitlines(keepends=True),
            fromfile=str(definition_path),
            tofile=str(definition_path),
        )
    )
    env_current = _redact_env_file_text(_read_text_or_empty(env_path))
    env_desired = _redact_env_file_text(env_content)
    chunks.extend(
        difflib.unified_diff(
            env_current.splitlines(keepends=True),
            env_desired.splitlines(keepends=True),
            fromfile=str(env_path),
            tofile=str(env_path),
        )
    )
    return "".join(chunks)


def _read_text_or_empty(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def _redact_env_file_text(text: str) -> str:
    if not text:
        return ""
    try:
        values = parse_service_environment_text(text)
    except (ServiceEnvironmentError, ValueError):
        return _blind_redact_env_text(text)
    return render_service_environment(dict.fromkeys(values, "[captured]"))


def _blind_redact_env_text(text: str) -> str:
    lines: list[str] = []
    for raw_line in text.splitlines(keepends=True):
        newline = "\n" if raw_line.endswith("\n") else ""
        line = raw_line.rstrip("\n")
        if "=" not in line:
            lines.append(raw_line)
            continue
        name, _value = line.split("=", 1)
        lines.append(f'{name}="[captured]"{newline}')
    return "".join(lines)


def write_definition(definition: NativeServiceDefinition) -> None:
    definition.definition_path.parent.mkdir(parents=True, exist_ok=True)
    definition.definition_path.write_text(definition.content, encoding="utf-8")
    if definition.platform == "linux":
        definition.definition_path.chmod(0o644)


def refresh_launchd_plist(definition: NativeServiceDefinition) -> str | None:
    """Bring an installed LaunchAgent up to date; return a warning on failure.

    The installed executable and every key SASE does not write are kept. The
    captured environment file stays as it is: only a login shell may capture it.
    """
    path = definition.definition_path
    try:
        installed = plistlib.loads(path.read_bytes())
        updated = _updated_launchd_payload(definition, installed)
        if updated != installed:
            write_text_atomic(
                path.resolve(),
                plistlib.dumps(updated, sort_keys=True).decode("utf-8"),
                mkdir_parents=False,
            )
    except Exception as exc:  # noqa: BLE001 - the old plist still starts the host.
        return f"could not refresh {path}: {exc}"
    return None


def _updated_launchd_payload(
    definition: NativeServiceDefinition, installed: Any
) -> dict[str, Any]:
    if not isinstance(installed, dict) or installed.get("Label") != definition.label:
        raise ValueError(f"it is not the LaunchAgent {definition.label}")
    argv = installed.get("ProgramArguments")
    if (
        not isinstance(argv, list)
        or len(argv) != 3
        or not isinstance(argv[0], str)
        or not argv[0]
        or argv[1:] != ["service", "run"]
    ):
        raise ValueError("it does not run `sase service run`")
    environment = installed.get("EnvironmentVariables", {})
    if not isinstance(environment, dict):
        raise ValueError("its EnvironmentVariables are not a dictionary")
    rendered = plistlib.loads(
        render_launchd_plist(
            Path(argv[0]),
            label=definition.label,
            env_path=definition.env_path,
            stdout_path=definition.stdout_path,
            stderr_path=definition.stderr_path,
            alternate_home=(
                definition.sase_home if definition.alternate_home else None
            ),
        ).encode("utf-8")
    )
    return {
        **installed,
        **rendered,
        "EnvironmentVariables": {**environment, **rendered["EnvironmentVariables"]},
        "ProgramArguments": argv,
    }


def unlink_owned_definition(definition: NativeServiceDefinition) -> None:
    try:
        definition.definition_path.unlink()
    except FileNotFoundError:
        pass
