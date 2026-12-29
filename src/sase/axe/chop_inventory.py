"""Inventory of configured and available AXE jobs.

Jobs are AXE automation, so their inventory lives with AXE rather than in any
plugin command surface. ``sase axe job list`` and ``sase axe job doctor`` both
build on the data collected here.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from sase.axe.chop_script_runner import (
    CHOP_SCRIPT_PREFIX,
    JOB_SCRIPT_PREFIX,
    discover_chop_script,
    prefer_job_script_alias,
)
from sase.axe.config import AxeConfig, ChopConfig, load_axe_config
from sase.axe.chop_env import ChopEnvValue
from sase.axe.state import ChopRunStatus, read_chop_run, read_chop_run_index

ConfiguredChopStatus = Literal["configured", "disabled", "missing"]
AvailableChopSource = Literal["configured_dir", "python_bin", "path"]


@dataclass(frozen=True)
class ConfiguredChopRecord:
    """A chop configured under an AXE lumberjack."""

    lumberjack: str
    name: str
    parent_name: str | None
    description: str
    description_summary: str
    description_body: str
    script: str
    env: dict[str, ChopEnvValue]
    inhibit_if: tuple[dict[str, Any], ...]
    trigger: dict[str, Any]
    once_per: dict[str, Any] | None
    target: dict[str, Any]
    provenance: dict[str, str]
    status: ConfiguredChopStatus
    resolved_path: str | None
    latest_run_status: ChopRunStatus | None = None
    latest_run_id: str | None = None
    latest_run_reason: str | None = None
    standing: str | None = None


@dataclass(frozen=True)
class _AvailableChopScriptRecord:
    """A discovered executable chop script."""

    name: str
    executable: str
    source: AvailableChopSource
    configured: bool


@dataclass(frozen=True)
class ChopInventory:
    """Configured and available chop state."""

    configured_chops: tuple[ConfiguredChopRecord, ...]
    available_scripts: tuple[_AvailableChopScriptRecord, ...]
    chop_script_dirs: tuple[str, ...]
    python_bin_dir: str
    path_dirs: tuple[str, ...]

    @property
    def available_unconfigured(self) -> tuple[_AvailableChopScriptRecord, ...]:
        return tuple(
            script for script in self.available_scripts if not script.configured
        )


def collect_chop_inventory(config: AxeConfig | None = None) -> ChopInventory:
    """Collect configured chops and executable chop scripts.

    Configured script chops are resolved through ``discover_chop_script`` so
    diagnostics match the path AXE will use when it actually runs a chop.
    """
    axe_config = config or load_axe_config()
    configured_chops = _configured_chops(axe_config)
    configured_scripts = {
        chop.script for chop in configured_chops if chop.status == "configured"
    }
    python_bin_dir = Path(sys.executable).parent
    path_dirs = tuple(_path_dirs())
    available_scripts = _available_chop_scripts(
        search_dirs=axe_config.chop_script_dirs,
        python_bin_dir=python_bin_dir,
        path_dirs=path_dirs,
        configured_scripts=configured_scripts,
    )

    return ChopInventory(
        configured_chops=configured_chops,
        available_scripts=available_scripts,
        chop_script_dirs=tuple(axe_config.chop_script_dirs),
        python_bin_dir=str(python_bin_dir),
        path_dirs=path_dirs,
    )


def chop_inventory_to_dict(inventory: ChopInventory) -> dict[str, Any]:
    """Serialize chop inventory to stable JSON-compatible primitives."""
    return {
        "chop_script_dirs": list(inventory.chop_script_dirs),
        "python_bin_dir": inventory.python_bin_dir,
        "path_dirs": list(inventory.path_dirs),
        "configured": [
            {
                "lumberjack": chop.lumberjack,
                "name": chop.name,
                "parent_name": chop.parent_name,
                "description": chop.description,
                "description_summary": chop.description_summary,
                "description_body": chop.description_body,
                "script": chop.script,
                "status": chop.status,
                "resolved_path": chop.resolved_path,
                "latest_run_status": chop.latest_run_status,
                "latest_run_id": chop.latest_run_id,
                "latest_run_reason": chop.latest_run_reason,
                "inhibit_if": list(chop.inhibit_if),
                "trigger": dict(chop.trigger),
                "once_per": dict(chop.once_per) if chop.once_per is not None else None,
                "target": dict(chop.target),
                "provenance": dict(chop.provenance),
            }
            for chop in inventory.configured_chops
        ],
        "available": [
            {
                "name": script.name,
                "executable": script.executable,
                "source": script.source,
                "configured": script.configured,
            }
            for script in inventory.available_scripts
        ],
        "available_unconfigured": [
            {
                "name": script.name,
                "executable": script.executable,
                "source": script.source,
            }
            for script in inventory.available_unconfigured
        ],
    }


def chop_inventory_to_public_dict(inventory: ChopInventory) -> dict[str, Any]:
    """Serialize inventory using the public routine/job contract."""
    return {
        "job_script_dirs": list(inventory.chop_script_dirs),
        "python_bin_dir": inventory.python_bin_dir,
        "path_dirs": list(inventory.path_dirs),
        "configured": [
            {
                "routine": chop.lumberjack,
                "name": chop.name,
                "parent_name": chop.parent_name,
                "description": chop.description,
                "description_summary": chop.description_summary,
                "description_body": chop.description_body,
                "script": chop.script,
                "status": chop.status,
                "resolved_path": chop.resolved_path,
                "latest_run_status": chop.latest_run_status,
                "latest_run_id": chop.latest_run_id,
                "latest_run_reason": chop.latest_run_reason,
                "inhibit_if": list(chop.inhibit_if),
                "trigger": dict(chop.trigger),
                "once_per": dict(chop.once_per) if chop.once_per is not None else None,
                "target": dict(chop.target),
                "provenance": dict(chop.provenance),
            }
            for chop in inventory.configured_chops
        ],
        "available": [
            {
                "name": script.name,
                "executable": script.executable,
                "source": script.source,
                "configured": script.configured,
            }
            for script in inventory.available_scripts
        ],
        "available_unconfigured": [
            {
                "name": script.name,
                "executable": script.executable,
                "source": script.source,
            }
            for script in inventory.available_unconfigured
        ],
    }


def _configured_chops(axe_config: AxeConfig) -> tuple[ConfiguredChopRecord, ...]:
    records: list[ConfiguredChopRecord] = []
    for lumberjack_name, lumberjack in axe_config.lumberjacks.items():
        for chop in lumberjack.chops:
            script_name = chop.script_name
            script = (
                discover_chop_script(script_name, axe_config.chop_script_dirs)
                if chop.enabled
                else None
            )
            run_index = read_chop_run_index(lumberjack_name, chop.name)
            latest_run = (
                read_chop_run(lumberjack_name, chop.name, run_index[0])
                if run_index
                else None
            )
            records.append(
                ConfiguredChopRecord(
                    lumberjack=lumberjack_name,
                    name=chop.name,
                    parent_name=chop.parent_name,
                    description=chop.description,
                    description_summary=_chop_description_summary(chop),
                    description_body=_chop_description_body(chop),
                    script=script_name,
                    env=dict(chop.env),
                    inhibit_if=tuple(dict(guard) for guard in chop.inhibit_if),
                    trigger=dict(chop.trigger),
                    once_per=(
                        dict(chop.once_per) if chop.once_per is not None else None
                    ),
                    target=dict(chop.target),
                    provenance=dict(chop.provenance),
                    standing=chop.standing,
                    status=(
                        "disabled"
                        if not chop.enabled
                        else "configured"
                        if script is not None
                        else "missing"
                    ),
                    resolved_path=str(script) if script is not None else None,
                    latest_run_status=latest_run.status
                    if latest_run is not None
                    else None,
                    latest_run_id=latest_run.run_id if latest_run is not None else None,
                    latest_run_reason=(
                        latest_run.reason if latest_run is not None else None
                    ),
                )
            )

    records.sort(key=lambda chop: (chop.lumberjack, chop.name))
    return tuple(records)


def _chop_description_summary(chop: ChopConfig) -> str:
    """Return the cached description summary, with a direct-config fallback."""
    if chop.description_summary:
        return chop.description_summary
    for line in chop.description.splitlines():
        stripped = line.strip()
        if stripped:
            return stripped
    return ""


def _chop_description_body(chop: ChopConfig) -> str:
    """Return the cached description body, with a direct-config fallback."""
    if chop.description_body:
        return chop.description_body
    lines = chop.description.splitlines()
    if len(lines) >= 3 and not lines[1].strip():
        return "\n".join(lines[2:]).strip()
    if len(lines) > 1:
        return "\n".join(lines[1:]).strip()
    return ""


def _available_chop_scripts(
    *,
    search_dirs: list[str],
    python_bin_dir: Path,
    path_dirs: tuple[str, ...],
    configured_scripts: set[str],
) -> tuple[_AvailableChopScriptRecord, ...]:
    by_name: dict[str, _AvailableChopScriptRecord] = {}

    for raw_dir in search_dirs:
        dir_path = Path(raw_dir)
        if not dir_path.is_dir():
            continue
        for entry in _iter_dir(dir_path):
            if not _is_executable_file(entry):
                continue
            _add_available(
                by_name,
                name=entry.name,
                executable=entry,
                source="configured_dir",
                configured_scripts=configured_scripts,
            )

    if python_bin_dir.is_dir():
        for entry in _iter_dir(python_bin_dir):
            if _script_prefix_candidate(entry.name) and _is_executable_file(entry):
                _add_available(
                    by_name,
                    name=entry.name,
                    executable=entry,
                    source="python_bin",
                    configured_scripts=configured_scripts,
                )

    seen_path_dirs: set[str] = set()
    for raw_dir in path_dirs:
        if raw_dir in seen_path_dirs:
            continue
        seen_path_dirs.add(raw_dir)
        dir_path = Path(raw_dir)
        if not dir_path.is_dir():
            continue
        for entry in _iter_dir(dir_path):
            if _script_prefix_candidate(entry.name) and _is_executable_file(entry):
                _add_available(
                    by_name,
                    name=entry.name,
                    executable=entry,
                    source="path",
                    configured_scripts=configured_scripts,
                )

    return tuple(
        sorted(
            _dedupe_available_script_aliases(
                by_name,
                configured_scripts=configured_scripts,
            ).values(),
            key=lambda script: script.name,
        )
    )


def _add_available(
    by_name: dict[str, _AvailableChopScriptRecord],
    *,
    name: str,
    executable: Path,
    source: AvailableChopSource,
    configured_scripts: set[str],
) -> None:
    if not name or name in by_name:
        return
    by_name[name] = _AvailableChopScriptRecord(
        name=name,
        executable=str(executable),
        source=source,
        configured=name in configured_scripts,
    )


def _script_prefix_candidate(name: str) -> bool:
    return name.startswith((CHOP_SCRIPT_PREFIX, JOB_SCRIPT_PREFIX))


def _paired_job_script_name(name: str) -> str | None:
    if not name.startswith(CHOP_SCRIPT_PREFIX):
        return None
    suffix = name.removeprefix(CHOP_SCRIPT_PREFIX)
    return f"{JOB_SCRIPT_PREFIX}{suffix}" if suffix else None


def _dedupe_available_script_aliases(
    by_name: dict[str, _AvailableChopScriptRecord],
    *,
    configured_scripts: set[str],
) -> dict[str, _AvailableChopScriptRecord]:
    result = dict(by_name)
    for legacy_name, legacy_record in by_name.items():
        public_name = _paired_job_script_name(legacy_name)
        if public_name is None:
            continue
        public_record = by_name.get(public_name)
        if public_record is None:
            continue
        if not prefer_job_script_alias(
            legacy_name,
            public_name,
            Path(legacy_record.executable),
            Path(public_record.executable),
        ):
            continue
        configured = (
            legacy_record.configured
            or public_record.configured
            or legacy_name in configured_scripts
            or public_name in configured_scripts
        )
        result[public_name] = _AvailableChopScriptRecord(
            name=public_record.name,
            executable=public_record.executable,
            source=public_record.source,
            configured=configured,
        )
        result.pop(legacy_name, None)
    return result


def _iter_dir(path: Path) -> tuple[Path, ...]:
    try:
        return tuple(path.iterdir())
    except OSError:
        return ()


def _is_executable_file(path: Path) -> bool:
    try:
        return path.is_file() and os.access(path, os.X_OK)
    except OSError:
        return False


def _path_dirs() -> list[str]:
    return [part for part in os.environ.get("PATH", "").split(os.pathsep) if part]
