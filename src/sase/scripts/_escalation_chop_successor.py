"""Locate the live head of an escalation chain and detect lost successors."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from sase.scripts._escalation_chop_common import (
    SETTLEMENT_GRACE_SECONDS,
    incident_anchor,
)


def successor_is_lost(successor: Any, incident: dict[str, Any], *, now: float) -> bool:
    if getattr(successor, "is_done", False):
        return False
    artifacts_dir = str(getattr(successor, "artifacts_dir", "") or "")
    if artifacts_dir and (Path(artifacts_dir) / "done.json").exists():
        return False
    if artifacts_dir:
        try:
            meta_raw = json.loads(
                (Path(artifacts_dir) / "agent_meta.json").read_text(encoding="utf-8")
            )
        except (FileNotFoundError, json.JSONDecodeError, OSError, UnicodeError):
            meta_raw = {}
        if isinstance(meta_raw, dict) and artifacts_dir:
            try:
                from sase.agent.names._common import is_process_alive

                if bool(is_process_alive(meta_raw, Path(artifacts_dir))):
                    return False
            except Exception:  # noqa: BLE001 - fall through to the grace check.
                pass
    anchor = incident_anchor(incident)
    if anchor is None or now - anchor < SETTLEMENT_GRACE_SECONDS:
        return False
    return True


def _named_from_artifacts(artifacts_dir: str) -> Any | None:
    from sase.agent.names._common import NamedAgent

    root = Path(artifacts_dir)
    try:
        meta_raw = json.loads((root / "agent_meta.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError, UnicodeError):
        meta_raw = {}
    name = meta_raw.get("name") if isinstance(meta_raw, dict) else None
    if not isinstance(name, str) or not name.strip():
        return None
    done_path = root / "done.json"
    is_done = done_path.exists()
    outcome: str | None = None
    if is_done:
        try:
            done_raw = json.loads(done_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError, OSError, UnicodeError):
            done_raw = {}
        if isinstance(done_raw, dict):
            raw_outcome = done_raw.get("outcome")
            outcome = raw_outcome if isinstance(raw_outcome, str) else None
    return NamedAgent(
        name=name.strip(),
        artifacts_dir=str(root),
        is_done=is_done,
        outcome=outcome,
    )


def _find_newer_lineage_member(incident_id: str, after_dir_name: str) -> Any | None:
    from sase.agent.escalation_lineage import read_escalation_lineage
    from sase.agent.names._lookup_artifacts import iter_ace_run_artifact_dirs

    best: Any | None = None
    best_key = after_dir_name
    try:
        candidates = iter_ace_run_artifact_dirs()
    except Exception:  # noqa: BLE001 - chain following is best-effort.
        return None
    for candidate in candidates:
        try:
            key = Path(candidate).name
        except Exception:  # noqa: BLE001 - skip an unreadable candidate path.
            continue
        if key <= best_key:
            continue
        try:
            lineage = read_escalation_lineage(str(candidate))
        except Exception:  # noqa: BLE001 - skip an unreadable candidate.
            continue
        if lineage is None or lineage.incident_id != incident_id:
            continue
        named = _named_from_artifacts(str(candidate))
        if named is None:
            continue
        best = named
        best_key = key
    return best


def resolve_chain_head(incident: dict[str, Any], successor: Any) -> Any:
    incident_id = str(incident.get("incident_id") or "")
    if not incident_id or successor is None:
        return successor
    current = successor
    seen: set[str] = set()
    for _ in range(8):
        key = str(getattr(current, "artifacts_dir", "") or "") or getattr(
            current, "name", ""
        )
        if key in seen:
            break
        seen.add(key)
        try:
            from sase.agent.escalation_lineage import read_escalation_lineage

            lineage = read_escalation_lineage(
                str(getattr(current, "artifacts_dir", "") or "")
            )
        except Exception:  # noqa: BLE001 - reconcile on the current member.
            break
        if lineage is None or lineage.incident_id != incident_id:
            break
        if not bool(getattr(current, "is_done", False)):
            break
        try:
            after = Path(str(getattr(current, "artifacts_dir", "") or "")).name
        except Exception:  # noqa: BLE001 - reconcile on the current member.
            break
        try:
            newer = _find_newer_lineage_member(incident_id, after)
        except Exception:  # noqa: BLE001 - reconcile on the current member.
            break
        if newer is None:
            break
        current = newer
    return current
