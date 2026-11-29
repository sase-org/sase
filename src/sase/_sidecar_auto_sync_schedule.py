"""Persisted sidecar auto-sync schedule state.

Connect and role-target backoff share one JSON file. New fields are optional
so entries written before this module still load.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import tempfile
from typing import Literal

ConnectReason = Literal["repo_missing", "failed"]

BACKOFF_STATE_FILENAME = "sidecar_auto_sync_schedule.json"
CONNECT_SCHEDULE_SUFFIX = ":__connect__"
#: Lumberjack that owns the sidecar_auto_sync chop.
SIDECAR_SYNC_LUMBERJACK = "sidecar_sync"
MAX_LAST_ERROR_CHARS = 500
ROLE_STREAK_SECONDS = 6 * 60 * 60
DIRTY_PATH_LIMIT = 10


def connect_schedule_key(project_key: str) -> str:
    """Return the schedule-state key for *project_key*'s connect attempts."""

    return f"{project_key}{CONNECT_SCHEDULE_SUFFIX}"


def is_connect_schedule_key(key: str) -> bool:
    """Return whether *key* is a connect-leg schedule entry."""

    return key.endswith(CONNECT_SCHEDULE_SUFFIX)


def project_key_from_connect_key(key: str) -> str:
    """Return the project key encoded in a connect schedule key."""

    if is_connect_schedule_key(key):
        return key[: -len(CONNECT_SCHEDULE_SUFFIX)]
    return key


def bound_last_error(text: str) -> str:
    """Return *text* truncated to the persisted error budget."""

    stripped = text.strip()
    if len(stripped) <= MAX_LAST_ERROR_CHARS:
        return stripped
    return stripped[: MAX_LAST_ERROR_CHARS - 1] + "…"


def _sidecar_auto_sync_schedule_path(state_dir: str | Path | None = None) -> Path:
    """Return the schedule JSON path.

    *state_dir* is the chop's runtime state directory. When omitted, the
    sidecar_sync lumberjack directory is used so other readers (protection
    labels) can find the same file.
    """

    if state_dir is not None:
        return Path(state_dir) / BACKOFF_STATE_FILENAME
    from sase.axe.state import lumberjack_state_dir

    return lumberjack_state_dir(SIDECAR_SYNC_LUMBERJACK) / BACKOFF_STATE_FILENAME


@dataclass(frozen=True)
class ScheduleEntry:
    """One connect or role-target backoff record."""

    failures: int
    next_attempt_at: datetime
    last_reason: str | None = None
    last_error: str | None = None
    missing_repos: tuple[str, ...] = ()
    missing_roles: tuple[str, ...] = ()
    first_failed_at: datetime | None = None
    last_status: str | None = None
    clone_dir: str | None = None
    dirty_paths: tuple[str, ...] = ()
    project_root: str | None = None
    announced_missing_repos: tuple[str, ...] | None = None
    announced_status: str | None = None
    announced_dirty_paths: tuple[str, ...] | None = None

    def repo_for_role(self, role: str) -> str | None:
        """Return the missing repo recorded for *role*, if any."""

        for recorded_role, repo in zip(
            self.missing_roles, self.missing_repos, strict=False
        ):
            if recorded_role == role:
                return repo
        if len(self.missing_repos) == 1:
            return self.missing_repos[0]
        return None


def _parse_datetime(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _parse_str_tuple(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    items = [item for item in value if isinstance(item, str) and item]
    return tuple(items)


def _parse_optional_str_tuple(value: object) -> tuple[str, ...] | None:
    if value is None:
        return None
    if not isinstance(value, list):
        return None
    return tuple(item for item in value if isinstance(item, str) and item)


def _parse_optional_str(value: object) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    return value


def read_schedule_state(path: Path) -> dict[str, ScheduleEntry]:
    """Load schedule entries from *path*, ignoring unreadable or invalid files."""

    try:
        with path.open(encoding="utf-8") as stream:
            payload = json.load(stream)
    except (json.JSONDecodeError, OSError):
        return {}
    if not isinstance(payload, dict):
        return {}

    state: dict[str, ScheduleEntry] = {}
    for key, raw_entry in payload.items():
        if not isinstance(key, str) or not isinstance(raw_entry, dict):
            continue
        failures = raw_entry.get("failures")
        next_attempt_at = _parse_datetime(raw_entry.get("next_attempt_at"))
        if (
            not isinstance(failures, int)
            or isinstance(failures, bool)
            or failures < 0
            or next_attempt_at is None
        ):
            continue
        announced_missing = _parse_optional_str_tuple(
            raw_entry.get("announced_missing_repos")
        )
        announced_dirty = _parse_optional_str_tuple(
            raw_entry.get("announced_dirty_paths")
        )
        state[key] = ScheduleEntry(
            failures=failures,
            next_attempt_at=next_attempt_at,
            last_reason=_parse_optional_str(raw_entry.get("last_reason")),
            last_error=_parse_optional_str(raw_entry.get("last_error")),
            missing_repos=_parse_str_tuple(raw_entry.get("missing_repos")),
            missing_roles=_parse_str_tuple(raw_entry.get("missing_roles")),
            first_failed_at=_parse_datetime(raw_entry.get("first_failed_at")),
            last_status=_parse_optional_str(raw_entry.get("last_status")),
            clone_dir=_parse_optional_str(raw_entry.get("clone_dir")),
            dirty_paths=_parse_str_tuple(raw_entry.get("dirty_paths")),
            project_root=_parse_optional_str(raw_entry.get("project_root")),
            announced_missing_repos=announced_missing,
            announced_status=_parse_optional_str(raw_entry.get("announced_status")),
            announced_dirty_paths=announced_dirty,
        )
    return state


def _entry_payload(entry: ScheduleEntry) -> dict[str, object]:
    payload: dict[str, object] = {
        "failures": entry.failures,
        "next_attempt_at": entry.next_attempt_at.isoformat(),
    }
    if entry.last_reason:
        payload["last_reason"] = entry.last_reason
    if entry.last_error:
        payload["last_error"] = entry.last_error
    if entry.missing_repos:
        payload["missing_repos"] = list(entry.missing_repos)
    if entry.missing_roles:
        payload["missing_roles"] = list(entry.missing_roles)
    if entry.first_failed_at is not None:
        payload["first_failed_at"] = entry.first_failed_at.isoformat()
    if entry.last_status:
        payload["last_status"] = entry.last_status
    if entry.clone_dir:
        payload["clone_dir"] = entry.clone_dir
    if entry.dirty_paths:
        payload["dirty_paths"] = list(entry.dirty_paths)
    if entry.project_root:
        payload["project_root"] = entry.project_root
    if entry.announced_missing_repos is not None:
        payload["announced_missing_repos"] = list(entry.announced_missing_repos)
    if entry.announced_status:
        payload["announced_status"] = entry.announced_status
    if entry.announced_dirty_paths is not None:
        payload["announced_dirty_paths"] = list(entry.announced_dirty_paths)
    return payload


def write_schedule_state(path: Path, state: dict[str, ScheduleEntry]) -> None:
    """Atomically write *state* to *path*."""

    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {key: _entry_payload(entry) for key, entry in sorted(state.items())}
    fd, temporary_path = tempfile.mkstemp(
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".tmp",
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, indent=2)
            stream.write("\n")
        os.replace(temporary_path, path)
    except BaseException:
        try:
            os.unlink(temporary_path)
        except OSError:
            pass
        raise


def connect_entry_for(
    project_key: str, *, path: Path | None = None
) -> ScheduleEntry | None:
    """Return the connect-leg schedule entry for *project_key*, if present."""

    if not project_key:
        return None
    try:
        state = read_schedule_state(path or _sidecar_auto_sync_schedule_path())
    except Exception:  # noqa: BLE001 - labels must fail open.
        return None
    return state.get(connect_schedule_key(project_key))


__all__ = [
    "BACKOFF_STATE_FILENAME",
    "CONNECT_SCHEDULE_SUFFIX",
    "DIRTY_PATH_LIMIT",
    "MAX_LAST_ERROR_CHARS",
    "ROLE_STREAK_SECONDS",
    "SIDECAR_SYNC_LUMBERJACK",
    "ScheduleEntry",
    "bound_last_error",
    "connect_entry_for",
    "connect_schedule_key",
    "is_connect_schedule_key",
    "project_key_from_connect_key",
    "read_schedule_state",
    "write_schedule_state",
]
