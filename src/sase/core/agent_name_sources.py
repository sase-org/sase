"""Thin adapter for the core's cached scan of agent name sources.

A name source is an ``agent_meta.json`` or ``done.json`` in an artifact folder,
or a dismissed bundle. The core walks all of them on every scan and parses only
the files that changed since the last one. Deriving names, sessions, clans and
owners from the returned fields stays with the caller.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, NotRequired, TypedDict, cast

from sase.core.paths import sase_home as _sase_home
from sase.core.rust import require_rust_binding


class AgentNameSourceVersion(TypedDict):
    """File identity observed for one source."""

    dev: int | None
    ino: int | None
    size: int
    mtime_ns: int | None
    ctime_ns: int | None


class AgentNameSource(TypedDict):
    """One observed source file.

    ``fields`` and ``nonempty`` come only with ``object``. ``nonempty`` covers
    the whole object, so it can be true when no requested field is present.
    ``unparsed`` means that the core could not decode the JSON: read the file
    with the Python reader and check its version afterwards. ``read_error`` and
    ``unstable`` never mean that the file is missing.
    """

    path: str
    version: AgentNameSourceVersion | None
    status: Literal[
        "missing", "object", "non_object", "unparsed", "read_error", "unstable"
    ]
    nonempty: NotRequired[bool]
    fields: NotRequired[dict[str, Any]]
    message: NotRequired[str]


class AgentNameArtifact(TypedDict):
    """Both name sources of one artifact folder."""

    project_name: str
    workflow_dir: str
    artifact_dir: str
    meta: AgentNameSource
    done: AgentNameSource


class AgentNameSourcesScan(TypedDict):
    """Every name source in walk order, plus what the scan could not read.

    ``signature`` is ``None`` when the scan is incomplete. Never publish names
    from such a scan as fresh.
    """

    artifacts: list[AgentNameArtifact]
    bundles: list[AgentNameSource]
    walk_errors: list[str]
    read_errors: int
    parsed_files: int
    reused_files: int
    signature: str | None


@dataclass(frozen=True)
class AgentNameSourcesRequest:
    """What to scan. Use one request for a scan and for its later recheck."""

    sase_home: Path
    project_aliases: Mapping[str, str]
    fields: tuple[str, ...]

    @classmethod
    def current(
        cls,
        fields: Iterable[str],
        *,
        sase_home: Path | str | None = None,
    ) -> AgentNameSourcesRequest:
        """Build a request for top-level *fields* with today's project aliases."""
        from sase.project_aliases import load_project_alias_map

        home = _sase_home() if sase_home is None else Path(sase_home).expanduser()
        return cls(
            sase_home=home,
            project_aliases=load_project_alias_map(home / "projects"),
            fields=tuple(fields),
        )

    def _to_wire(self) -> dict[str, Any]:
        return {
            "sase_home": str(self.sase_home),
            "project_aliases": dict(self.project_aliases),
            "fields": list(self.fields),
        }


def scan_agent_name_sources(request: AgentNameSourcesRequest) -> AgentNameSourcesScan:
    """Return the requested fields of every name source."""
    rust_scan = require_rust_binding("scan_agent_name_sources")
    return cast(AgentNameSourcesScan, rust_scan(request._to_wire()))


def agent_name_sources_signature(request: AgentNameSourcesRequest) -> str | None:
    """Return the sources' current signature from file stats alone.

    The scan is still current only when both signatures are present and equal.
    """
    rust_signature = require_rust_binding("agent_name_sources_signature")
    signature = rust_signature(request._to_wire())
    return None if signature is None else str(signature)


__all__ = [
    "AgentNameArtifact",
    "AgentNameSource",
    "AgentNameSourceVersion",
    "AgentNameSourcesRequest",
    "AgentNameSourcesScan",
    "agent_name_sources_signature",
    "scan_agent_name_sources",
]
