"""Shared offline Usage statistics loader (Textual-free).

Backs both ``sase stats usage`` and the Admin Center Statistics Usage view.
All history math lives in ``sase-core``; this package only resolves scope,
validates selectors, and projects the Rust wire into presentation models.
"""

from sase.stats.usage.loader import UsageStatsUsageError, load_usage_stats
from sase.stats.usage.models import UsageStatsQuery, UsageStatsView

__all__ = [
    "UsageStatsQuery",
    "UsageStatsUsageError",
    "UsageStatsView",
    "load_usage_stats",
]
