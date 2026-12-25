"""Tell an agent what changed on its bead since it last looked.

- :mod:`~sase.bead.changes.origin` — who a bead write comes from.
- :mod:`~sase.bead.changes.session` — the agent session and bead being tracked.
- :mod:`~sase.bead.changes.signals` — publish a bead's changes after a write or sync.
- :mod:`~sase.bead.changes.reads` — what a ``sase bead read`` showed the agent.
- :mod:`~sase.bead.changes.unread` — what the session still has to read.
- :mod:`~sase.bead.changes.gates` — refuse to finish until it has.
- :mod:`~sase.bead.changes.reminder` — the notice that the agent has changes to read.
- :mod:`~sase.bead.changes.enforcement` — what happens to a run that never does.
- :mod:`~sase.bead.changes.followers` — how far a change got with each agent.
- :mod:`~sase.bead.changes.delivery` — the same steps as labels for a person.
- :mod:`~sase.bead.changes.render` — the change lines every surface prints.

Tracking never hurts the work it watches: a store, signal or record that cannot
be read is logged and skipped. Nothing here stores or logs note or field text.

This package stays import-light, because every bead mutation loads it to resolve
an origin. Plugins mark their own writes with ``bead_event_origin("bridge")``.
"""

from __future__ import annotations

from sase.bead.changes.origin import bead_event_origin, bead_event_origin_env

__all__ = ["bead_event_origin", "bead_event_origin_env"]
