"""How long to wait before a run that was cut off counts as lost in this boot.

An agent or a watched command is cut off when it gets a stop signal that nobody
asked for. A shutdown does that to all of them, and so does an out-of-memory
kill or a manual ``kill``. While a machine goes down, SASE's own cleanup can
still run for a moment. It must not settle anything then, because the next boot
has to see that the run was cut off. Without a restart, the wait ends and the
run is settled.
"""

from __future__ import annotations

CUT_OFF_GRACE_SECONDS = 30.0


__all__ = ["CUT_OFF_GRACE_SECONDS"]
