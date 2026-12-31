"""One complete read of every source that an agent name can come from.

The registry rebuild and the wipe catalog both derive names from the same
files. They take them from the core's cached scan, which parses only the files
that changed since the last one. A scan that could not read something never
comes back from here: a missing name would look like a free one.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
import json
import os
import time
from typing import TYPE_CHECKING, Any

from sase.agent.names._registry_scan_payloads import (
    NAME_SOURCE_FIELDS,
    load_dismissed_suffixes,
)
from sase.core.paths import sase_home

if TYPE_CHECKING:
    from sase.core.agent_name_sources import (
        AgentNameSource,
        AgentNameSourcesRequest,
        AgentNameSourcesScan,
    )

SourceSignature = dict[str, str]

# Another process may delete an agent or replace a file in the middle of a scan.
# The next try reuses everything already parsed, so it only costs the walk.
_SCAN_ATTEMPTS = 4
_SCAN_RETRY_DELAY_SECONDS = 0.1
_MAX_REPORTED_PROBLEMS = 3


class NameSourcesIncompleteError(RuntimeError):
    """Some agent files could not be read, so a missing name proves nothing."""

    def __init__(self, problems: list[str]) -> None:
        self.problems = tuple(problems)
        self.known_entries: dict[str, Any] = {}
        """What the registry file holds. A name in here is certainly taken."""
        shown = "; ".join(problems[:_MAX_REPORTED_PROBLEMS])
        more = len(problems) - _MAX_REPORTED_PROBLEMS
        if more > 0:
            shown += f"; and {more} more"
        super().__init__(
            "cannot tell which agent names are free, because some agent files "
            f"could not be read: {shown}. Make them readable or remove them, "
            "then retry"
        )


class _ChangedDuringReadError(Exception):
    """A file is no longer the one that the scan observed."""


class _NonemptyPayload(dict[str, Any]):
    """A stored object that has none of the requested fields but is not empty.

    ``meta or done`` picks the file that describes an artifact's origin, so the
    truth value must be the whole file's and not the selection's.
    """

    def __bool__(self) -> bool:
        return True


@dataclass(frozen=True, slots=True)
class ArtifactSource:
    """Both name files of one artifact directory. ``None`` means no object."""

    project_name: str
    workflow_name: str
    path: str
    meta: dict[str, Any] | None
    done: dict[str, Any] | None


@dataclass(frozen=True, slots=True)
class BundleSource:
    """One dismissed bundle that holds an object."""

    path: str
    payload: dict[str, Any]


@dataclass(frozen=True)
class NameSources:
    """Every name source in walk order, as one complete scan observed them."""

    artifacts: tuple[ArtifactSource, ...]
    bundles: tuple[BundleSource, ...]
    dismissed_suffixes: frozenset[str]
    signature: SourceSignature | None
    """The versions of the files read, or ``None`` if they cannot be proven."""

    scanned_at_ns: int = 0
    """When the scan began. Any later change may be missing from it."""

    parsed_files: int = 0
    reused_files: int = 0


def scan_name_sources() -> NameSources:
    """Read every name source, or raise :class:`NameSourcesIncompleteError`."""
    from sase.agent.launch_timing import active_launch_timing_recorder

    timer = active_launch_timing_recorder()
    if timer is None:
        return _scan_with_retries()
    with timer.stage("registry_source_scan", full_scans=1):
        sources = _scan_with_retries()
        timer.mark(
            "registry_source_scan_counts",
            parsed_source_files=sources.parsed_files,
            reused_source_files=sources.reused_files,
        )
    return sources


def current_source_signature() -> SourceSignature | None:
    """Return the sources' versions from file stats alone, if provable."""
    from sase.core.agent_name_sources import agent_name_sources_signature

    dismissed = dismissed_agents_version()
    return _signature(agent_name_sources_signature(_request()), dismissed)


def _scan_with_retries() -> NameSources:
    problems: list[str] = []
    for attempt in range(_SCAN_ATTEMPTS):
        if attempt:
            time.sleep(_SCAN_RETRY_DELAY_SECONDS * attempt)
        try:
            return _scan_once()
        except NameSourcesIncompleteError as exc:
            problems = list(exc.problems)
        except _ChangedDuringReadError as exc:
            problems = [f"{exc} keeps changing"]
    raise NameSourcesIncompleteError(problems)


def _scan_once() -> NameSources:
    from sase.core.agent_name_sources import scan_agent_name_sources

    scanned_at_ns = time.time_ns()
    # The version comes first: a dismissal during the scan leaves it outdated.
    dismissed = dismissed_agents_version()
    dismissed_suffixes = frozenset(load_dismissed_suffixes())
    scan = scan_agent_name_sources(_request())
    problems = _scan_problems(scan)
    if problems:
        raise NameSourcesIncompleteError(problems)
    artifacts = []
    for item in scan["artifacts"]:
        meta = _payload(item["meta"])
        done = _payload(item["done"])
        if meta is None and done is None:
            continue
        artifacts.append(
            ArtifactSource(
                project_name=item["project_name"],
                workflow_name=item["workflow_dir"],
                path=item["artifact_dir"],
                meta=meta,
                done=done,
            )
        )
    bundles = [
        BundleSource(source["path"], payload)
        for source in scan["bundles"]
        if (payload := _payload(source)) is not None
    ]
    return NameSources(
        artifacts=tuple(artifacts),
        bundles=tuple(bundles),
        dismissed_suffixes=dismissed_suffixes,
        signature=_signature(scan["signature"], dismissed),
        scanned_at_ns=scanned_at_ns,
        parsed_files=scan["parsed_files"],
        reused_files=scan["reused_files"],
    )


def _request() -> AgentNameSourcesRequest:
    from sase.core.agent_name_sources import AgentNameSourcesRequest

    return AgentNameSourcesRequest.current(NAME_SOURCE_FIELDS, sase_home=sase_home())


def _signature(files: str | None, dismissed: str) -> SourceSignature | None:
    return None if files is None else {"files": files, "dismissed_agents": dismissed}


def dismissed_agents_version() -> str:
    """Return the version of the dismissed-agents file."""
    try:
        stat = os.stat(sase_home() / "dismissed_agents.json")
    except OSError:
        return ""
    return f"{stat.st_ino}:{stat.st_mtime_ns}:{stat.st_size}"


def _scan_problems(scan: AgentNameSourcesScan) -> list[str]:
    problems = list(scan["walk_errors"])
    if scan["read_errors"]:
        problems.extend(
            f"{source['path']}: {source.get('message') or 'it keeps changing'}"
            for source in _files(scan)
            if source["status"] in {"read_error", "unstable"}
        )
    return problems


def _files(scan: AgentNameSourcesScan) -> Iterator[AgentNameSource]:
    for artifact in scan["artifacts"]:
        yield artifact["meta"]
        yield artifact["done"]
    yield from scan["bundles"]


def _payload(source: AgentNameSource) -> dict[str, Any] | None:
    status = source["status"]
    if status == "object":
        fields = source.get("fields") or {}
        if not fields and source.get("nonempty"):
            return _NonemptyPayload()
        return fields
    if status == "unparsed":
        return _read_unparsed(source)
    return None


def _read_unparsed(source: AgentNameSource) -> dict[str, Any] | None:
    """Decode a file with Python's more lenient reader.

    A file that is not JSON for Python either is damaged and names nobody.
    """
    path = source["path"]
    try:
        with open(path, "rb") as file:
            before = _file_version(os.fstat(file.fileno()))
            raw = file.read()
        after = _file_version(os.stat(path))
    except FileNotFoundError as exc:
        raise _ChangedDuringReadError(path) from exc
    except OSError as exc:
        raise NameSourcesIncompleteError([f"{path}: {exc.strerror or exc}"]) from exc
    if not before == after == source["version"]:
        raise _ChangedDuringReadError(path)
    try:
        data = json.loads(raw.decode("utf-8"))
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _file_version(stat: os.stat_result) -> dict[str, int]:
    return {
        "dev": stat.st_dev,
        "ino": stat.st_ino,
        "size": stat.st_size,
        "mtime_ns": stat.st_mtime_ns,
        "ctime_ns": stat.st_ctime_ns,
    }


__all__ = [
    "ArtifactSource",
    "BundleSource",
    "NameSources",
    "NameSourcesIncompleteError",
    "SourceSignature",
    "current_source_signature",
    "dismissed_agents_version",
    "scan_name_sources",
]
