"""Wipe-closure planning for the agent-name wipe pipeline."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sase.agent.names._registry_scan_payloads import owner_identity_names
from sase.agent.names._wipe_payload import (
    payload_outgoing_suffixes,
    read_json_object,
)
from sase.agent.names._wipe_scan import (
    ArtifactRecord,
    BundleRecord,
    WipeCatalog,
    load_wipe_catalog,
)


@dataclass
class WipePlan:
    target_name: str
    artifact_dirs: set[Path] = field(default_factory=set)
    bundle_paths: set[Path] = field(default_factory=set)
    suffixes: set[str] = field(default_factory=set)
    names: set[str] = field(default_factory=set)
    expected_owners: dict[str, dict[str, Any]] = field(default_factory=dict)
    """The owner that each requested name had when the wipe was planned."""

    known_dirs: frozenset[Path] = frozenset()
    """Every agent that existed then. Any other one is new."""


def build_wipe_plan(
    owner: Mapping[str, Any],
    target_name: str,
    *,
    catalog: WipeCatalog | None = None,
) -> WipePlan:
    plan = WipePlan(target_name=target_name)
    plan.names.add(target_name)
    plan.expected_owners[target_name] = dict(owner)
    _seed_owner(plan, owner)

    if catalog is None:
        catalog = load_wipe_catalog()
    plan.known_dirs = catalog.artifact_dirs
    paths = {str(path) for path in plan.artifact_dirs | plan.bundle_paths}
    changed = True
    while changed:
        changed = False
        for artifact_record in catalog.artifacts:
            if (
                _artifact_related(artifact_record, plan, paths)
                and artifact_record.path not in paths
            ):
                paths.add(artifact_record.path)
                _add_artifact_record(plan, artifact_record)
                changed = True
        for bundle_record in catalog.bundles:
            if (
                _bundle_related(bundle_record, plan, paths)
                and bundle_record.path not in paths
            ):
                paths.add(bundle_record.path)
                _add_bundle_record(plan, bundle_record)
                changed = True
    return plan


def merge_wipe_plans(plans: Sequence[WipePlan]) -> WipePlan:
    merged = WipePlan(target_name="batch")
    for plan in plans:
        merged.artifact_dirs.update(plan.artifact_dirs)
        merged.bundle_paths.update(plan.bundle_paths)
        merged.suffixes.update(plan.suffixes)
        merged.names.update(plan.names)
        merged.expected_owners.update(plan.expected_owners)
        if plan.known_dirs is not merged.known_dirs:
            merged.known_dirs |= plan.known_dirs
    return merged


def _seed_owner(plan: WipePlan, owner: Mapping[str, Any]) -> None:
    raw_suffix = owner.get("raw_suffix")
    if isinstance(raw_suffix, str) and raw_suffix:
        plan.suffixes.add(raw_suffix)

    plan.names.update(owner_identity_names(dict(owner), bundle=True))

    artifacts_dir = owner.get("artifacts_dir")
    if isinstance(artifacts_dir, str) and artifacts_dir:
        path = Path(artifacts_dir).expanduser().resolve(strict=False)
        plan.artifact_dirs.add(path)
        meta = read_json_object(path / "agent_meta.json")
        done = read_json_object(path / "done.json")
        plan.names.update(owner_identity_names(meta, done))
        _seed_payload_suffixes(plan, meta)
        _seed_payload_suffixes(plan, done)

    bundle_path = owner.get("bundle_path")
    if isinstance(bundle_path, str) and bundle_path:
        path = Path(bundle_path).expanduser().resolve(strict=False)
        plan.bundle_paths.add(path)
        bundle_payload = read_json_object(path)
        plan.names.update(owner_identity_names(bundle_payload, bundle=True))
        _seed_payload_suffixes(plan, bundle_payload)


def _seed_payload_suffixes(plan: WipePlan, payload: Mapping[str, Any] | None) -> None:
    if payload is None:
        return
    raw_suffix = payload.get("raw_suffix")
    if isinstance(raw_suffix, str) and raw_suffix:
        plan.suffixes.add(raw_suffix)
    plan.suffixes.update(payload_outgoing_suffixes(payload))


def _artifact_related(record: ArtifactRecord, plan: WipePlan, paths: set[str]) -> bool:
    return (
        record.path in paths
        or record.suffix in plan.suffixes
        or bool(record.names & plan.names)
        or bool(record.relation_refs & plan.suffixes)
    )


def _bundle_related(record: BundleRecord, plan: WipePlan, paths: set[str]) -> bool:
    return (
        record.path in paths
        or (record.raw_suffix is not None and record.raw_suffix in plan.suffixes)
        or bool(record.names & plan.names)
        or bool(record.relation_refs & plan.suffixes)
    )


def _add_artifact_record(plan: WipePlan, record: ArtifactRecord) -> None:
    plan.artifact_dirs.add(Path(record.path))
    plan.suffixes.add(record.suffix)
    plan.suffixes.update(record.outgoing_suffixes)
    plan.names.update(record.names)


def _add_bundle_record(plan: WipePlan, record: BundleRecord) -> None:
    plan.bundle_paths.add(Path(record.path))
    if record.raw_suffix:
        plan.suffixes.add(record.raw_suffix)
    plan.suffixes.update(record.outgoing_suffixes)
    plan.names.update(record.names)
