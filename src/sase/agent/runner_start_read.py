"""Read a start file, and trust it only if everything about it fits.

The answer for a turn is one of these:

- ``ready``: the runner can be started again from :attr:`RunnerStartRead.start`.
- ``legacy``: the runner was launched before start files existed.
- ``missing``: the launch should have a file, and it is gone.
- ``unfinished``: the launch or the runner's boot did not get to the end.
- ``undone``: the launch was taken back.
- ``invalid``: the file is there, and something in it does not fit.
- ``unreadable``: a read failed, so nothing is known.

Only ``ready`` allows a start without asking. The reason that comes with every
other answer names no saved value, so it can be logged and shown.
"""

from __future__ import annotations

import json
import os
import re
import stat
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from sase.agent._runner_start_values import (
    FILE_LAUNCH_VALUES,
    SAVED_LAUNCH_VALUES,
    launch_value_fits,
)
from sase.agent.runner_start import (
    RUNNER_START_FILENAME,
    RUNNER_START_ID_FIELD,
    RUNNER_START_SCHEMA_VERSION,
    prompt_digest,
    runner_start_dir,
    runner_start_project,
)

RunnerStartStatus = Literal[
    "ready", "legacy", "missing", "unfinished", "undone", "invalid", "unreadable"
]

_TIMESTAMP_RE = re.compile(r"^\d{6}_\d{6}$")
_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True, slots=True)
class RunnerStart:
    """Everything that is needed to start one runner again."""

    artifacts_dir: str
    start_id: str
    agent_name: str
    prompt: str
    cl_name: str
    project_file: str
    workspace_dir: str
    output_path: str
    workspace_num: int
    workflow_name: str
    timestamp: str
    update_target: str
    project_name: str
    history_sort_key: str
    is_home_mode: bool
    deferred_workspace: bool
    vcs_ref: tuple[str, str] | None
    values: Mapping[str, str]
    files: Mapping[str, tuple[str, str]]
    """Name and text of each file that a value names in temporary storage."""
    local_macros: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class RunnerStartRead:
    """What is known about the start file of one turn."""

    status: RunnerStartStatus
    reason: str = ""
    start: RunnerStart | None = None


class _Misfit(Exception):
    """Something in a start file does not fit."""


def read_runner_start(artifacts_dir: str | Path) -> RunnerStartRead:
    """Return whether the runner of *artifacts_dir* can be started again."""
    directory = Path(artifacts_dir)
    try:
        meta = _read_meta(directory)
        record = _read_private_record(directory / RUNNER_START_FILENAME)
    except _Misfit as exc:
        return RunnerStartRead("invalid", str(exc))
    except OSError as exc:
        return RunnerStartRead(
            "unreadable", f"its records cannot be read ({exc.strerror or 'I/O error'})"
        )
    stamp = meta.get(RUNNER_START_ID_FIELD)
    if record is None:
        if meta and stamp is None:
            return RunnerStartRead("legacy", "it was launched by an older SASE")
        return RunnerStartRead("missing", "its start file is missing")
    try:
        if _is_undone(directory, record):
            return RunnerStartRead("undone", "its launch was undone")
        if record.get("schema_version") != RUNNER_START_SCHEMA_VERSION:
            raise _Misfit("its start file has an unknown version")
        if record.get("launched") is not True or record.get("boot") is None:
            return RunnerStartRead("unfinished", "its launch was not finished")
        if not stamp or record.get("start_id") != stamp:
            raise _Misfit("its start file belongs to another launch")
        return RunnerStartRead("ready", start=_checked_start(directory, meta, record))
    except _Misfit as exc:
        return RunnerStartRead("invalid", str(exc))
    except OSError as exc:
        return RunnerStartRead(
            "unreadable", f"its records cannot be read ({exc.strerror or 'I/O error'})"
        )


def _read_meta(directory: Path) -> dict[str, Any]:
    """Return the runner's metadata, or nothing if it did not write any."""
    try:
        text = (directory / "agent_meta.json").read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    return _json_object(text, "its metadata")


def _read_private_record(path: Path) -> dict[str, Any] | None:
    """Return the start file, if it is a file that only this user could write."""
    try:
        if path.is_symlink():
            raise _Misfit("its start file is a link")
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise _Misfit("its start file is not a regular file")
        if info.st_uid != os.geteuid():
            raise _Misfit("its start file belongs to another user")
        if stat.S_IMODE(info.st_mode) & 0o077:
            raise _Misfit("its start file is open to other users")
        content = stream.read()
    try:
        return _json_object(content.decode("utf-8"), "its start file")
    except UnicodeDecodeError:
        raise _Misfit("its start file is damaged") from None


def _json_object(text: str, what: str) -> dict[str, Any]:
    try:
        payload = json.loads(text)
    except ValueError:
        # The parser's message can quote the content.
        raise _Misfit(f"{what} is damaged") from None
    if not isinstance(payload, dict):
        raise _Misfit(f"{what} is damaged")
    return payload


def _is_undone(directory: Path, record: Mapping[str, Any]) -> bool:
    """Return whether the launch was taken back, by either of its records."""
    from sase.agent.stop_requests import has_launch_rollback

    return record.get("undone") is True or has_launch_rollback(directory)


def _checked_start(
    directory: Path, meta: Mapping[str, Any], record: Mapping[str, Any]
) -> RunnerStart:
    """Return the start that *record* describes. Raises :class:`_Misfit`."""
    _flag(record, "undone")
    arguments = _object(record.get("arguments"), "arguments")
    boot = _object(record.get("boot"), "boot facts")
    project_file = _text(arguments, "project_file")
    timestamp = _text(arguments, "timestamp")
    is_home_mode = _flag(arguments, "is_home_mode")
    deferred_workspace = _flag(record, "deferred_workspace")
    _check_place(directory, project_file, timestamp, is_home_mode=is_home_mode)
    output_path = _text(arguments, "output_path")
    cl_name = _text(arguments, "cl_name", empty=True)
    _check_output_path(output_path, cl_name, timestamp)
    workspace_dir, workspace_num = _checked_workspace(arguments, meta)
    if record.get("unsaved") != []:
        raise _Misfit("its launch used inputs that a start file does not keep")
    agent_name = meta.get("name")
    if not isinstance(agent_name, str) or not agent_name:
        raise _Misfit("it has no name")
    return RunnerStart(
        artifacts_dir=str(directory),
        start_id=_text(record, "start_id"),
        agent_name=agent_name,
        prompt=_checked_prompt(directory, boot),
        cl_name=cl_name,
        project_file=project_file,
        workspace_dir=workspace_dir,
        output_path=output_path,
        workspace_num=workspace_num,
        workflow_name=_text(arguments, "workflow_name"),
        timestamp=timestamp,
        update_target=_text(arguments, "update_target", empty=True),
        project_name=_text(arguments, "project_name", empty=True),
        history_sort_key=_text(arguments, "history_sort_key", empty=True),
        is_home_mode=is_home_mode,
        deferred_workspace=deferred_workspace,
        vcs_ref=_checked_vcs_ref(record.get("vcs_ref")),
        values=_checked_values(record),
        files=_checked_files(record),
        local_macros=_checked_macros(boot),
    )


def _check_place(
    directory: Path, project_file: str, timestamp: str, *, is_home_mode: bool
) -> None:
    """Check that this launch would keep its records in *directory*."""
    from sase.core.paths import is_valid_sase_project_name, sase_projects_dir

    if not _TIMESTAMP_RE.match(timestamp):
        raise _Misfit("its start file has a bad timestamp")
    folder = Path(project_file).parent
    if (
        not is_valid_sase_project_name(folder.name)
        or folder.resolve() != (sase_projects_dir() / folder.name).resolve()
    ):
        raise _Misfit("its start file names a project file outside SASE's projects")
    expected = runner_start_dir(project_file, timestamp, is_home_mode=is_home_mode)
    if directory.resolve() != Path(expected).resolve():
        project = runner_start_project(project_file, is_home_mode=is_home_mode)
        raise _Misfit(f"its start file is for {project} at {timestamp}")


def _check_output_path(output_path: str, cl_name: str, timestamp: str) -> None:
    from sase.core.agent_launch_facade import safe_launch_name
    from sase.core.paths import is_under, sase_subdir

    path = Path(output_path)
    if path.name != f"{safe_launch_name(cl_name)}_ace-run-{timestamp}.txt" or (
        not is_under(path, sase_subdir("workflows"))
    ):
        raise _Misfit("its start file names an output file that is not its own")


def _checked_workspace(
    arguments: Mapping[str, Any], meta: Mapping[str, Any]
) -> tuple[str, int]:
    number = arguments.get("workspace_num")
    if not isinstance(number, int) or isinstance(number, bool) or number < 0:
        raise _Misfit("its start file has a bad workspace number")
    if meta.get("workspace_num", number) != number:
        raise _Misfit("its start file names another workspace than its metadata")
    workspace_dir = _text(arguments, "workspace_dir")
    if not os.path.isabs(workspace_dir):
        raise _Misfit("its start file has a relative workspace directory")
    if not os.path.isdir(workspace_dir):
        raise _Misfit("its workspace directory is gone")
    return workspace_dir, number


def _checked_vcs_ref(value: object) -> tuple[str, str] | None:
    if value is None:
        return None
    if (
        not isinstance(value, list)
        or len(value) != 2
        or not all(isinstance(part, str) for part in value)
    ):
        raise _Misfit("its start file has a bad VCS reference")
    return value[0], value[1]


def _checked_prompt(directory: Path, boot: Mapping[str, Any]) -> str:
    from sase.legacy_xprompt_names import SUBMITTED_PROMPT_FILENAME

    digest = _text(boot, "prompt_sha256")
    if not _DIGEST_RE.match(digest):
        raise _Misfit("its start file has a bad prompt digest")
    try:
        prompt = (directory / SUBMITTED_PROMPT_FILENAME).read_text(encoding="utf-8")
    except FileNotFoundError:
        raise _Misfit("its submitted prompt is missing") from None
    except UnicodeDecodeError:
        raise _Misfit("its submitted prompt is damaged") from None
    if prompt_digest(prompt) != digest:
        raise _Misfit("its submitted prompt is not the one it was launched with")
    return prompt


def _checked_values(record: Mapping[str, Any]) -> dict[str, str]:
    values = _object(record.get("values"), "launch values")
    for name, value in values.items():
        if name not in SAVED_LAUNCH_VALUES:
            raise _Misfit("its start file has a launch value that does not belong")
        if not launch_value_fits(name, value):
            raise _Misfit(f"its start file has a bad {name}")
    return values


def _checked_files(record: Mapping[str, Any]) -> dict[str, tuple[str, str]]:
    files = {}
    for name, entry in _object(record.get("files"), "saved files").items():
        filename = entry.get("name") if isinstance(entry, dict) else None
        text = entry.get("text") if isinstance(entry, dict) else None
        if (
            name not in FILE_LAUNCH_VALUES
            or name not in _object(record.get("values"), "launch values")
            or not isinstance(filename, str)
            or not filename
            or filename != os.path.basename(filename)
            or filename in {".", ".."}
            or not isinstance(text, str)
        ):
            raise _Misfit("its start file has a bad saved file")
        files[name] = (filename, text)
    return files


def _checked_macros(boot: Mapping[str, Any]) -> dict[str, Any]:
    from sase.agent.multi_prompt_macros import local_macros_from_payload

    payload = _object(boot.get("local_macros"), "local macros")
    try:
        macros = local_macros_from_payload(payload)
    except Exception:  # noqa: BLE001 - any failure means that they are damaged.
        raise _Misfit("its start file has bad local macros") from None
    if set(macros) != set(payload):
        raise _Misfit("its start file has bad local macros")
    return payload


def _object(value: object, what: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise _Misfit(f"its start file has bad {what}")
    return value


def _text(source: Mapping[str, Any], name: str, *, empty: bool = False) -> str:
    value = source.get(name)
    if not isinstance(value, str) or "\0" in value or not (value or empty):
        raise _Misfit(f"its start file has a bad {name}")
    return value


def _flag(source: Mapping[str, Any], name: str) -> bool:
    value = source.get(name)
    if not isinstance(value, bool):
        raise _Misfit(f"its start file has a bad {name}")
    return value


__all__ = ["RunnerStart", "RunnerStartRead", "RunnerStartStatus", "read_runner_start"]
