"""Identity-only wait and bare-wait wire dataclasses for the agent scan.

Split out of :mod:`sase.core.agent_scan_wire_markers` to keep each module
under the 500-line cap. The scanner projects ``wait_identity_targets``
from ``wait_for_artifacts`` records with a non-empty ``artifact_dir``,
and ``bare_wait`` from an explicit record or
``batch_predecessor_context``. The per-file marker projections that
carry the fields live in :mod:`sase.core.agent_scan_wire_markers`;
import that module for the stable import path.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any


_WAIT_IDENTITY_TARGETS_MAX_ENTRIES = 64
_BARE_WAIT_RULES = frozenset({"previous_prompt", "latest_named"})
_BARE_WAIT_RULE_PREVIOUS_PROMPT = "previous_prompt"


@dataclass(frozen=True)
class WaitIdentityTargetWire:
    """One identity-only wait target, projected for TUI display.

    ``artifact_dir`` is required and non-empty. Optional label fields are
    omitted when absent.
    """

    artifact_dir: str = ""
    name: str | None = None
    requested: str | None = None
    target: str | None = None
    project_name: str | None = None
    timestamp: str | None = None


@dataclass(frozen=True)
class BareWaitWire:
    """Immutable provenance for a bare ``%wait``.

    ``rule`` is ``previous_prompt`` or ``latest_named``. At least one of
    ``name`` / ``artifact_dir`` is present. Unknown rules are dropped.
    """

    rule: str = ""
    name: str | None = None
    artifact_dir: str | None = None
    project_name: str | None = None
    timestamp: str | None = None


def _trimmed_nonempty(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None


def _history_only(item: Mapping[str, Any]) -> bool:
    history_only = item.get("history_only")
    return history_only is True or history_only == 1


def _target_from_compact(item: object) -> WaitIdentityTargetWire | None:
    if isinstance(item, WaitIdentityTargetWire):
        return item if item.artifact_dir.strip() else None
    if not isinstance(item, Mapping):
        return None
    artifact_dir = _trimmed_nonempty(item.get("artifact_dir"))
    if artifact_dir is None:
        return None
    return WaitIdentityTargetWire(
        artifact_dir=artifact_dir,
        name=_trimmed_nonempty(item.get("name")),
        requested=_trimmed_nonempty(item.get("requested")),
        target=_trimmed_nonempty(item.get("target")),
        project_name=_trimmed_nonempty(item.get("project_name")),
        timestamp=_trimmed_nonempty(item.get("timestamp")),
    )


def _target_from_record(item: object) -> WaitIdentityTargetWire | None:
    if not isinstance(item, Mapping):
        return None
    if _history_only(item):
        return None
    return _target_from_compact(item)


def _first_wins(
    targets: Iterable[WaitIdentityTargetWire],
) -> list[WaitIdentityTargetWire]:
    seen: set[str] = set()
    result: list[WaitIdentityTargetWire] = []
    for target in targets:
        if target.artifact_dir in seen:
            continue
        seen.add(target.artifact_dir)
        result.append(target)
        if len(result) >= _WAIT_IDENTITY_TARGETS_MAX_ENTRIES:
            break
    return result


def wait_identity_targets_from_value(
    value: object,
) -> list[WaitIdentityTargetWire]:
    """Coerce an explicit compact ``wait_identity_targets`` list; never raises."""
    if not isinstance(value, list):
        return []
    return _first_wins(
        target for item in value if (target := _target_from_compact(item)) is not None
    )


def _wait_identity_targets_from_records(
    artifacts: object = None,
) -> list[WaitIdentityTargetWire]:
    """Derive identity targets from ``wait_for_artifacts``; never raises."""
    if not isinstance(artifacts, list):
        return []
    return _first_wins(
        target
        for item in artifacts
        if (target := _target_from_record(item)) is not None
    )


def wait_identity_targets_from_payload(
    payload: Mapping[str, Any] | None,
) -> list[WaitIdentityTargetWire]:
    """Prefer an explicit compact field, else derive from identity records."""
    if payload is None:
        return []
    if "wait_identity_targets" in payload:
        return wait_identity_targets_from_value(payload.get("wait_identity_targets"))
    return _wait_identity_targets_from_records(payload.get("wait_for_artifacts"))


def _bare_wait_from_fields(
    *,
    rule: str,
    name: str | None,
    artifact_dir: str | None,
    project_name: str | None,
    timestamp: str | None,
) -> BareWaitWire | None:
    if rule not in _BARE_WAIT_RULES:
        return None
    if name is None and artifact_dir is None:
        return None
    return BareWaitWire(
        rule=rule,
        name=name,
        artifact_dir=artifact_dir,
        project_name=project_name,
        timestamp=timestamp,
    )


def bare_wait_from_value(value: object) -> BareWaitWire | None:
    """Coerce an explicit compact ``bare_wait`` object; never raises."""
    if isinstance(value, BareWaitWire):
        return _bare_wait_from_fields(
            rule=value.rule.strip(),
            name=_trimmed_nonempty(value.name),
            artifact_dir=_trimmed_nonempty(value.artifact_dir),
            project_name=_trimmed_nonempty(value.project_name),
            timestamp=_trimmed_nonempty(value.timestamp),
        )
    if not isinstance(value, Mapping):
        return None
    rule = _trimmed_nonempty(value.get("rule"))
    if rule is None:
        return None
    return _bare_wait_from_fields(
        rule=rule,
        name=_trimmed_nonempty(value.get("name")),
        artifact_dir=_trimmed_nonempty(value.get("artifact_dir")),
        project_name=_trimmed_nonempty(value.get("project_name")),
        timestamp=_trimmed_nonempty(value.get("timestamp")),
    )


def _bare_wait_from_predecessor(value: object) -> BareWaitWire | None:
    if not isinstance(value, Mapping):
        return None
    return _bare_wait_from_fields(
        rule=_BARE_WAIT_RULE_PREVIOUS_PROMPT,
        name=_trimmed_nonempty(value.get("name")),
        artifact_dir=_trimmed_nonempty(value.get("artifact_dir")),
        project_name=_trimmed_nonempty(value.get("project_name")),
        timestamp=_trimmed_nonempty(value.get("timestamp")),
    )


def bare_wait_from_payload(payload: Mapping[str, Any] | None) -> BareWaitWire | None:
    """Prefer an explicit ``bare_wait``, else synthesize from predecessor context."""
    if payload is None:
        return None
    if "bare_wait" in payload:
        return bare_wait_from_value(payload.get("bare_wait"))
    return _bare_wait_from_predecessor(payload.get("batch_predecessor_context"))


__all__ = [
    "BareWaitWire",
    "WaitIdentityTargetWire",
    "bare_wait_from_payload",
    "bare_wait_from_value",
    "wait_identity_targets_from_payload",
    "wait_identity_targets_from_value",
]
