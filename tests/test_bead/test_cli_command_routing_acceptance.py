"""Public facade for the split CLI command routing acceptance tests."""

from __future__ import annotations

from importlib import import_module as _import_module
from typing import Any as _Any

_PUBLIC_MODULES = {
    "ROUTED_EXISTING_ID_COMMANDS": "tests.test_bead.test_cli_command_routing_acceptance_basics",
    "NON_EXISTING_ID_COMMANDS": "tests.test_bead.test_cli_command_routing_acceptance_basics",
    "test_bead_subcommand_inventory_is_classified_for_routing_acceptance": "tests.test_bead.test_cli_command_routing_acceptance_basics",
    "test_show_foreign_full_id_from_outside_does_not_initialize_caller_store": "tests.test_bead.test_cli_command_routing_acceptance_basics",
    "test_show_strict_project_resolves_shorthand_without_local_store": "tests.test_bead.test_cli_command_routing_acceptance_basics",
    "test_public_dispatch_routes_foreign_existing_id_mutations": "tests.test_bead.test_cli_command_routing_acceptance_foreign",
    "test_public_dispatch_routes_foreign_dep_add_rm_list_and_tree": "tests.test_bead.test_cli_command_routing_acceptance_foreign",
    "test_public_dispatch_routes_foreign_ref_add_list_resolve_and_rm": "tests.test_bead.test_cli_command_routing_acceptance_foreign",
    "test_public_dispatch_routes_foreign_history_and_lost_note_restore": "tests.test_bead.test_cli_command_routing_acceptance_foreign",
    "test_close_foreign_task_settles_gate_in_owner_project": "tests.test_bead.test_cli_command_routing_acceptance_foreign",
    "test_close_foreign_epic_phase_selector_scans_owner_justfile_only": "tests.test_bead.test_cli_command_routing_acceptance_foreign",
    "test_deep_foreign_close_from_outside_uses_owner_and_caller_at_files": "tests.test_bead.test_cli_command_routing_acceptance_foreign",
    "test_public_dispatch_work_dry_run_routes_foreign_epic_without_mutation": "tests.test_bead.test_cli_command_routing_acceptance_foreign",
    "test_public_dispatch_local_full_id_hit_does_not_read_project_registry": "tests.test_bead.test_cli_command_routing_acceptance_preflight",
    "test_rejected_public_dispatch_preflights_leave_every_store_unchanged": "tests.test_bead.test_cli_command_routing_acceptance_preflight",
    "test_unrelated_unavailable_store_does_not_block_valid_foreign_target": "tests.test_bead.test_cli_command_routing_acceptance_preflight",
}

__all__ = list(_PUBLIC_MODULES)


def __getattr__(name: str) -> _Any:
    try:
        module_name = _PUBLIC_MODULES[name]
    except KeyError as exc:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}") from exc
    return getattr(_import_module(module_name), name)
