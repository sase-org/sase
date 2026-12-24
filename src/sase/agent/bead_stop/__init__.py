"""Stop the agents of a bead that a person canceled, and say what is left.

The canceled bead is the only stop order. Nothing here records a second one, so
any later call can finish what an earlier one started.

Two calls make up the interface, and both return a
:class:`~sase.agent.bead_stop.report.BeadAgentsReport`:

- ``inspect_bead_agents(project, bead_ids, *, beads_dir=None)`` only looks.
- ``stop_bead_agents(project, bead_ids, *, deadline=None, max_workers=...,
  beads_dir=None)`` acts, looks again, and reports the same view with what it
  did. *deadline* is a ``time.monotonic()`` value.

``preview_bead_agents`` answers for a bead that is not canceled yet: whom would
it stop?

Ask :attr:`BeadAgentsReport.remaining` whether anything is left to do. It is
``False`` only after a complete look that found nothing. While it is ``True``,
call ``stop_bead_agents`` again later. Any call can be the last one: it can be
killed, run beside another one, or find the bead open again.

Every stop path begins with :func:`~sase.agent.bead_stop.targets.find_targets`
and calls :func:`~sase.agent.bead_stop.targets.recheck_target` right before
each effect. Only a ``stop`` verdict on a ``current`` target allows a signal.
:mod:`~sase.agent.bead_stop.preserve` saves the turn's unfinished work around
the stop, and gives its workspace back.
:func:`~sase.agent.bead_stop.runners.stop_runner` does all of that for an agent
that works, waits or queues, and
:func:`~sase.agent.bead_stop.members.stop_member` for a gate or a monitor.
A queued launch has no process to signal, so
:func:`~sase.agent.bead_stop.launches.cancel_launch` checks and acts in one.
:func:`~sase.agent.bead_stop.closing.close_late_beads` closes an epic that was
created although its parent was canceled already.

``bead/cancel`` in ``sase-core`` decides which turns a cancel covers. This
package finds the turns, reads their facts and reports. It does not depend on
the CLI, the scheduler or Bob.
"""

from sase.agent.bead_stop.inspection import (
    inspect_bead_agents,
    preview_bead_agents,
)
from sase.agent.bead_stop.members import MemberStop, stop_member
from sase.agent.bead_stop.preserve import (
    SaveResult,
    finish_save,
    prepare_save,
    repair_saves,
    undo_save,
)
from sase.agent.bead_stop.report import BeadAgent, BeadAgentsReport, LateBead
from sase.agent.bead_stop.runners import StopResult, stop_runner
from sase.agent.bead_stop.stopping import stop_bead_agents
from sase.agent.bead_stop.targets import find_targets, recheck_target

__all__ = [
    "BeadAgent",
    "BeadAgentsReport",
    "LateBead",
    "MemberStop",
    "SaveResult",
    "StopResult",
    "find_targets",
    "finish_save",
    "inspect_bead_agents",
    "prepare_save",
    "preview_bead_agents",
    "recheck_target",
    "repair_saves",
    "stop_bead_agents",
    "stop_member",
    "stop_runner",
    "undo_save",
]
