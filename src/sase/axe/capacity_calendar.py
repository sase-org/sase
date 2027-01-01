"""Local days as spans of Unix time, in SASE's configured zone."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sase.core.time import get_timezone, local_timezone_name


@dataclass(frozen=True, slots=True)
class LocalDay:
    """One local day, from its midnight up to the next one."""

    date: date
    start: int
    end: int

    @property
    def seconds(self) -> int:
        """Return its length: 82800 or 90000 when the clocks change."""
        return self.end - self.start


def local_day(day: date) -> LocalDay:
    """Return the span of *day*."""
    return LocalDay(day, _midnight(day), _midnight(day + timedelta(days=1)))


def local_date(moment: float) -> date:
    """Return the local date of a Unix time."""
    return datetime.fromtimestamp(moment, get_timezone()).date()


def zone_name() -> str:
    """Return the name of the zone that bounds the days."""
    return local_timezone_name() or str(get_timezone())


def split_at_midnight(start: float, end: float) -> Iterator[tuple[float, float]]:
    """Cut the span from *start* to *end* at every local midnight inside it."""
    while start < end:
        cut = min(end, float(local_day(local_date(start)).end))
        yield start, cut
        start = cut


def _midnight(day: date) -> int:
    return int(
        datetime(day.year, day.month, day.day, tzinfo=get_timezone()).timestamp()
    )


__all__ = ["LocalDay", "local_date", "local_day", "split_at_midnight", "zone_name"]
