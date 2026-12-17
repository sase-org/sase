"""Agy stream-json subprocess parser tests.

The tests are split into focused modules; this facade preserves the original
module's public imports and pytest collection path.
"""

from __future__ import annotations

import json
import subprocess
import sys
import textwrap
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from sase.llm_provider._subprocess_agy import (
    AgyCycleResult,
    AgyTurnProgress,
    agy_supports_stream_json,
)
from sase.llm_provider._subprocess_agy_stream import stream_and_parse_agy_json_output
from sase.llm_provider._subprocess_agy_stream_events import process_agy_json_line
from sase.llm_provider._subprocess_agy_stream_state import AgyStreamState
from sase.llm_provider._tool_call_agy import (
    agy_display_tool_name,
    normalize_agy_tool_input,
)
from sase.llm_provider.agy import AgyProvider
from sase.llm_provider.retry_config import get_retry_config, is_retryable_error
from sase.llm_provider.usage_limit_config import detect_usage_limit

from ._agy_stream_event_tests import (
    test_bad_json_and_unknown_events_capped,
    test_delta_coalescing_one_chunk_per_step,
    test_done_without_active_writes_use_first,
    test_empty_result_falls_back_to_streamed_deltas,
    test_init_writes_run_metadata,
    test_missing_result_salvage_and_plain_text_salvage,
    test_non_ascii_delta_split_across_reads,
    test_plain_stdout_salvage_writes_live_reply_before_close,
    test_result_usage_mapping_and_failed_status,
    test_stream_close_writes_interrupted_rows,
    test_tool_active_done_rows,
    test_tool_failure_statuses,
)
from ._agy_stream_provider_tests import (
    test_fixture_parses_end_to_end,
    test_fixture_thinking_interleaves_before_answer_and_stays_display_only,
    test_gemini_thinking_chunks_write_unprefixed_live_reply_and_timestamps,
    test_mode_selection_numerics,
    test_normalize_pascal_case_and_meta_keys,
    test_progress_reasons,
    test_stream_argv_includes_output_format,
    test_synthetic_live_acceptance,
    test_synthetic_live_thought_is_written_before_process_release,
)
from ._agy_stream_usage_tests import (
    test_agy_provider_accumulates_usage_across_continuation_cycles,
    test_agy_provider_raises_exit_zero_failed_result_for_retry_and_usage_limit,
    test_missing_result_keeps_step_usage,
    test_result_usage_is_authoritative_over_step_usage,
    test_result_without_usage_keeps_step_usage,
    test_step_usage_counts_done_once_not_active_and_done,
)

__all__ = [
    "AgyCycleResult",
    "AgyProvider",
    "AgyTurnProgress",
    "AgyStreamState",
    "MagicMock",
    "Path",
    "agy_display_tool_name",
    "agy_supports_stream_json",
    "detect_usage_limit",
    "get_retry_config",
    "is_retryable_error",
    "json",
    "normalize_agy_tool_input",
    "patch",
    "process_agy_json_line",
    "pytest",
    "stream_and_parse_agy_json_output",
    "subprocess",
    "sys",
    "test_agy_provider_accumulates_usage_across_continuation_cycles",
    "test_agy_provider_raises_exit_zero_failed_result_for_retry_and_usage_limit",
    "test_bad_json_and_unknown_events_capped",
    "test_delta_coalescing_one_chunk_per_step",
    "test_done_without_active_writes_use_first",
    "test_empty_result_falls_back_to_streamed_deltas",
    "test_fixture_parses_end_to_end",
    "test_fixture_thinking_interleaves_before_answer_and_stays_display_only",
    "test_gemini_thinking_chunks_write_unprefixed_live_reply_and_timestamps",
    "test_init_writes_run_metadata",
    "test_missing_result_keeps_step_usage",
    "test_missing_result_salvage_and_plain_text_salvage",
    "test_mode_selection_numerics",
    "test_non_ascii_delta_split_across_reads",
    "test_normalize_pascal_case_and_meta_keys",
    "test_plain_stdout_salvage_writes_live_reply_before_close",
    "test_progress_reasons",
    "test_result_usage_is_authoritative_over_step_usage",
    "test_result_usage_mapping_and_failed_status",
    "test_result_without_usage_keeps_step_usage",
    "test_step_usage_counts_done_once_not_active_and_done",
    "test_stream_argv_includes_output_format",
    "test_stream_close_writes_interrupted_rows",
    "test_synthetic_live_acceptance",
    "test_synthetic_live_thought_is_written_before_process_release",
    "test_tool_active_done_rows",
    "test_tool_failure_statuses",
    "textwrap",
]
