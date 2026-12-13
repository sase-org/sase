"""Launch-admission hold lifecycle around agent and proc dispatch.

Split into focused modules; this module re-exports every test so the
original import path keeps working.
"""

from __future__ import annotations

from tests.test_launch_admission_dispatch_hold_proc import (
    test_hold_carrying_proc_does_not_block_on_its_own_future_hold,
    test_hold_carrying_proc_preserves_authored_priority,
    test_hold_carrying_proc_queue_uses_implied_priority,
)
from tests.test_launch_admission_dispatch_hold_reanchor import (
    test_agent_dispatch_carries_hold_key_and_reanchors_to_runner,
    test_agent_dispatch_reanchor_failure_still_records_launched_unit,
    test_coordinator_reanchor_failure_still_writes_started_ack,
)
from tests.test_launch_admission_dispatch_hold_release import (
    test_launch_hold_releases_when_admission_is_cancelled,
    test_launch_hold_releases_when_condition_prevents_dispatch,
    test_launch_hold_releases_when_unit_never_dispatches,
)
from tests.test_launch_admission_dispatch_hold_sibling import (
    test_coordinator_restart_arms_sibling_hold_exactly_once,
    test_external_wait_hold_is_armed_up_front,
    test_sibling_chain_does_not_block_root_producer,
    test_sibling_hold_arm_failure_fails_only_that_unit,
    test_sibling_hold_armed_only_after_agent_producer_settles,
    test_skipped_sibling_hold_is_released,
)

__test__ = False

__all__ = [
    "test_agent_dispatch_carries_hold_key_and_reanchors_to_runner",
    "test_agent_dispatch_reanchor_failure_still_records_launched_unit",
    "test_coordinator_reanchor_failure_still_writes_started_ack",
    "test_coordinator_restart_arms_sibling_hold_exactly_once",
    "test_external_wait_hold_is_armed_up_front",
    "test_hold_carrying_proc_does_not_block_on_its_own_future_hold",
    "test_hold_carrying_proc_preserves_authored_priority",
    "test_hold_carrying_proc_queue_uses_implied_priority",
    "test_launch_hold_releases_when_admission_is_cancelled",
    "test_launch_hold_releases_when_condition_prevents_dispatch",
    "test_launch_hold_releases_when_unit_never_dispatches",
    "test_sibling_chain_does_not_block_root_producer",
    "test_sibling_hold_arm_failure_fails_only_that_unit",
    "test_sibling_hold_armed_only_after_agent_producer_settles",
    "test_skipped_sibling_hold_is_released",
]
