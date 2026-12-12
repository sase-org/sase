"""Read and write the durable escalation ancestry on ``agent_meta.json``."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass
import json
from pathlib import Path
from typing import Any

ESCALATION_LINEAGE_ENV = "SASE_ESCALATION_LINEAGE_JSON"


@dataclass(frozen=True, slots=True)
class EscalationLineage:
    """The incident and rung ancestry inherited by an escalation successor."""

    incident_id: str
    trigger: str
    from_rung: str
    to_rung: str
    predecessor: str


def read_escalation_lineage(artifacts_dir: str | Path) -> EscalationLineage | None:
    """Read valid escalation lineage from one agent's metadata."""
    try:
        raw_meta = json.loads(
            (Path(artifacts_dir) / "agent_meta.json").read_text(encoding="utf-8")
        )
    except (FileNotFoundError, json.JSONDecodeError, OSError, UnicodeError):
        return None
    if not isinstance(raw_meta, Mapping):
        return None
    return escalation_lineage_from_mapping(raw_meta.get("escalation_lineage"))


def escalation_lineage_from_mapping(raw: object) -> EscalationLineage | None:
    """Parse one lineage value without trusting malformed artifact metadata."""
    if not isinstance(raw, Mapping):
        return None
    fields = ("incident_id", "trigger", "from_rung", "to_rung", "predecessor")
    values = {key: raw.get(key) for key in fields}
    if not all(isinstance(value, str) and value.strip() for value in values.values()):
        return None
    return EscalationLineage(
        **{key: str(value).strip() for key, value in values.items()}
    )


def write_escalation_lineage(
    artifacts_dir: str | Path,
    lineage: EscalationLineage,
) -> None:
    """Persist the lineage using the runner's normal agent-meta writer."""
    from sase.axe.run_agent_helpers import update_meta_fields

    update_meta_fields(str(artifacts_dir), {"escalation_lineage": asdict(lineage)})


__all__ = [
    "ESCALATION_LINEAGE_ENV",
    "EscalationLineage",
    "escalation_lineage_from_mapping",
    "read_escalation_lineage",
    "write_escalation_lineage",
]
