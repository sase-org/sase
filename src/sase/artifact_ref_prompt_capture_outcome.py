"""Say, at launch, where each captured ``@file`` reference can end up.

This previews the gate that publication applies later
(:mod:`sase.agents_sync.prompt_archive.capture_gate`). It is advice only: it
never authorizes anything, and any failure reports that the file stays local.
"""

from __future__ import annotations

from collections.abc import Sequence
import logging
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from sase.agents_sync.prompt_archive.capture_gate import CaptureVerdict
    from sase.core.prompt_artifact_staging import PromptArtifactRecord

log = logging.getLogger(__name__)

_LOCAL = "stays on this machine"
_UNDECIDED = f"{_LOCAL}: could not be checked"


def capture_outcomes(
    records: Sequence[dict[str, object]], workspace: Path
) -> list[str]:
    """Return one ``publishable: ...`` or ``stays on this machine: ...`` per record."""

    try:
        return _capture_outcomes(records, workspace)
    except Exception:  # noqa: BLE001 - a notice must never stop a launch.
        log.debug("Could not preview prompt capture outcomes", exc_info=True)
        return [_UNDECIDED for _record in records]


def _capture_outcomes(
    records: Sequence[dict[str, object]], workspace: Path
) -> list[str]:
    from sase.agents_sync.prompt_archive.capture_gate import CaptureGate

    # With no destination, only bytes that are already public can pass. The
    # sidecar is resolved and probed only when some file is left over.
    gate = CaptureGate(None)
    staging_root = workspace / ".sase" / "artifacts"
    verdicts = [
        gate.decide_record(
            cast("PromptArtifactRecord", record),
            staging_root / str(record.get("pool_relpath")),
        )
        for record in records
    ]
    destination = (
        None
        if all(verdict.publishable for verdict in verdicts)
        else _destination_outcome(workspace)
    )
    return [_outcome(verdict, destination) for verdict in verdicts]


def _outcome(verdict: CaptureVerdict, destination: str | None) -> str:
    if verdict.publishable:
        source = (
            "another repository"
            if verdict.evidence is None
            else verdict.evidence.origin_url.split("://", 1)[-1].split("/", 1)[-1]
        )
        return f"publishable: already public in {source}"
    return destination or f"{_LOCAL}: {verdict.reason}"


def _destination_outcome(workspace: Path) -> str | None:
    """Return the outcome the sidecar alone settles, or ``None`` when it does not."""

    try:
        from sase.agents_sync.commit_publication import resolve_publication_project_key
        from sase.agents_sync.prompt_archive.capture_gate import CaptureGate
        from sase.agents_sync.targets import resolve_sync_targets

        project_key = resolve_publication_project_key(workspace)
        if project_key is None:
            return f"{_LOCAL}: no agents sidecar"
        selection = resolve_sync_targets((project_key,))
        if len(selection.targets) != 1:
            failed = any(outcome.error for outcome in selection.outcomes)
            return None if failed else f"{_LOCAL}: no agents sidecar"
        if CaptureGate(selection.targets[0].remote_url).destination_is_private():
            return "publishable: the agents sidecar is private"
    except Exception:  # noqa: BLE001 - an unresolved sidecar is not private.
        log.debug("Could not resolve the agents sidecar for a notice", exc_info=True)
    return None


__all__ = ["capture_outcomes"]
