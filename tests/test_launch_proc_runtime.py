"""Native stand-alone `%proc` dispatch and supervisor preparation.

Split into focused modules; this module re-exports every test so the
original import path keeps working.
"""

from __future__ import annotations

from tests.test_launch_proc_runtime_dispatch import (
    test_proc_dispatch_rebinds_launch_hold_and_settlement_releases_it,
    test_proc_dispatch_releases_launch_hold_when_rebind_fails,
    test_proc_dispatch_releases_rebound_hold_when_proc_is_already_terminal,
    test_proc_is_submitted_for_its_own_project,
)
from tests.test_launch_proc_runtime_environment import (
    test_admission_launches_proc_and_mixed_wait_order,
    test_delayed_proc_after_wait_preserves_the_same_executable_environment,
    test_standalone_proc_resolves_user_installed_command_and_preserves_host_env,
)
from tests.test_launch_proc_runtime_execution import (
    test_bash_proc_runs_without_agent_artifacts,
    test_duplicate_fingerprint_does_not_spawn_a_second_child,
    test_prepared_script_mode_is_private,
    test_proc_metadata_preserves_label_provenance_through_prepare,
    test_python_proc_uses_sase_interpreter,
    test_rust_helpers_cover_workspace_cwd_and_env_contracts,
    test_timeout_settles_without_agent_slots,
)

__test__ = False

__all__ = [
    "test_admission_launches_proc_and_mixed_wait_order",
    "test_bash_proc_runs_without_agent_artifacts",
    "test_delayed_proc_after_wait_preserves_the_same_executable_environment",
    "test_duplicate_fingerprint_does_not_spawn_a_second_child",
    "test_prepared_script_mode_is_private",
    "test_proc_dispatch_rebinds_launch_hold_and_settlement_releases_it",
    "test_proc_dispatch_releases_launch_hold_when_rebind_fails",
    "test_proc_dispatch_releases_rebound_hold_when_proc_is_already_terminal",
    "test_proc_is_submitted_for_its_own_project",
    "test_proc_metadata_preserves_label_provenance_through_prepare",
    "test_python_proc_uses_sase_interpreter",
    "test_rust_helpers_cover_workspace_cwd_and_env_contracts",
    "test_standalone_proc_resolves_user_installed_command_and_preserves_host_env",
    "test_timeout_settles_without_agent_slots",
]
