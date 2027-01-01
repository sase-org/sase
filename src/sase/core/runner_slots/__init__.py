"""Runner-slot admission logic and host-wide scan-reuse helpers."""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any

from ._admission import (
    live_runner_slot_waiters,
    running_agent_slot_count,
)
from ._admission_capacity_records import (
    capacity_session_keys_for_core,
    runner_slot_candidate_record,
)
from ._admission_lock import runner_slot_admission_lock, runner_slot_lock_path
from ._admission_ordering import (
    deference_satisfied,
    deference_window_seconds,
    normalize_wait_priority,
    runner_slot_queue_display_key,
    runner_slot_waiter_sort_key,
)
from ._admission_predicates import (
    better_priority_agent_pending,
    group_records_by_runner_slot_agent_session,
    is_real_gate_member_record,
    is_root_user_agent_record,
    is_runner_slot_occupying_record,
    is_runner_slot_user_agent_record,
    runner_slot_agent_session_key,
)
from ._admission_snapshot import (
    runner_capacity_snapshot,
    runner_capacity_snapshot_from_capacity_records,
)
from ._admission_types import (
    DEFAULT_QUEUE_WEIGHT,
    DEFAULT_WAIT_PRIORITY,
    HOLD_ARMER_WAIT_PRIORITY,
    RunnerSlotWaiter,
)
from ._queue_weight import (
    MONITOR_INHERITED_QUEUE_WEIGHT_EXPLICIT_KEY,
    MONITOR_INHERITED_QUEUE_WEIGHT_KEY,
    MONITOR_QUEUE_WEIGHT_OVERRIDDEN_KEY,
    QUEUE_WEIGHT_ERROR,
    BUILT_IN_ROLES,
    PLANNER_ROLE,
    WORKER_ROLE,
    AGENT_ROLE_KEY,
    inheritable_queue_weight,
    project_role_config_path,
    project_roles,
    agent_role_name,
    recorded_agent_role,
    valid_queue_weight,
)
from ._scan_cache import (
    RunnerSlotScanCache,
    load_or_refresh_runner_slot_scan,
    read_runner_slot_scan_cache,
)
from ._signal import (
    notify_runner_slot_state_changed,
    runner_slot_state_token,
)

if TYPE_CHECKING:
    from ._capacity_file import (
        MACHINE_CAPACITY_SCHEMA_VERSION as MACHINE_CAPACITY_SCHEMA_VERSION,
        machine_capacity_file_path as machine_capacity_file_path,
        machine_capacity_file_payload as machine_capacity_file_payload,
        write_machine_capacity_file as write_machine_capacity_file,
    )
    from ._turn_queue_weight import (
        TurnQueueWeight as TurnQueueWeight,
        resolve_turn_queue_weight as resolve_turn_queue_weight,
    )
    from ._capacity_gauge import (
        capacity_gauge_cells as capacity_gauge_cells,
    )
    from ._capacity_queue_lanes import (
        CapacityQueueLane as CapacityQueueLane,
        capacity_queue_lanes as capacity_queue_lanes,
    )
    from ._capacity_view import (
        CAPACITY_OVERRIDE_WARNING_AFTER_SECONDS as CAPACITY_OVERRIDE_WARNING_AFTER_SECONDS,
        CAPACITY_REPORT_STALE_AFTER_SECONDS as CAPACITY_REPORT_STALE_AFTER_SECONDS,
        CapacityGaugeCell as CapacityGaugeCell,
        CapacityHoldingRow as CapacityHoldingRow,
        CapacityIdleGroup as CapacityIdleGroup,
        CapacityLimitInfo as CapacityLimitInfo,
        CapacityModelIdentity as CapacityModelIdentity,
        CapacityQueuedRow as CapacityQueuedRow,
        CapacityRiderRow as CapacityRiderRow,
        CapacityTone as CapacityTone,
        CapacityVerdict as CapacityVerdict,
        MachineCapacityView as MachineCapacityView,
        capacity_view as capacity_view,
        default_agent_room as default_agent_room,
        format_capacity_duration as format_capacity_duration,
    )
    from ._machine_capacity import (
        DISPLAY_RESCAN_INTERVAL_SECONDS as DISPLAY_RESCAN_INTERVAL_SECONDS,
        MachineCapacityRecordInputs as MachineCapacityRecordInputs,
        MachineCapacityReport as MachineCapacityReport,
        machine_capacity_report as machine_capacity_report,
        machine_capacity_report_from_records as machine_capacity_report_from_records,
        machine_capacity_report_to_json_dict as machine_capacity_report_to_json_dict,
    )
    from ._scan import (
        RUNNER_SLOT_SCAN_OPTIONS as RUNNER_SLOT_SCAN_OPTIONS,
        collect_runner_slot_records as collect_runner_slot_records,
        record_liveness_probe as record_liveness_probe,
    )

# Display-report and capacity-scan collectors are first used by CLI/list/TUI
# consumers and admission wrappers, not by importing this package at TUI
# startup. Keep them off the app import closure.
_LAZY_EXPORTS = {
    "CAPACITY_OVERRIDE_WARNING_AFTER_SECONDS": "sase.core.runner_slots._capacity_view",
    "CAPACITY_REPORT_STALE_AFTER_SECONDS": "sase.core.runner_slots._capacity_view",
    "CapacityGaugeCell": "sase.core.runner_slots._capacity_view",
    "CapacityHoldingRow": "sase.core.runner_slots._capacity_view",
    "CapacityIdleGroup": "sase.core.runner_slots._capacity_view",
    "CapacityLimitInfo": "sase.core.runner_slots._capacity_view",
    "CapacityModelIdentity": "sase.core.runner_slots._capacity_view",
    "CapacityQueueLane": "sase.core.runner_slots._capacity_queue_lanes",
    "CapacityQueuedRow": "sase.core.runner_slots._capacity_view",
    "CapacityRiderRow": "sase.core.runner_slots._capacity_view",
    "CapacityTone": "sase.core.runner_slots._capacity_view",
    "CapacityVerdict": "sase.core.runner_slots._capacity_view",
    "DISPLAY_RESCAN_INTERVAL_SECONDS": "sase.core.runner_slots._machine_capacity",
    "MACHINE_CAPACITY_SCHEMA_VERSION": "sase.core.runner_slots._capacity_file",
    "MachineCapacityView": "sase.core.runner_slots._capacity_view",
    "capacity_gauge_cells": "sase.core.runner_slots._capacity_gauge",
    "capacity_queue_lanes": "sase.core.runner_slots._capacity_queue_lanes",
    "capacity_view": "sase.core.runner_slots._capacity_view",
    "default_agent_room": "sase.core.runner_slots._capacity_view",
    "format_capacity_duration": "sase.core.runner_slots._capacity_view",
    "MachineCapacityRecordInputs": "sase.core.runner_slots._machine_capacity",
    "MachineCapacityReport": "sase.core.runner_slots._machine_capacity",
    "RUNNER_SLOT_SCAN_OPTIONS": "sase.core.runner_slots._scan",
    "TurnQueueWeight": "sase.core.runner_slots._turn_queue_weight",
    "collect_runner_slot_records": "sase.core.runner_slots._scan",
    "machine_capacity_file_path": "sase.core.runner_slots._capacity_file",
    "machine_capacity_file_payload": "sase.core.runner_slots._capacity_file",
    "machine_capacity_report": "sase.core.runner_slots._machine_capacity",
    "machine_capacity_report_from_records": "sase.core.runner_slots._machine_capacity",
    "machine_capacity_report_to_json_dict": "sase.core.runner_slots._machine_capacity",
    "record_liveness_probe": "sase.core.runner_slots._scan",
    "resolve_turn_queue_weight": "sase.core.runner_slots._turn_queue_weight",
    "write_machine_capacity_file": "sase.core.runner_slots._capacity_file",
}


def __getattr__(name: str) -> Any:
    module_name = _LAZY_EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module_name), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted({*globals(), *__all__})


_PEP562_HOOKS = (__getattr__, __dir__)

__all__ = [
    "WORKER_ROLE",
    "AGENT_ROLE_KEY",
    "TurnQueueWeight",
    "project_roles",
    "agent_role_name",
    "recorded_agent_role",
    "resolve_turn_queue_weight",
    "CAPACITY_OVERRIDE_WARNING_AFTER_SECONDS",
    "CAPACITY_REPORT_STALE_AFTER_SECONDS",
    "CapacityGaugeCell",
    "CapacityHoldingRow",
    "CapacityIdleGroup",
    "CapacityLimitInfo",
    "CapacityModelIdentity",
    "CapacityQueueLane",
    "CapacityQueuedRow",
    "CapacityRiderRow",
    "CapacityTone",
    "CapacityVerdict",
    "DEFAULT_QUEUE_WEIGHT",
    "DEFAULT_WAIT_PRIORITY",
    "DISPLAY_RESCAN_INTERVAL_SECONDS",
    "HOLD_ARMER_WAIT_PRIORITY",
    "MACHINE_CAPACITY_SCHEMA_VERSION",
    "MONITOR_INHERITED_QUEUE_WEIGHT_EXPLICIT_KEY",
    "MONITOR_INHERITED_QUEUE_WEIGHT_KEY",
    "MONITOR_QUEUE_WEIGHT_OVERRIDDEN_KEY",
    "QUEUE_WEIGHT_ERROR",
    "RUNNER_SLOT_SCAN_OPTIONS",
    "MachineCapacityRecordInputs",
    "MachineCapacityReport",
    "MachineCapacityView",
    "RunnerSlotScanCache",
    "RunnerSlotWaiter",
    "collect_runner_slot_records",
    "inheritable_queue_weight",
    "valid_queue_weight",
    "better_priority_agent_pending",
    "deference_satisfied",
    "deference_window_seconds",
    "group_records_by_runner_slot_agent_session",
    "is_root_user_agent_record",
    "is_real_gate_member_record",
    "is_runner_slot_occupying_record",
    "is_runner_slot_user_agent_record",
    "live_runner_slot_waiters",
    "load_or_refresh_runner_slot_scan",
    "machine_capacity_file_path",
    "machine_capacity_file_payload",
    "machine_capacity_report",
    "machine_capacity_report_from_records",
    "machine_capacity_report_to_json_dict",
    "normalize_wait_priority",
    "notify_runner_slot_state_changed",
    "read_runner_slot_scan_cache",
    "record_liveness_probe",
    "runner_capacity_snapshot",
    "runner_capacity_snapshot_from_capacity_records",
    "runner_slot_admission_lock",
    "capacity_gauge_cells",
    "capacity_queue_lanes",
    "capacity_session_keys_for_core",
    "capacity_view",
    "default_agent_room",
    "format_capacity_duration",
    "runner_slot_candidate_record",
    "runner_slot_agent_session_key",
    "runner_slot_lock_path",
    "runner_slot_queue_display_key",
    "runner_slot_state_token",
    "runner_slot_waiter_sort_key",
    "running_agent_slot_count",
    "write_machine_capacity_file",
]
