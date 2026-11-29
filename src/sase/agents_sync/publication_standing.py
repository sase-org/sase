"""Standing publication-failure alerts with backoff.

Facade preserving :mod:`sase.agents_sync.publication_standing` imports;
implementation lives in :mod:`sase.agents_sync._publication_standing_store`,
:mod:`sase.agents_sync._publication_standing_observations`, and
:mod:`sase.agents_sync._publication_standing_notifications`.
"""

from __future__ import annotations

import logging

from sase.agents_sync._publication_standing_notifications import (
    report_standing_transition,
)
from sase.agents_sync._publication_standing_observations import (
    apply_project_observations,
    blocking_alerts,
    has_open_alert_of_kind,
    is_due,
    open_alert_count,
    project_standing_stats,
    repeat_blocked_ticks,
)
from sase.agents_sync._publication_standing_store import (
    MAX_STANDING_DETAIL_CHARS,
    STANDING_ALERTS_FILENAME,
    STANDING_ALERTS_SCHEMA_VERSION,
    STANDING_NOTIFICATION_SENDER,
    StandingReport,
    load_standing_alerts,
    save_standing_alerts,
)

log = logging.getLogger(__name__)

__all__ = [
    "MAX_STANDING_DETAIL_CHARS",
    "STANDING_ALERTS_FILENAME",
    "STANDING_ALERTS_SCHEMA_VERSION",
    "STANDING_NOTIFICATION_SENDER",
    "StandingReport",
    "apply_project_observations",
    "blocking_alerts",
    "has_open_alert_of_kind",
    "is_due",
    "load_standing_alerts",
    "open_alert_count",
    "project_standing_stats",
    "repeat_blocked_ticks",
    "report_standing_transition",
    "save_standing_alerts",
]
