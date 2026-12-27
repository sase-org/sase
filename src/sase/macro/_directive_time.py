"""Duration and absolute-time argument parsing for ``%wait(time=...)``.

Used by :func:`sase.macro.directives.extract_prompt_directives` to
interpret ``%wait(time=5m)``, ``%wait(time=1h30m)``, ``%wait(time=2d)``,
``%wait(time=1430)``, and ``%wait(time=260418/0900)`` style arguments.
One day is always 86,400 seconds.
"""

import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta

from sase.core.time import local_now

from ._exceptions import DirectiveError

_DURATION_RE = re.compile(r"^(?:(\d+)d)?(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?$")
_HHMM_RE = re.compile(r"^\d{4}$")
_YYMMDD_HHMM_RE = re.compile(r"^(\d{6})/(\d{4})$")

_resolved_wait_until: ContextVar[str | None] = ContextVar(
    "sase_resolved_wait_until", default=None
)


@contextmanager
def scoped_resolved_wait_until(wait_until: str | None) -> Iterator[None]:
    """Let the absolute time that names *wait_until* keep that date.

    An agent's prompt is read again after its wait has begun, and often after
    the time has passed. Without this, ``1430`` would then mean tomorrow and a
    dated time would be rejected as past.
    """
    token = _resolved_wait_until.set(wait_until)
    try:
        yield
    finally:
        _resolved_wait_until.reset(token)


def _resolved_wait_target() -> datetime | None:
    value = _resolved_wait_until.get()
    if not value:
        return None
    try:
        target = datetime.fromisoformat(value)
    except ValueError:
        return None
    # Authored times are naive. Anything else is a deadline that SASE computed.
    return target if target.tzinfo is None else None


def parse_absolute_time(s: str) -> str | None:
    """Parse an absolute time string into an ISO 8601 target datetime.

    Supported formats:

    - **HHMM** — wait until that time today (wraps to tomorrow if past).
    - **yymmdd/HHMM** — wait until a specific date and time.

    Returns an ISO 8601 string (``YYYY-MM-DDTHH:MM:SS``) or ``None``
    if *s* does not match either format. A time that
    :func:`scoped_resolved_wait_until` names keeps its date.

    Raises:
        DirectiveError: If the time is invalid or a dated target is in the past.
    """
    m = _YYMMDD_HHMM_RE.match(s)
    if m:
        date_part, time_part = m.group(1), m.group(2)
        hh, mm = int(time_part[:2]), int(time_part[2:])
        if hh > 23 or mm > 59:
            raise DirectiveError(
                f"Invalid time '{time_part}' in '%wait(time={s})'"
                f" — hours must be 00-23 and minutes 00-59"
            )
        yy = int(date_part[:2])
        mo = int(date_part[2:4])
        dd = int(date_part[4:6])
        if mo < 1 or mo > 12:
            raise DirectiveError(
                f"Invalid month '{mo:02d}' in '%wait(time={s})' — month must be 01-12"
            )
        if dd < 1 or dd > 31:
            raise DirectiveError(
                f"Invalid day '{dd:02d}' in '%wait(time={s})' — day must be 01-31"
            )
        try:
            target = datetime(2000 + yy, mo, dd, hh, mm)
        except ValueError as exc:
            raise DirectiveError(
                f"Invalid date/time in '%wait(time={s})' — {exc}"
            ) from exc
        if target <= local_now() and target != _resolved_wait_target():
            raise DirectiveError(f"Target time '%wait(time={s})' is in the past")
        return target.isoformat()

    if _HHMM_RE.match(s):
        hh, mm = int(s[:2]), int(s[2:])
        if hh > 23 or mm > 59:
            raise DirectiveError(
                f"Invalid time '{s}' in '%wait(time={s})'"
                f" — hours must be 00-23 and minutes 00-59"
            )
        resolved = _resolved_wait_target()
        if resolved is not None and (resolved.hour, resolved.minute) == (hh, mm):
            return resolved.isoformat()
        now = local_now()
        target = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if target <= now:
            target += timedelta(days=1)
        return target.isoformat()

    return None


def parse_duration(s: str) -> float | None:
    """Parse a duration string like ``5m``, ``1h30m``, ``2d``, ``1d12h`` into seconds.

    Returns total seconds as a float, or ``None`` if *s* does not match the
    ``XdYhZmWs`` pattern. Units must appear in d > h > m > s order; each unit
    may appear at most once.
    """
    if not s or not s[0].isdigit():
        return None
    m = _DURATION_RE.match(s)
    if not m:
        return None
    days_s, hours_s, minutes_s, seconds_s = m.groups()
    if days_s is None and hours_s is None and minutes_s is None and seconds_s is None:
        return None
    days = int(days_s) if days_s else 0
    hours = int(hours_s) if hours_s else 0
    minutes = int(minutes_s) if minutes_s else 0
    seconds = int(seconds_s) if seconds_s else 0
    return float(days * 86400 + hours * 3600 + minutes * 60 + seconds)
