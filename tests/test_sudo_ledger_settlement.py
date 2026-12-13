"""Compatibility facade for sudo ledger settlement tests.

The concrete tests live in focused modules; this module keeps the original
import path available without collecting the re-exported tests twice.
"""

from __future__ import annotations

from tests.test_sudo_ledger_settlement_receipts import (
    test_sudo_receipt_redacts_output_and_diagnostic_before_fitting,
    test_sudo_receipt_redacts_match_at_output_tail_truncation_boundary,
    test_sudo_receipt_still_rejects_credential_keys,
    test_sudo_redacted_tail_at_core_limit_settles_with_real_core,
    test_sudo_redacted_tail_of_many_matches_settles_with_real_core,
    test_sudo_redacted_tail_trims_multibyte_without_splitting,
    test_sudo_redacted_diagnostic_at_core_limit_settles_with_real_core,
    test_sudo_redacted_receipt_refit_is_stable_with_real_core,
    test_sudo_oversize_tail_before_redaction_still_refused,
)
from tests.test_sudo_ledger_settlement_followup import (
    test_sudo_answer_waits_for_concurrent_reclaimer_without_failure,
    test_sudo_answer_defers_after_long_lock_timeout_and_reclaim_settles_later,
    test_sudo_answered_shell_resume_does_not_rerun_approved_commands,
)
from tests.test_sudo_ledger_settlement_finalize import (
    test_oversized_ledger_finalize_settles_with_fitted_receipt,
    test_finalize_failure_notification_dedupes_and_settlement_dismisses,
    test_finalize_failure_with_durable_answer_points_to_handoff_resume,
    test_settle_shell_defers_only_lock_timeout,
)

__test__ = False

__all__ = [
    "test_finalize_failure_notification_dedupes_and_settlement_dismisses",
    "test_finalize_failure_with_durable_answer_points_to_handoff_resume",
    "test_oversized_ledger_finalize_settles_with_fitted_receipt",
    "test_settle_shell_defers_only_lock_timeout",
    "test_sudo_answer_defers_after_long_lock_timeout_and_reclaim_settles_later",
    "test_sudo_answer_waits_for_concurrent_reclaimer_without_failure",
    "test_sudo_answered_shell_resume_does_not_rerun_approved_commands",
    "test_sudo_oversize_tail_before_redaction_still_refused",
    "test_sudo_receipt_redacts_match_at_output_tail_truncation_boundary",
    "test_sudo_receipt_redacts_output_and_diagnostic_before_fitting",
    "test_sudo_receipt_still_rejects_credential_keys",
    "test_sudo_redacted_diagnostic_at_core_limit_settles_with_real_core",
    "test_sudo_redacted_receipt_refit_is_stable_with_real_core",
    "test_sudo_redacted_tail_at_core_limit_settles_with_real_core",
    "test_sudo_redacted_tail_of_many_matches_settles_with_real_core",
    "test_sudo_redacted_tail_trims_multibyte_without_splitting",
]
