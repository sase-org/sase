"""Record which bead an agent turn was launched for.

``agent_meta.json`` holds two fields for the rule that names the agents a
bead's cancel stops (``bead/cancel`` in ``sase-core``):

- ``launch_bead_id``: the bead the work was launched for. ``bead_id`` instead
  means the turn is *assigned* to the bead and drives claims and reminders, so
  most members of a research swarm have only this field.
- ``launch_bead_close_event``: the close already in force on that bead when it
  was launched, so launching on a canceled bead on purpose is not undone.

For a planned task swarm, ``swarm_owner`` travels with those fields. It names
the member that can return the launch bead, even on retries and later turns.

``follows`` lists the beads whose changes the turn hears about without being
assigned to them (``sase.assigned_bead``). A swarm launch sets it for every
member except the owner. It is recorded and never inferred: a coder also has a
launch bead without an assigned one, and it works for the owner.

``sase bead work``, launch admission and strand recovery settle them when the
launch begins and pass them to the runner in the environment. The runner takes
them out again at boot, so an agent it launches for other work never inherits
them, and every later turn of the same session copies them from the turn before
it. An agent that takes on a bead while it runs (``sase bob claim``) records it in
:func:`sase.agent.bead_binding.bind_turn_bead`.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Iterable, Mapping, MutableMapping
from pathlib import Path
from typing import Any

from sase.assigned_bead import FOLLOWS_FIELD, followed_bead_ids

LAUNCH_BEAD_ID_FIELD = "launch_bead_id"
LAUNCH_BEAD_CLOSE_EVENT_FIELD = "launch_bead_close_event"
SWARM_OWNER_FIELD = "swarm_owner"
SASE_LAUNCH_BEAD_ID_ENV = "SASE_LAUNCH_BEAD_ID"
SASE_LAUNCH_BEAD_CLOSE_EVENT_ENV = "SASE_LAUNCH_BEAD_CLOSE_EVENT"
_SWARM_OWNER_ENV = "SASE_SWARM_OWNER"
#: Comma-separated. Bead IDs never contain a comma.
_FOLLOWS_ENV = "SASE_LAUNCH_FOLLOWS"

_logger = logging.getLogger(__name__)


def launch_bead_env(
    bead_id: str,
    close_event: str | None = None,
    *,
    swarm_owner: str | None = None,
    follows: Iterable[str] = (),
) -> dict[str, str]:
    """Return the environment that tells a runner which bead it was launched for."""
    return _env(_fields(bead_id, close_event, swarm_owner, list(follows)))


def continued_launch_bead_env(
    meta: Mapping[str, Any], *, include_swarm_owner: bool = True
) -> dict[str, str]:
    """Return the environment for a process that continues *meta*'s turn."""
    fields = _recorded_fields(meta)
    if not include_swarm_owner:
        fields.pop(SWARM_OWNER_FIELD, None)
    return _env(fields)


def relaunched_launch_bead_env(meta: Mapping[str, Any], project: str) -> dict[str, str]:
    """Return the environment for a restart of *meta*'s agent.

    A person's restart is a launch on purpose, so it takes the bead as it is
    now. An automatic one continues the old launch and stays subject to a
    cancel that came after it.
    """
    from sase.bead.changes.origin import resolve_bead_event_origin

    fields = _recorded_fields(meta)
    if fields and resolve_bead_event_origin() == "human":
        refreshed = assigned_launch_bead_fields(
            fields[LAUNCH_BEAD_ID_FIELD], project, deliberate=True
        )
        fields.pop(LAUNCH_BEAD_CLOSE_EVENT_FIELD, None)
        fields.update(refreshed)
    return _env(fields)


def handed_over_launch_bead_env(env: Mapping[str, str]) -> dict[str, str]:
    """Return the launch bead that *env* tells this ``sase run`` to pass on.

    Only a strand recovery hands one over, and its lineage in the environment
    says so. Without that, a launch bead there is an ancestor's.
    """
    from sase.agent.escalation_lineage import ESCALATION_LINEAGE_ENV

    if not env.get(ESCALATION_LINEAGE_ENV):
        return {}
    return _env(launch_bead_fields_from_env(env))


def assigned_launch_bead_fields(
    bead_id: str, project: str, *, deliberate: bool
) -> dict[str, str]:
    """Return the fields for a launch on *bead_id* in *project* right now.

    *deliberate* is explained at :func:`launch_close_events`.
    """
    from sase.bead.store_locator import canonical_beads_dir_for_project

    try:
        beads_dir = canonical_beads_dir_for_project(project)
    except (OSError, RuntimeError, ValueError):
        beads_dir = None
    events = (
        {}
        if beads_dir is None
        else launch_close_events(beads_dir, [bead_id], deliberate=deliberate)
    )
    return _fields(bead_id, events.get(bead_id))


def launch_close_events(
    beads_dir: Path | str, bead_ids: Iterable[str], *, deliberate: bool
) -> dict[str, str]:
    """Return the close event to record for each of *bead_ids* that has one.

    A bead that is closed has one. A bead that is still open under a canceled
    one has none unless the launch is *deliberate*: a person who launches it by
    hand means it, but SASE launching it must stay covered by that cancel.

    Read this when the launch begins. A cancel that lands while the launch runs
    has to stop it, so it must not count as known.

    Takes full bead IDs. An unreadable store gives no events and never fails
    the launch: that only matters for a launch on a bead that is closed already.
    """
    from sase.core.rust import require_rust_binding

    wanted = list(bead_ids)
    try:
        binding = require_rust_binding("bead_launch_close_events")
        events = dict(binding(str(beads_dir), wanted))
        if deliberate:
            from sase.agent.bead_cancel import covering_close_events

            still_open = [bead_id for bead_id in wanted if bead_id not in events]
            events.update(covering_close_events(beads_dir, still_open))
        return events
    except Exception:  # noqa: BLE001 - a launch must not depend on this read.
        _logger.warning(
            "Could not read how launch beads are closed in %s", beads_dir, exc_info=True
        )
        return {}


def launch_bead_fields_from_env(env: Mapping[str, str]) -> dict[str, Any]:
    """Return the launch-bead fields a runner booted with *env* would record."""
    return _fields(
        env.get(SASE_LAUNCH_BEAD_ID_ENV),
        env.get(SASE_LAUNCH_BEAD_CLOSE_EVENT_ENV),
        env.get(_SWARM_OWNER_ENV),
        env.get(_FOLLOWS_ENV, "").split(","),
    )


def known_close_event(artifacts_dir: Path | str) -> str | None:
    """Return the close that the turn in *artifacts_dir* was launched in spite of."""
    from sase.axe.agent_meta import read_live_agent_meta

    meta = read_live_agent_meta(artifacts_dir)
    return _recorded_fields(meta).get(LAUNCH_BEAD_CLOSE_EVENT_FIELD)


def consume_launch_bead_env() -> dict[str, Any]:
    """Take the launch-bead fields out of this process's environment."""
    return _fields(
        os.environ.pop(SASE_LAUNCH_BEAD_ID_ENV, None),
        os.environ.pop(SASE_LAUNCH_BEAD_CLOSE_EVENT_ENV, None),
        os.environ.pop(_SWARM_OWNER_ENV, None),
        os.environ.pop(_FOLLOWS_ENV, "").split(","),
    )


def scrub_launch_bead_env(env: MutableMapping[str, str]) -> None:
    """Remove an ambient launch bead from *env*."""
    env.pop(SASE_LAUNCH_BEAD_ID_ENV, None)
    env.pop(SASE_LAUNCH_BEAD_CLOSE_EVENT_ENV, None)
    env.pop(_SWARM_OWNER_ENV, None)
    env.pop(_FOLLOWS_ENV, None)


def _recorded_fields(meta: Mapping[str, Any]) -> dict[str, Any]:
    """Return the launch-bead fields *meta* has, or nothing without a bead."""
    return _fields(
        meta.get(LAUNCH_BEAD_ID_FIELD),
        meta.get(LAUNCH_BEAD_CLOSE_EVENT_FIELD),
        meta.get(SWARM_OWNER_FIELD),
        meta.get(FOLLOWS_FIELD),
    )


def _fields(
    bead_id: object,
    close_event: object,
    swarm_owner: object = None,
    follows: object = None,
) -> dict[str, Any]:
    bead = _clean(bead_id)
    if bead is None:
        return {}
    event = _clean(close_event)
    owner = _clean(swarm_owner)
    followed = followed_bead_ids(follows)
    return {
        LAUNCH_BEAD_ID_FIELD: bead,
        **({LAUNCH_BEAD_CLOSE_EVENT_FIELD: event} if event else {}),
        **({SWARM_OWNER_FIELD: owner} if owner else {}),
        **({FOLLOWS_FIELD: followed} if followed else {}),
    }


def _env(fields: Mapping[str, Any]) -> dict[str, str]:
    names = {
        LAUNCH_BEAD_ID_FIELD: SASE_LAUNCH_BEAD_ID_ENV,
        LAUNCH_BEAD_CLOSE_EVENT_FIELD: SASE_LAUNCH_BEAD_CLOSE_EVENT_ENV,
        SWARM_OWNER_FIELD: _SWARM_OWNER_ENV,
        FOLLOWS_FIELD: _FOLLOWS_ENV,
    }
    return {
        names[field]: value if isinstance(value, str) else ",".join(value)
        for field, value in fields.items()
    }


def _clean(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


__all__ = [
    "LAUNCH_BEAD_CLOSE_EVENT_FIELD",
    "LAUNCH_BEAD_ID_FIELD",
    "SASE_LAUNCH_BEAD_CLOSE_EVENT_ENV",
    "SASE_LAUNCH_BEAD_ID_ENV",
    "SWARM_OWNER_FIELD",
    "assigned_launch_bead_fields",
    "consume_launch_bead_env",
    "continued_launch_bead_env",
    "handed_over_launch_bead_env",
    "known_close_event",
    "launch_bead_env",
    "launch_bead_fields_from_env",
    "launch_close_events",
    "relaunched_launch_bead_env",
    "scrub_launch_bead_env",
]
