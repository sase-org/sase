"""The start file: what it takes to start one runner again.

A runner reads its prompt, its macros and its launch values once and from
temporary storage. After a reboot they are gone, so an agent that was only
waiting could not be started again. The launch therefore writes
``runner_start.json`` beside ``agent_meta.json``:

1. :func:`save_runner_start` writes the runner's arguments and the launch values
   that it still needs, just before the process is created.
2. :func:`confirm_runner_start` marks that the launch succeeded, which includes
   its workspace claim.
3. :func:`complete_runner_start` adds what the runner found out while booting,
   before its first wait.

A file that is missing one of these steps is never used, and
:func:`undo_runner_start` rules it out for good when a launch is undone. A
problem with the file never fails a launch. It only means that the agent cannot
be brought back on its own.

The file can hold prompt text and macros, so it is readable by its owner alone
and stays on this machine: it is not published, packed with logs, or printed.
:mod:`sase.agent.runner_start_read` checks and reads it.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import logging
import os
import tempfile
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sase.agent._runner_start_values import (
    FILE_LAUNCH_VALUES,
    SAVED_LAUNCH_VALUES,
    SETTLED_LAUNCH_VALUES,
    launch_value_fits,
)
from sase.core.atomic_json import write_json_marker_atomic

if TYPE_CHECKING:
    from sase.macro.models import Macro

log = logging.getLogger(__name__)

RUNNER_START_FILENAME = "runner_start.json"
RUNNER_START_SCHEMA_VERSION = 1
#: ``agent_meta.json`` field with the ID of the start file that belongs to the
#: runner. A runner without it was launched before start files existed.
RUNNER_START_ID_FIELD = "runner_start_id"
#: Set for every launch, even if its file could not be written, so that a broken
#: launch does not pass for an old one.
RUNNER_START_ID_ENV = "SASE_AGENT_RUNNER_START_ID"

#: The runner's positional arguments, as ``parse_runner_args`` takes them.
_ARGUMENT_NAMES = (
    "cl_name",
    "project_file",
    "workspace_dir",
    "output_path",
    "workspace_num",
    "workflow_name",
    "prompt_file",
    "timestamp",
    "update_target",
    "project_name",
    "history_sort_key",
    "is_home_mode",
)


def runner_start_dir(project_file: str, timestamp: str, *, is_home_mode: bool) -> str:
    """Return the directory that the launched runner will use for its records.

    It matches ``setup_artifacts_directory``, which goes by the project file and
    not by the project name of the launch.
    """
    from sase.artifacts import launch_artifacts_dir

    return launch_artifacts_dir(
        runner_start_project(project_file, is_home_mode=is_home_mode), timestamp
    )


def runner_start_project(project_file: str, *, is_home_mode: bool) -> str:
    """Return the project that a runner with these arguments records itself under."""
    return "home" if is_home_mode else Path(project_file).parent.name


# --- The launcher's side ----------------------------------------------------


def save_runner_start(
    artifacts_dir: str,
    *,
    arguments: Sequence[str],
    deferred_workspace: bool,
    vcs_ref: tuple[str, str] | None,
    values: Mapping[str, str],
) -> dict[str, str]:
    """Write the start file of a launch and return what ties the runner to it.

    *arguments* are the runner's own, without interpreter and script. *values*
    are the ones that the launch passes explicitly.
    """
    start_id = uuid.uuid4().hex
    try:
        kept, files, unsaved = _sort_values(values)
        record = {
            "schema_version": RUNNER_START_SCHEMA_VERSION,
            "start_id": start_id,
            "arguments": _named_arguments(arguments),
            "deferred_workspace": deferred_workspace,
            "vcs_ref": None if vcs_ref is None else list(vcs_ref),
            "values": kept,
            "files": files,
            "unsaved": unsaved,
            "launched": False,
            "undone": False,
            "boot": None,
        }
        Path(artifacts_dir).mkdir(parents=True, exist_ok=True)
        with _locked(artifacts_dir):
            _write(artifacts_dir, record)
    except Exception as exc:  # noqa: BLE001 - a launch must not depend on this.
        _warn(artifacts_dir, "save", exc)
    return {RUNNER_START_ID_ENV: start_id}


def confirm_runner_start(artifacts_dir: str, runner_env: Mapping[str, str]) -> None:
    """Record that the launch that *runner_env* was made for has succeeded."""

    def confirm(record: dict[str, Any]) -> bool:
        if record.get("start_id") != runner_env.get(RUNNER_START_ID_ENV):
            return False
        record["launched"] = True
        return True

    _change(artifacts_dir, "confirm", confirm)


def undo_runner_start(artifacts_dir: str) -> None:
    """Rule out the start file of a launch that is undone."""

    def undo(record: dict[str, Any]) -> bool:
        record["undone"] = True
        return True

    _change(artifacts_dir, "undo", undo)


def _named_arguments(arguments: Sequence[str]) -> dict[str, Any]:
    named: dict[str, Any] = dict(zip(_ARGUMENT_NAMES, arguments, strict=True))
    # The runner reads this file once and deletes it.
    del named["prompt_file"]
    named["workspace_num"] = int(named["workspace_num"])
    named["is_home_mode"] = named["is_home_mode"] == "1"
    return named


def _sort_values(
    values: Mapping[str, str],
) -> tuple[dict[str, str], dict[str, dict[str, str]], list[str]]:
    """Return the kept values, copies of their temporary files, and the rest.

    The rest is the names of values that a repeated launch would lack.
    """
    kept: dict[str, str] = {}
    files: dict[str, dict[str, str]] = {}
    unsaved: list[str] = []
    for name, value in sorted(values.items()):
        if not value or name in SETTLED_LAUNCH_VALUES:
            continue
        if name not in SAVED_LAUNCH_VALUES or not launch_value_fits(name, value):
            unsaved.append(name)
            continue
        if name in FILE_LAUNCH_VALUES and _is_temporary(value):
            path = Path(value).expanduser()
            try:
                files[name] = {
                    "name": path.name,
                    "text": path.read_text(encoding="utf-8"),
                }
            except (OSError, UnicodeDecodeError):
                unsaved.append(name)
                continue
        kept[name] = value
    return kept, files, unsaved


def _is_temporary(value: str) -> bool:
    """Return whether *value* is a path that a reboot or a cleanup can empty."""
    from sase.core.paths import is_under, managed_tmpdir_root, sase_home

    if not value.startswith(("/", "~/")):
        return False
    path = Path(value).expanduser()
    if is_under(path, managed_tmpdir_root()):
        return True
    roots = {tempfile.gettempdir(), "/tmp", "/var/tmp", "/dev/shm", "/run"}
    return not is_under(path, sase_home()) and any(
        is_under(path, Path(root)) for root in roots
    )


# --- The runner's side ------------------------------------------------------


def consume_runner_start_env() -> dict[str, str]:
    """Take the ID of this runner's start file out of its environment."""
    start_id = os.environ.pop(RUNNER_START_ID_ENV, None)
    return {RUNNER_START_ID_FIELD: start_id} if start_id else {}


def complete_runner_start(
    artifacts_dir: str,
    *,
    start_id: object,
    arguments: Mapping[str, Any],
    prompt: str,
    local_macros: Mapping[str, Macro] | None,
) -> None:
    """Add what the booted runner knows, which makes its start file usable.

    *arguments* are the ones that this runner got. A file with other arguments
    is not this runner's, and stays unusable. So does an undone launch's.
    """
    if not isinstance(start_id, str) or not start_id:
        return

    def complete(record: dict[str, Any]) -> bool:
        saved = record.get("arguments")
        if record.get("start_id") != start_id or not isinstance(saved, dict):
            raise ValueError("it belongs to another launch")
        for name, value in arguments.items():
            if saved.get(name) != value:
                raise ValueError(f"it has another {name}")
        from sase.agent.multi_prompt_macros import local_macros_payload

        # A second boot reads the metadata too, so it must not reach the disk
        # after this file does.
        _sync(Path(artifacts_dir) / "agent_meta.json")
        record["boot"] = {
            "prompt_sha256": prompt_digest(prompt),
            "local_macros": local_macros_payload(local_macros or {}),
        }
        return True

    _change(artifacts_dir, "complete", complete, must_exist=True)


def update_runner_start_prompt(artifacts_dir: str | Path, prompt: str) -> None:
    """Follow a change of the submitted prompt, as when ``%auto`` is toggled."""

    def update(record: dict[str, Any]) -> bool:
        boot = record.get("boot")
        digest = prompt_digest(prompt)
        if not isinstance(boot, dict) or boot.get("prompt_sha256") == digest:
            return False
        boot["prompt_sha256"] = digest
        return True

    _change(artifacts_dir, "update", update)


def prompt_digest(prompt: str) -> str:
    """Return the digest that ties a start file to its submitted prompt."""
    return hashlib.sha256(prompt.encode("utf-8")).hexdigest()


# --- The file ---------------------------------------------------------------


def _change(
    artifacts_dir: str | Path,
    what: str,
    change: Callable[[dict[str, Any]], bool],
    *,
    must_exist: bool = False,
) -> None:
    """Apply *change* to the start file, if there is one. Never raises."""
    path = Path(artifacts_dir) / RUNNER_START_FILENAME
    try:
        if not must_exist and not path.exists():
            return
        with _locked(artifacts_dir):
            record = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(record, dict):
                raise ValueError("it is not a JSON object")
            if change(record):
                _write(artifacts_dir, record)
    except Exception as exc:  # noqa: BLE001 - neither launch nor run depends on it.
        _warn(artifacts_dir, what, exc)


def _write(artifacts_dir: str | Path, record: Mapping[str, Any]) -> None:
    write_json_marker_atomic(
        Path(artifacts_dir) / RUNNER_START_FILENAME, record, sync_parent=True
    )


def _sync(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextmanager
def _locked(artifacts_dir: str | Path) -> Iterator[None]:
    """Keep the launcher, the runner and the TUI from losing each other's change."""
    fd = os.open(
        Path(artifacts_dir) / f".{RUNNER_START_FILENAME}.lock",
        os.O_RDWR | os.O_CREAT | os.O_CLOEXEC,
        0o600,
    )
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _warn(artifacts_dir: str | Path, what: str, exc: Exception) -> None:
    # A decoding error can quote the file, so name only its type.
    detail = str(exc) if type(exc) in (ValueError, OSError) else type(exc).__name__
    log.warning("Could not %s the start file in %s: %s", what, artifacts_dir, detail)


__all__ = [
    "RUNNER_START_FILENAME",
    "RUNNER_START_ID_ENV",
    "RUNNER_START_ID_FIELD",
    "RUNNER_START_SCHEMA_VERSION",
    "complete_runner_start",
    "confirm_runner_start",
    "consume_runner_start_env",
    "prompt_digest",
    "runner_start_dir",
    "runner_start_project",
    "save_runner_start",
    "undo_runner_start",
    "update_runner_start_prompt",
]
