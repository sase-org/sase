"""Day-aware compact duration presentation.

One shared helper for the compact ``<H>h<M>m`` family once a duration
reaches 24 hours. Sub-day output is owned by each caller; this module only
renders totals of at least one day as ``<D>d<H>h<M>m``.
"""

from __future__ import annotations

SECONDS_PER_DAY = 86_400


def format_day_hour_minute(
    total_seconds: int, *, pad: bool = False, trim_zero: bool = False
) -> str:
    """Render a duration of at least one day as ``<D>d<H>h<M>m``.

    *days, rem* come from ``divmod(total_seconds, 86_400)``, then hours and
    minutes from the remainder; leftover seconds are dropped because
    day-scale displays tick once a minute.

    With *pad*, hours and minutes are zero-padded to two digits
    (``2d04h05m``); otherwise neither is padded (``2d4h5m``). With
    *trim_zero*, a zero minute unit is dropped (``2d04h``) and a zero hour
    plus zero minute collapses to days alone (``2d``); a zero hour between
    days and a non-zero minute is kept (``2d00h05m``) so the string always
    reads in D→H→M order. With *trim_zero* off, all three units always
    appear (``1d00h00m``).
    """
    total = max(0, int(total_seconds))
    days, rem = divmod(total, SECONDS_PER_DAY)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    hour_str = f"{hours:02d}" if pad else f"{hours}"
    minute_str = f"{minutes:02d}" if pad else f"{minutes}"
    if trim_zero:
        if hours == 0 and minutes == 0:
            return f"{days}d"
        if minutes == 0:
            return f"{days}d{hour_str}h"
    return f"{days}d{hour_str}h{minute_str}m"


__all__ = ["SECONDS_PER_DAY", "format_day_hour_minute"]
