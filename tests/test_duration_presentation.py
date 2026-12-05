"""Day-aware compact durations: shared helper plus migrated formatters."""

from __future__ import annotations

from sase.ace.tui.models._agent_time_wait import format_compact_duration
from sase.agent._restart_preview import _elapsed_label
from sase.agent._running_listing_common import (
    format_duration as running_format_duration,
)
from sase.ace.tui.modals.alias_history_rendering import (
    _format_run_duration as alias_run_duration,
)
from sase.ace.tui.modals.models_panel_duration import format_remaining
from sase.ace.tui.modals.runners_modal import (
    _format_duration as runners_format_duration,
)
from sase.duration_presentation import SECONDS_PER_DAY, format_day_hour_minute
from sase.tool.receipt_query import _format_age as receipt_query_age
from sase.tool.receipt_report import (
    _format_age as receipt_report_age,
)
from sase.tool.receipt_report import (
    _format_duration_ms as receipt_report_duration_ms,
)
from sase.tool.routing import _format_elapsed as routing_elapsed


def test_seconds_per_day_constant() -> None:
    assert SECONDS_PER_DAY == 86_400


def test_day_helper_unpadded_full() -> None:
    assert format_day_hour_minute(86_400, pad=False, trim_zero=False) == "1d0h0m"
    assert format_day_hour_minute(187_500, pad=False, trim_zero=False) == "2d4h5m"


def test_day_helper_padded_full() -> None:
    assert format_day_hour_minute(86_400, pad=True, trim_zero=False) == "1d00h00m"
    assert format_day_hour_minute(187_500, pad=True, trim_zero=False) == "2d04h05m"
    assert format_day_hour_minute(1_048_020, pad=True, trim_zero=False) == "12d03h07m"


def test_day_helper_trim_zero() -> None:
    assert format_day_hour_minute(86_400, pad=True, trim_zero=True) == "1d"
    assert format_day_hour_minute(172_800, pad=False, trim_zero=True) == "2d"
    assert format_day_hour_minute(187_200, pad=True, trim_zero=True) == "2d04h"
    assert format_day_hour_minute(187_200, pad=False, trim_zero=True) == "2d4h"
    assert format_day_hour_minute(173_100, pad=True, trim_zero=True) == "2d00h05m"
    assert format_day_hour_minute(173_100, pad=False, trim_zero=True) == "2d0h5m"


def test_day_helper_screenshot_values() -> None:
    assert format_day_hour_minute(160_440, pad=True, trim_zero=True) == "1d20h34m"
    assert format_day_hour_minute(190_260, pad=True, trim_zero=True) == "2d04h51m"


def test_day_helper_drops_seconds() -> None:
    assert format_day_hour_minute(86_459, pad=True, trim_zero=False) == "1d00h00m"


def test_compact_boundary_stays_sub_day() -> None:
    assert format_compact_duration(86_399) == "23h59m"


def test_compact_day_cases() -> None:
    assert format_compact_duration(86_400) == "1d"
    assert format_compact_duration(160_440) == "1d20h34m"
    assert format_compact_duration(190_260) == "2d04h51m"


def test_running_listing_day() -> None:
    assert running_format_duration(190_260) == "2d4h51m"
    assert running_format_duration(3_600) == "1h0m"


def test_alias_run_duration_day() -> None:
    assert alias_run_duration(190_260) == "2d4h51m"


def test_models_panel_remaining_day() -> None:
    assert format_remaining(190_260) == "2d4h51m"
    assert format_remaining(86_400) == "1d"


def test_runners_modal_day() -> None:
    from datetime import timedelta

    from sase.core.time import local_now

    start = local_now() - timedelta(seconds=190_260)
    assert runners_format_duration(start) == "2d4h51m"


def test_restart_preview_elapsed_day() -> None:
    from datetime import timedelta

    from sase.core.time import local_now

    started = local_now() - timedelta(seconds=190_260)
    label = _elapsed_label("bogus", {"run_started_at": started.isoformat()}, {})
    assert label == "2d4h51m"


def test_receipt_report_day() -> None:
    assert receipt_report_age(190_260) == "2d04h51m"
    assert receipt_report_duration_ms(190_260_000) == "2d04h51m"
    assert receipt_report_age(3_600) == "1h00m"


def test_receipt_query_day() -> None:
    assert receipt_query_age(190_260) == "2d04h51m"


def test_routing_elapsed_day() -> None:
    assert routing_elapsed(190_260) == "2d4h51m"
    assert routing_elapsed(86_400) == "1d"
