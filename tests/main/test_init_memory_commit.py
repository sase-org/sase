"""Tests for ``sase memory init`` project commit behavior.

Facade preserving the original import path. The suites moved into the
sibling ``_init_memory_commit_*`` modules so every file stays at or
under 500 lines; this module re-exports each public test name. Only public
names cross the module boundary here.
"""

from __future__ import annotations

from tests.main._init_memory_commit_agent import (
    test_agent_memory_init_defers_project_commit,
    test_agent_memory_init_ignores_message_flag,
    test_agent_memory_init_non_tty_dirty_does_not_ask_for_message,
    test_init_memory_foreign_dirty_refuses_without_commit,
    test_init_memory_foreign_dirty_without_init_changes_is_noop,
)
from tests.main._init_memory_commit_deploy import (
    test_enable_project_memory_stages_created_local_config,
    test_init_memory_default_commits_and_pushes_project_changes,
    test_init_memory_failing_before_hook_aborts_project_deploy,
    test_init_memory_no_commit_skips_project_deploy,
    test_init_memory_no_upstream_commits_and_skips_pull_push,
)
from tests.main._init_memory_commit_fold import (
    test_init_memory_agents_trigger_plus_unrelated_dirty_path_refuses_all,
    test_init_memory_dirty_agents_without_dependent_shim_change_is_noop,
    test_init_memory_folds_memory_dirty_preserves_conventional_message,
    test_init_memory_folds_memory_dirty_with_message,
    test_init_memory_folds_memory_dirty_with_tty_prompt,
    test_init_memory_folds_nested_agents_trigger_with_generated_shims,
    test_init_memory_folds_root_agents_trigger_with_generated_shims,
    test_init_memory_generated_agents_output_is_not_a_foldable_trigger,
    test_init_memory_memory_dirty_empty_prompt_aborts_before_staging,
    test_init_memory_memory_dirty_eof_prompt_aborts_before_staging,
    test_init_memory_memory_dirty_non_tty_without_message_refuses,
)

__all__ = [
    "test_agent_memory_init_defers_project_commit",
    "test_agent_memory_init_ignores_message_flag",
    "test_agent_memory_init_non_tty_dirty_does_not_ask_for_message",
    "test_enable_project_memory_stages_created_local_config",
    "test_init_memory_agents_trigger_plus_unrelated_dirty_path_refuses_all",
    "test_init_memory_default_commits_and_pushes_project_changes",
    "test_init_memory_dirty_agents_without_dependent_shim_change_is_noop",
    "test_init_memory_failing_before_hook_aborts_project_deploy",
    "test_init_memory_folds_memory_dirty_preserves_conventional_message",
    "test_init_memory_folds_memory_dirty_with_message",
    "test_init_memory_folds_memory_dirty_with_tty_prompt",
    "test_init_memory_folds_nested_agents_trigger_with_generated_shims",
    "test_init_memory_folds_root_agents_trigger_with_generated_shims",
    "test_init_memory_foreign_dirty_refuses_without_commit",
    "test_init_memory_foreign_dirty_without_init_changes_is_noop",
    "test_init_memory_generated_agents_output_is_not_a_foldable_trigger",
    "test_init_memory_memory_dirty_empty_prompt_aborts_before_staging",
    "test_init_memory_memory_dirty_eof_prompt_aborts_before_staging",
    "test_init_memory_memory_dirty_non_tty_without_message_refuses",
    "test_init_memory_no_commit_skips_project_deploy",
    "test_init_memory_no_upstream_commits_and_skips_pull_push",
]
