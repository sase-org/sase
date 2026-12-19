"""Durable lock-free relaunch bead holds for `,x` / `,X` / `w` flows.

Active relaunch holds mark beads as user-owned while a kill-and-edit
relaunch is in flight, so the shared Rust stranded-work and zombie-plan
classifiers report them as ``owned`` (``reason="relaunch"``) instead of
firing false-positive stranded alerts.

One atomic JSON file per :class:`RelaunchOperation` lives under
``sase_home() / "relaunch_bead_holds"``. Files are written via a sibling
temporary file plus :func:`os.replace` and removed via
:meth:`Path.unlink(missing_ok=True)`, so concurrent TUI and chop readers
never observe a partial write and never block each other.

Compatibility facade: the store schema/I/O, write mutations, and read-side
liveness/target helpers live in ``_relaunch_hold_store``,
``_relaunch_hold_mutations``, and ``_relaunch_hold_reader``.
"""

from __future__ import annotations

from sase.bead._relaunch_hold_mutations import (
    acquire_relaunch_bead_holds,
    attach_relaunch_hold_procs,
    release_relaunch_holds,
    release_tui_relaunch_holds,
    rename_relaunch_hold_proc_id,
    restore_relaunch_holds_to_editing,
    settle_relaunch_holds_for_proc,
    transition_relaunch_holds_to_launching,
)
from sase.bead._relaunch_hold_reader import (
    active_relaunch_held_beads,
    extract_relaunch_bead_ids_from_prompt,
    relaunch_hold_target_for_agent,
    relaunch_hold_targets_for_prompts,
)
from sase.bead._relaunch_hold_store import (
    CANCEL_GRACE_TTL_SECONDS,
    EDIT_HOLD_TTL_SECONDS,
    HoldPhase,
    LAUNCH_HOLD_TTL_SECONDS,
    RELAUNCH_HOLD_SCHEMA_VERSION,
    SETTLE_HOLD_TTL_SECONDS,
)

__all__ = [
    "CANCEL_GRACE_TTL_SECONDS",
    "EDIT_HOLD_TTL_SECONDS",
    "HoldPhase",
    "LAUNCH_HOLD_TTL_SECONDS",
    "RELAUNCH_HOLD_SCHEMA_VERSION",
    "SETTLE_HOLD_TTL_SECONDS",
    "acquire_relaunch_bead_holds",
    "active_relaunch_held_beads",
    "attach_relaunch_hold_procs",
    "extract_relaunch_bead_ids_from_prompt",
    "release_relaunch_holds",
    "release_tui_relaunch_holds",
    "relaunch_hold_target_for_agent",
    "relaunch_hold_targets_for_prompts",
    "rename_relaunch_hold_proc_id",
    "restore_relaunch_holds_to_editing",
    "settle_relaunch_holds_for_proc",
    "transition_relaunch_holds_to_launching",
]
