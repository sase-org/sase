"""Filesystem catalog scan for the agent-name wipe pipeline."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import cached_property
import os
from pathlib import Path
from typing import Any

from sase.agent.names._registry_scan_payloads import (
    RELATION_FIELDS,
    agent_session_from_payload,
    owner_identity_names,
)
from sase.agent.names._registry_sources import NameSources, scan_name_sources
from sase.agent.names._wipe_payload import payload_outgoing_suffixes


# Records keep plain strings. A catalog has over 100,000 of them, and building and
# hashing as many Path objects takes seconds.
@dataclass
class ArtifactRecord:
    path: str
    suffix: str
    project_name: str | None
    names: set[str] = field(default_factory=set)
    relation_refs: set[str] = field(default_factory=set)
    outgoing_suffixes: set[str] = field(default_factory=set)
    sessions: set[str] = field(default_factory=set)


@dataclass
class BundleRecord:
    path: str
    raw_suffix: str | None
    names: set[str] = field(default_factory=set)
    relation_refs: set[str] = field(default_factory=set)
    outgoing_suffixes: set[str] = field(default_factory=set)
    sessions: set[str] = field(default_factory=set)
    artifacts_dir: str | None = None


@dataclass(frozen=True)
class WipeCatalog:
    artifacts: tuple[ArtifactRecord, ...]
    bundles: tuple[BundleRecord, ...]

    @cached_property
    def artifact_dirs(self) -> frozenset[Path]:
        """Every agent that existed when the catalog was read."""
        return frozenset(Path(record.path) for record in self.artifacts)


def load_wipe_catalog(
    identity: Any | None = None, *, sources: NameSources | None = None
) -> WipeCatalog:
    """Read every artifact and bundle that a wipe could reach.

    *sources* is a scan that the caller has just made for the same wipe.

    Raises:
        NameSourcesIncompleteError: If some agent files cannot be read. One of
            them could belong to the agent being replaced.
    """
    from sase.agent.names._session_owners import (
        resolve_scan_identity as _resolve_scan_identity,
    )

    resolved_identity = _resolve_scan_identity(identity)
    if sources is None:
        sources = scan_name_sources()
    return WipeCatalog(
        artifacts=tuple(_scan_artifacts(resolved_identity, sources)),
        bundles=tuple(_scan_bundles(resolved_identity, sources)),
    )


def _scan_artifacts(identity: Any, sources: NameSources) -> list[ArtifactRecord]:
    from sase.agent.names._session_owners import (
        localized_session_for_scan as _localized_session,
    )

    resolve = _PathResolver()
    return [
        ArtifactRecord(
            path=resolve(source.path),
            suffix=os.path.basename(source.path),
            project_name=source.project_name,
            names=owner_identity_names(source.meta, source.done),
            relation_refs=_payload_relation_refs(source.meta)
            | _payload_relation_refs(source.done),
            outgoing_suffixes=payload_outgoing_suffixes(source.meta)
            | payload_outgoing_suffixes(source.done),
            sessions=_localized_session(
                agent_session_from_payload(source.meta),
                source.meta,
                identity,
            ),
        )
        for source in sources.artifacts
    ]


def _scan_bundles(identity: Any, sources: NameSources) -> list[BundleRecord]:
    from sase.agent.names._session_owners import (
        localized_session_for_scan as _localized_session,
    )

    resolve = _PathResolver()
    records: list[BundleRecord] = []
    for source in sources.bundles:
        payload = source.payload
        raw_suffix = payload.get("raw_suffix")
        artifacts_dir = payload.get("artifacts_dir")
        records.append(
            BundleRecord(
                path=resolve(source.path),
                raw_suffix=raw_suffix if isinstance(raw_suffix, str) else None,
                names=owner_identity_names(payload, bundle=True),
                relation_refs=_payload_relation_refs(payload),
                outgoing_suffixes=payload_outgoing_suffixes(payload),
                sessions=_localized_session(
                    agent_session_from_payload(payload),
                    payload,
                    identity,
                ),
                artifacts_dir=artifacts_dir
                if isinstance(artifacts_dir, str) and artifacts_dir
                else None,
            )
        )
    return records


class _PathResolver:
    """Resolve many siblings while following their shared parents only once."""

    def __init__(self) -> None:
        self._parents: dict[str, str] = {}

    def __call__(self, path: str) -> str:
        if os.path.islink(path):
            return str(Path(path).resolve(strict=False))
        parent, name = os.path.split(path)
        resolved = self._parents.get(parent)
        if resolved is None:
            resolved = str(Path(parent).resolve(strict=False))
            self._parents[parent] = resolved
        return os.path.join(resolved, name)


def _payload_relation_refs(payload: Mapping[str, Any] | None) -> set[str]:
    if not payload:
        return set()
    return {
        value
        for key in RELATION_FIELDS
        if isinstance((value := payload.get(key)), str) and value
    }
