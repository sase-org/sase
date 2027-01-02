"""Python facade for Rust-backed bead mutation operations.

This module is the stable import path. The implementation lives in private sibling
modules and its public names are re-exported here:

- :mod:`sase.core._bead_mutation_crud` — store init/export, create, update, remove.
- :mod:`sase.core._bead_mutation_evidence` — notes and +1 reports.
- :mod:`sase.core._bead_mutation_claims` — agent claims and epic preclaims.
- :mod:`sase.core._bead_mutation_lifecycle` — snooze, return, close, reopen, readiness.
- :mod:`sase.core._bead_mutation_links` — artifact links and dependencies.
- :mod:`sase.core._bead_mutation_shared` — store guard and Rust error mapping.
"""

from __future__ import annotations

from sase.core._bead_mutation_claims import (
    claim_for_agent_launch,
    claim_for_agent_wait,
    preclaim_epic_work,
    release_agent_claim,
)
from sase.core._bead_mutation_crud import (
    BEAD_CREATE_WIRE_SCHEMA_VERSION,
    IncompatibleBeadCreateBindingError,
    bead_create_supports_initial_attachments,
    bead_create_supports_works_on,
    create,
    export_jsonl,
    init_store,
    remove,
    remove_many,
    require_bead_create_works_on,
    update,
    update_many,
)
from sase.core._bead_mutation_evidence import (
    append_note,
    edit_note,
    plus_one,
    remove_note,
)
from sase.core._bead_mutation_lifecycle import (
    cancel_snooze,
    close,
    hold_standing_run,
    mark_ready_to_work,
    open_issue,
    record_contribution,
    record_return,
    recover_failed_closes,
    set_standing_pause,
    settle_standing_run,
    snooze,
    start_standing_run,
    store_reviewed_verdict,
    unmark_ready_to_work,
)
from sase.core._bead_mutation_links import (
    add_dependency,
    add_link,
    remove_dependencies,
    remove_link,
    set_link_projections,
)
from sase.core._bead_mutation_shared import (
    BEAD_CLOSE_REQUIRES_RETURN_CODE,
    CloseRequiresAnswerError,
    CloseRequiresReturnError,
    DoneCloseRefusedError,
)

__all__ = [
    "BEAD_CLOSE_REQUIRES_RETURN_CODE",
    "BEAD_CREATE_WIRE_SCHEMA_VERSION",
    "CloseRequiresAnswerError",
    "CloseRequiresReturnError",
    "DoneCloseRefusedError",
    "IncompatibleBeadCreateBindingError",
    "add_dependency",
    "add_link",
    "append_note",
    "bead_create_supports_initial_attachments",
    "bead_create_supports_works_on",
    "cancel_snooze",
    "claim_for_agent_launch",
    "claim_for_agent_wait",
    "close",
    "create",
    "edit_note",
    "export_jsonl",
    "init_store",
    "hold_standing_run",
    "mark_ready_to_work",
    "open_issue",
    "plus_one",
    "preclaim_epic_work",
    "record_contribution",
    "record_return",
    "recover_failed_closes",
    "release_agent_claim",
    "remove",
    "remove_dependencies",
    "remove_link",
    "remove_many",
    "remove_note",
    "require_bead_create_works_on",
    "set_link_projections",
    "set_standing_pause",
    "settle_standing_run",
    "snooze",
    "start_standing_run",
    "store_reviewed_verdict",
    "unmark_ready_to_work",
    "update",
    "update_many",
]
