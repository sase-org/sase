"""Local executable snapshots and macOS TCC host facts for sudo requests."""

from __future__ import annotations

import errno
import hashlib
import os
import posixpath
import stat
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SNAPSHOT_KIND = "sase_sudo_executable_snapshot"
SNAPSHOT_SCHEMA_VERSION = 1
_TCC_DB = Path("/Library/Application Support/com.apple.TCC/TCC.db")
_SHA256_CHUNK = 1024 * 1024
_MAX_SYMLINK_HOPS = 40
_MUTABILITY_REMEDY = (
    "argv[0] must be an executable this user cannot modify or replace, "
    "such as a root-owned system binary; see /sase_sudo."
)

TccProbe = Callable[[], None]
LstatFn = Callable[..., Any]
AccessFn = Callable[..., bool]
ReadlinkFn = Callable[..., Any]


class _UnresolvableExecutable(Exception):
    """Internal signal for symlink overflow or vanished entries."""


@dataclass(frozen=True)
class ExecutableSnapshot:
    """One per-path snapshot result from the execution host."""

    path: str
    sha256: str | None = None
    error_code: str | None = None
    message: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "error_code": self.error_code,
            "message": self.message,
            "path": self.path,
            "sha256": self.sha256,
        }


def _mutable_parent_dir(
    parent: str,
    child_uid: int,
    *,
    uid: int,
    lstat: LstatFn,
    access: AccessFn,
) -> str | None:
    """Return *parent* when the user can replace *child* through it."""
    try:
        parent_st = lstat(parent)
    except OSError as exc:
        raise _UnresolvableExecutable(f"cannot stat directory {parent}: {exc}") from exc
    if parent_st.st_uid == uid:
        return parent
    is_sticky = bool(parent_st.st_mode & stat.S_ISVTX)
    if is_sticky and child_uid != uid:
        return None
    try:
        writable = bool(access(parent, os.W_OK))
    except Exception:
        writable = False
    if writable:
        return parent
    return None


def _resolve_executable(
    path: str,
    *,
    uid: int,
    lstat: LstatFn,
    access: AccessFn,
    readlink: ReadlinkFn,
) -> tuple[str, str | None]:
    """Resolve *path* like the kernel and report mutability.

    Returns ``(resolved_path, problem)`` where *problem* is the base
    mutability message without the shared remedy, or ``None`` when the
    requesting user can neither modify nor replace the executable.
    Raises :class:`_UnresolvableExecutable` for symlink overflow, loops,
    or vanished entries.
    """
    try:
        root_st = lstat("/")
    except OSError as exc:
        raise _UnresolvableExecutable(f"cannot stat directory /: {exc}") from exc
    if root_st.st_uid == uid:
        return (
            path,
            "sudo command executable can be replaced by this agent: "
            "directory / is writable by or owned by this agent's user",
        )
    try:
        if bool(access("/", os.W_OK)):
            return (
                path,
                "sudo command executable can be replaced by this agent: "
                "directory / is writable by or owned by this agent's user",
            )
    except Exception:
        pass

    current = posixpath.normpath(path)
    hops = 0
    while True:
        components = [part for part in current.split("/") if part not in ("", ".")]
        if not components:
            raise _UnresolvableExecutable(f"cannot resolve executable {path}")
        resolved_parts: list[str] = []
        final_st: Any | None = None
        final_resolved: str | None = None
        restarted = False
        index = 0
        while index < len(components):
            part = components[index]
            if part == "..":
                if resolved_parts:
                    resolved_parts.pop()
                index += 1
                continue
            cur = "/" + "/".join([*resolved_parts, part])
            try:
                entry_st = lstat(cur)
            except OSError as exc:
                raise _UnresolvableExecutable(f"cannot stat {cur}: {exc}") from exc
            parent = "/" if not resolved_parts else "/" + "/".join(resolved_parts)
            mutable = _mutable_parent_dir(
                parent,
                int(entry_st.st_uid),
                uid=uid,
                lstat=lstat,
                access=access,
            )
            if mutable is not None:
                return (
                    current,
                    "sudo command executable can be replaced by this agent: "
                    f"directory {mutable} is writable by or owned by "
                    "this agent's user",
                )
            if stat.S_ISLNK(int(entry_st.st_mode)):
                hops += 1
                if hops > _MAX_SYMLINK_HOPS:
                    raise _UnresolvableExecutable(
                        f"too many symlink hops resolving {path}"
                    )
                try:
                    target = readlink(cur)
                except OSError as exc:
                    raise _UnresolvableExecutable(
                        f"cannot read link {cur}: {exc}"
                    ) from exc
                if isinstance(target, bytes):
                    target = os.fsdecode(target)
                remaining = components[index + 1 :]
                if target.startswith("/"):
                    new_base = posixpath.normpath(target)
                else:
                    base = "/" if not resolved_parts else "/" + "/".join(resolved_parts)
                    new_base = posixpath.normpath(posixpath.join(base, target))
                if remaining:
                    if new_base == "/":
                        current = "/" + "/".join(remaining)
                    else:
                        current = new_base.rstrip("/") + "/" + "/".join(remaining)
                else:
                    current = new_base
                restarted = True
                break
            resolved_parts.append(part)
            if index == len(components) - 1:
                final_st = entry_st
                final_resolved = cur
            index += 1
        if restarted:
            continue
        if final_st is None or final_resolved is None:
            raise _UnresolvableExecutable(f"cannot resolve executable {path}")
        try:
            writable = bool(access(final_resolved, os.W_OK))
        except Exception:
            writable = False
        if writable:
            return (final_resolved, "sudo command executable is writable by this agent")
        if int(final_st.st_uid) == uid:
            return (
                final_resolved,
                "sudo command executable is owned by this agent's user, "
                "which can make it writable again",
            )
        return (final_resolved, None)


def _executable_mutability_problem(
    path: str,
    *,
    uid: int,
    lstat: LstatFn = os.lstat,
    access: AccessFn = os.access,
    readlink: ReadlinkFn = os.readlink,
) -> str | None:
    """Return why the user can change *path*, or ``None`` when safe."""
    _, problem = _resolve_executable(
        path, uid=uid, lstat=lstat, access=access, readlink=readlink
    )
    return problem


def snapshot_executable(path: str) -> ExecutableSnapshot:
    """Return the SHA-256 snapshot of *path*, or a structured error."""
    location = Path(path)
    if not location.is_absolute():
        return ExecutableSnapshot(
            path=path,
            error_code="unsnapshotshotted_executable",
            message="sudo command executables must be absolute paths",
        )
    try:
        st = location.stat()
    except OSError as exc:
        return ExecutableSnapshot(
            path=path,
            error_code="unsnapshotshotted_executable",
            message=f"cannot snapshot executable: {exc}",
        )
    if not stat.S_ISREG(st.st_mode):
        return ExecutableSnapshot(
            path=path,
            error_code="unsnapshotshotted_executable",
            message="sudo command executable must be a regular file",
        )
    try:
        problem = _executable_mutability_problem(path, uid=os.geteuid())
    except _UnresolvableExecutable as exc:
        return ExecutableSnapshot(
            path=path,
            error_code="unsnapshotshotted_executable",
            message=f"cannot snapshot executable: {exc}",
        )
    if problem is not None:
        return ExecutableSnapshot(
            path=path,
            error_code="agent_writable_executable",
            message=f"{problem}. {_MUTABILITY_REMEDY}",
        )
    try:
        resolved, _ = _resolve_executable(
            path,
            uid=os.geteuid(),
            lstat=os.lstat,
            access=os.access,
            readlink=os.readlink,
        )
    except _UnresolvableExecutable as exc:
        return ExecutableSnapshot(
            path=path,
            error_code="unsnapshotshotted_executable",
            message=f"cannot snapshot executable: {exc}",
        )
    digest = hashlib.sha256()
    try:
        with open(resolved, "rb") as handle:
            for block in iter(lambda: handle.read(_SHA256_CHUNK), b""):
                digest.update(block)
    except OSError as exc:
        return ExecutableSnapshot(
            path=path,
            error_code="unsnapshotshotted_executable",
            message=f"cannot snapshot executable: {exc}",
        )
    return ExecutableSnapshot(path=path, sha256=digest.hexdigest())


def host_facts(
    *,
    platform: str | None = None,
    tcc_probe: TccProbe | None = None,
) -> dict[str, Any]:
    """Return platform facts, including a macOS Full Disk Access probe."""
    plat = sys.platform if platform is None else platform
    if plat != "darwin":
        return {"full_disk_access": None, "platform": plat}
    probe = _default_tcc_probe if tcc_probe is None else tcc_probe
    try:
        probe()
    except PermissionError as exc:
        if exc.errno == errno.EPERM:
            return {"full_disk_access": False, "platform": plat}
        return {"full_disk_access": None, "platform": plat}
    except OSError:
        return {"full_disk_access": None, "platform": plat}
    return {"full_disk_access": True, "platform": plat}


def executable_snapshot_payload(paths: Sequence[str]) -> dict[str, Any]:
    """Return the target-side JSON object for ``sase sudo exec --snapshot``."""
    return {
        "executables": [snapshot_executable(path).to_dict() for path in paths],
        "host_facts": host_facts(),
        "kind": SNAPSHOT_KIND,
        "schema_version": SNAPSHOT_SCHEMA_VERSION,
    }


def tcc_warning(target_payload: Mapping[str, Any] | None) -> str | None:
    """Return the shared Full Disk Access warning, or ``None`` when it does not apply."""
    facts = _snapshot_host_facts(target_payload)
    if facts is None:
        return None
    if facts.get("platform") != "darwin" or facts.get("full_disk_access") is not False:
        return None
    remote = bool(
        target_payload.get("remote") if isinstance(target_payload, Mapping) else False
    )
    if remote:
        host = _target_host_label(target_payload)
        subject = f"SSH sessions on {host} lack Full Disk Access"
        remedy = (
            "Enable System Settings → General → Sharing → Remote Login ⓘ → "
            '"Allow full disk access for remote users" before approving.'
        )
    else:
        subject = "this terminal lacks Full Disk Access"
        remedy = (
            "Enable Full Disk Access for this terminal in System Settings → "
            "Privacy & Security → Full Disk Access before approving."
        )
    return (
        f"macOS TCC: {subject}. Root writes to protected paths "
        '(for example /etc/postfix) will fail with "Operation not permitted". '
        f"{remedy}"
    )


def tcc_failure_hint(
    target_payload: Mapping[str, Any] | None,
    ledger: Sequence[Any] | None,
) -> str | None:
    """Return a successor hint when a darwin sudo ledger shows TCC denials."""
    facts = _snapshot_host_facts(target_payload)
    if facts is None or facts.get("platform") != "darwin":
        return None
    failed_ids = [
        str(entry.get("id"))
        for entry in ledger or ()
        if isinstance(entry, Mapping)
        and entry.get("status") == "failed"
        and "Operation not permitted" in str(entry.get("output_tail") or "")
        and entry.get("id")
    ]
    if not failed_ids:
        return None
    certainty = (
        "is macOS TCC"
        if facts.get("full_disk_access") is False
        else "is likely macOS TCC"
    )
    names = ", ".join(failed_ids)
    return (
        f"Command(s) {names} failed with Operation not permitted. "
        f"This {certainty} (SSH lacks Full Disk Access), not SIP and not a "
        "sase fault. Ask Bryan to enable System Settings → General → Sharing → "
        'Remote Login ⓘ → "Allow full disk access for remote users". '
        "Do not work around this denial."
    )


def _default_tcc_probe() -> None:
    with _TCC_DB.open("rb") as handle:
        handle.read(1)


def _snapshot_host_facts(
    target_payload: Mapping[str, Any] | None,
) -> Mapping[str, Any] | None:
    if not isinstance(target_payload, Mapping):
        return None
    snapshot = target_payload.get("snapshot")
    if not isinstance(snapshot, Mapping):
        return None
    facts = snapshot.get("host_facts")
    return facts if isinstance(facts, Mapping) else None


def _target_host_label(target_payload: Mapping[str, Any] | None) -> str:
    if not isinstance(target_payload, Mapping):
        return "the target"
    requested = target_payload.get("requested_machine")
    host = target_payload.get("host")
    if isinstance(requested, str) and requested.strip():
        return requested.strip()
    if isinstance(host, str) and host.strip():
        return host.strip()
    return "the target"


__all__ = [
    "SNAPSHOT_KIND",
    "SNAPSHOT_SCHEMA_VERSION",
    "ExecutableSnapshot",
    "executable_snapshot_payload",
    "host_facts",
    "snapshot_executable",
    "tcc_failure_hint",
    "tcc_warning",
]
