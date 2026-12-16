"""Compatibility exports for general bead CLI command handlers."""

from __future__ import annotations

from sase.bead.cli_admin import (
    handle_bead_doctor,
    handle_bead_export,
    handle_bead_onboard,
    handle_bead_resolve_conflicts,
    handle_bead_sync,
)
from sase.bead.cli_crud import (
    handle_bead_close,
    handle_bead_create,
    handle_bead_init,
    handle_bead_note,
    handle_bead_plus_one,
    handle_bead_open,
    handle_bead_return,
    handle_bead_rm,
    handle_bead_snooze,
    handle_bead_update,
    parse_type_arg,
)
from sase.bead.cli_dep import (
    handle_bead_dep,
    handle_bead_dep_list,
    handle_bead_dep_tree,
)
from sase.bead.cli_epic_symbols import handle_bead_epic_symbols
from sase.bead.cli_history import handle_bead_history
from sase.bead.cli_query import (
    handle_bead_blocked,
    handle_bead_list,
    handle_bead_read,
    handle_bead_ready,
    handle_bead_search,
    handle_bead_show,
    handle_bead_stats,
)
from sase.bead.cli_refs import handle_bead_ref
from sase.bead.cli_touched import handle_bead_touched
from sase.bead.cli_zombies import handle_bead_zombies

_parse_type_arg = parse_type_arg

__all__ = [
    "_parse_type_arg",
    "handle_bead_blocked",
    "handle_bead_close",
    "handle_bead_create",
    "handle_bead_dep",
    "handle_bead_dep_list",
    "handle_bead_dep_tree",
    "handle_bead_doctor",
    "handle_bead_epic_symbols",
    "handle_bead_export",
    "handle_bead_init",
    "handle_bead_history",
    "handle_bead_list",
    "handle_bead_note",
    "handle_bead_plus_one",
    "handle_bead_onboard",
    "handle_bead_open",
    "handle_bead_read",
    "handle_bead_ready",
    "handle_bead_ref",
    "handle_bead_resolve_conflicts",
    "handle_bead_return",
    "handle_bead_rm",
    "handle_bead_search",
    "handle_bead_snooze",
    "handle_bead_show",
    "handle_bead_stats",
    "handle_bead_sync",
    "handle_bead_touched",
    "handle_bead_update",
    "handle_bead_zombies",
]
