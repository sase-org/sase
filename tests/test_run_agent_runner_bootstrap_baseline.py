"""Coverage for wiring the commit finalizer's dirty-path baseline capture
into the runner bootstrap phase (bead sase-lb.1.6) and its inheritance by
agent-session-attach continuations (plan 202608/lane_baseline_inheritance.md).

The implementation lives in private modules while this facade preserves the original
pytest collection and import path.
"""

from __future__ import annotations

from tests._test_run_agent_runner_bootstrap_baseline_capture import (
    agent_session_attach_plan,
    test_bootstrap_captures_baseline_after_entering_the_real_workspace,
    test_capture_commit_finalizer_baseline_captures_fresh_without_agent_session_attach_env,
    test_capture_commit_finalizer_baseline_delegates_to_resolved_project_dir,
    test_capture_commit_finalizer_baseline_falls_back_on_malformed_agent_session_attach_env,
    test_capture_commit_finalizer_baseline_falls_back_when_parent_baseline_unreadable,
    test_capture_commit_finalizer_baseline_falls_back_when_parent_has_no_baseline,
    test_capture_commit_finalizer_baseline_inherits_parent_baseline,
    test_capture_commit_finalizer_baseline_inherits_parent_finalizer_baseline,
)
from tests._test_run_agent_runner_bootstrap_baseline_hold import (
    test_bootstrap_arms_launch_hold_before_dependency_wait_claim,
    test_bootstrap_pops_launch_hold_key_before_setup,
    test_bootstrap_real_hold_exists_before_dependency_wait_claim,
    test_pre_wait_claim_retains_existing_session_claim_without_marker,
    test_pre_wait_open_claim_is_keyed_to_session_root,
)

__all__ = [
    "agent_session_attach_plan",
    "test_bootstrap_arms_launch_hold_before_dependency_wait_claim",
    "test_bootstrap_captures_baseline_after_entering_the_real_workspace",
    "test_bootstrap_pops_launch_hold_key_before_setup",
    "test_bootstrap_real_hold_exists_before_dependency_wait_claim",
    "test_capture_commit_finalizer_baseline_captures_fresh_without_agent_session_attach_env",
    "test_capture_commit_finalizer_baseline_delegates_to_resolved_project_dir",
    "test_capture_commit_finalizer_baseline_falls_back_on_malformed_agent_session_attach_env",
    "test_capture_commit_finalizer_baseline_falls_back_when_parent_baseline_unreadable",
    "test_capture_commit_finalizer_baseline_falls_back_when_parent_has_no_baseline",
    "test_capture_commit_finalizer_baseline_inherits_parent_baseline",
    "test_capture_commit_finalizer_baseline_inherits_parent_finalizer_baseline",
    "test_pre_wait_claim_retains_existing_session_claim_without_marker",
    "test_pre_wait_open_claim_is_keyed_to_session_root",
]
