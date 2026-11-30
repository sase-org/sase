"""Standing publication alerts with backoff for the publication job."""

from __future__ import annotations

from tests.agents_sync._publication_standing_backoff import (
    test_backoff_skips_drain_and_doorbell_until_due,
    test_clean_pass_clears_without_a_new_unread_row,
    test_escalates_once_after_24h_then_stays_silent,
    test_seven_minute_self_healing_failure_never_opens_a_row,
    test_signature_change_restarts_pending_grace,
    test_twenty_ticks_of_one_failure_report_once_with_true_attempts,
)
from tests.agents_sync._publication_standing_failures import (
    test_each_failure_kind_opens_its_own_standing_alert,
    test_clear_dismissal_failure_logs_once_and_fails_open,
    test_corrupt_store_fails_open_and_is_quarantined,
    test_legacy_standing_store_rows_load_as_already_opened,
    test_row_scoped_failures_take_no_backoff,
    test_standing_chop_line_round_trips_through_the_summary_grammar,
)

__all__ = [
    "test_backoff_skips_drain_and_doorbell_until_due",
    "test_clean_pass_clears_without_a_new_unread_row",
    "test_clear_dismissal_failure_logs_once_and_fails_open",
    "test_corrupt_store_fails_open_and_is_quarantined",
    "test_each_failure_kind_opens_its_own_standing_alert",
    "test_escalates_once_after_24h_then_stays_silent",
    "test_legacy_standing_store_rows_load_as_already_opened",
    "test_row_scoped_failures_take_no_backoff",
    "test_seven_minute_self_healing_failure_never_opens_a_row",
    "test_signature_change_restarts_pending_grace",
    "test_standing_chop_line_round_trips_through_the_summary_grammar",
    "test_twenty_ticks_of_one_failure_report_once_with_true_attempts",
]
