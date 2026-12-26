"""Recovery activation shared by the epic recovery scheduler jobs.

A recovery claim publishes only while the project's bead store holds an
enabled recovery activation. ``epic_liveness`` and ``epic_rearm`` both read
the activation here. An absent activation is armed create-if-absent, and the
caller launches nothing for that project on the arming pass.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from sase.bead._stranded_facts_members import epoch
from sase.bead.background_store import (
    schedule_beads_sidecar_convergence,
    writable_bead_store_for_machine,
)
from sase.bead.recovery import (
    RecoveryPublicationResult,
    publish_recovery_activation_in_store,
)
from sase.core.recovery_facade import (
    RECOVERY_STATE_ABSENT,
    RecoveryStoreInspect,
    inspect_recovery_store,
)

type ProjectActivation = tuple[RecoveryStoreInspect | None, bool, str | None]
"""``(inspected, newly_armed, error)``; ``inspected`` is set only when usable."""


def _activation_request(project: str, now: float) -> dict[str, str]:
    armed_at = datetime.fromtimestamp(now, tz=UTC).isoformat(timespec="seconds")
    return {"project_id": project, "armed_at": armed_at}


def _arm_project(project: str, *, now: float) -> RecoveryPublicationResult:
    """Publish a create-if-absent activation through the machine-owned store."""

    with writable_bead_store_for_machine(
        project,
        workflow="epic_recovery_activation",
        holder="epic-recovery",
        prefer_existing_claim=True,
    ) as store:
        result = publish_recovery_activation_in_store(
            store.beads_dir,
            _activation_request(project, now),
            operation_context=store.context,
        )
        if result.published or result.local_winner:
            schedule_beads_sidecar_convergence(project)
        return result


def project_activation(
    project: str,
    beads_dir: Path | None,
    *,
    now: float,
    unavailable_reason: str | None = None,
) -> ProjectActivation:
    """Read *project*'s activation, arming an absent one.

    Returns the inspected store when recovery is enabled, ``newly_armed``
    when this call armed it (launch nothing this pass), or an error string.
    An absent activation next to existing claims is an error, never re-armed.
    """

    if beads_dir is None:
        return None, False, unavailable_reason or "bead store is unavailable"
    try:
        inspected = inspect_recovery_store(str(beads_dir), project)
    except Exception as exc:  # noqa: BLE001 - isolate one damaged project.
        return None, False, f"recovery store inspection failed: {exc}"

    activation_state = inspected.activation
    if activation_state.state == RECOVERY_STATE_ABSENT:
        if inspected.claims:
            return (
                None,
                False,
                "activation is absent while recovery claims exist; refusing to re-arm",
            )
        try:
            published = _arm_project(project, now=now)
        except Exception as exc:  # noqa: BLE001 - later projects still run.
            return None, False, f"recovery activation publication failed: {exc}"
        if not published.launch_permit or published.activation is None:
            detail = published.diagnostic or published.reason
            return None, False, f"recovery activation was not confirmed: {detail}"
        return None, True, None

    activation = activation_state.activation
    if activation_state.stored_project_id:
        return (
            None,
            False,
            "recovery is disabled: its records still name the old project key "
            f"{activation_state.stored_project_id}; if this project was renamed, "
            "run 'sase bead doctor --fix-recovery-identity' in it",
        )
    if not activation_state.recovery_enabled or activation is None:
        detail = activation_state.diagnostic or activation_state.state
        return None, False, f"recovery is disabled: {detail}"
    if activation.project_id != project:
        return None, False, "recovery activation project identity does not match store"
    if epoch(activation.armed_at) is None:
        return None, False, "recovery activation cutoff has an invalid timestamp"
    return inspected, False, None


__all__ = ["ProjectActivation", "project_activation"]
