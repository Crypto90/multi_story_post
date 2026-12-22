"""Time helpers. The database only ever stores UTC; repeats are computed in local wall-clock time."""

from __future__ import annotations

import calendar
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

UTC = timezone.utc
REPEATS = ("", "daily", "weekdays", "weekly", "biweekly", "monthly")


def now() -> datetime:
    return datetime.now(UTC)


def iso(value: datetime) -> str:
    if value.tzinfo is None:
        raise ValueError("a time needs a timezone")
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse(value: str, tz: str = "") -> datetime:
    """Read a time. Without an offset it is the time on the clock in ``tz``."""
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        if not tz:
            raise ValueError("a time needs a timezone")
        parsed = parsed.replace(tzinfo=zone(tz))
    if not 1970 < parsed.year < 9999:  # the edges of the calendar overflow in other time zones
        raise ValueError("this year is out of range")
    return parsed.astimezone(UTC)


def zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name or "UTC")
    except (ZoneInfoNotFoundError, ValueError, OSError) as error:
        raise ValueError(f"unknown time zone: {name}") from error


def _step(local: datetime, repeat: str, anchor_day: int) -> datetime:
    if repeat == "daily":
        return local + timedelta(days=1)
    if repeat == "weekdays":
        local += timedelta(days=1)
        while local.weekday() >= 5:
            local += timedelta(days=1)
        return local
    if repeat == "weekly":
        return local + timedelta(days=7)
    if repeat == "biweekly":
        return local + timedelta(days=14)
    if repeat == "monthly":
        year, month = (local.year + 1, 1) if local.month == 12 else (local.year, local.month + 1)
        day = min(anchor_day, calendar.monthrange(year, month)[1])
        return local.replace(year=year, month=month, day=day)
    raise ValueError(f"unknown repeat: {repeat}")


def next_occurrence(previous: datetime, repeat: str, tz: str, after: datetime, anchor_day: int = 0, anchor_time: str = "") -> datetime:
    """The first repeat of ``previous`` that lies after ``after``.

    Works on naive local time so that 18:00 stays 18:00 when the clocks change.
    ``anchor_day`` keeps a monthly post of the 31st on the 31st after a shorter month, and ``anchor_time`` ("HH:MM")
    a post of 02:30 at 02:30 after the night in which that time was skipped.
    """
    where = zone(tz)
    local = previous.astimezone(where).replace(tzinfo=None)
    anchor = anchor_day or local.day
    if anchor_time:
        hour, minute = map(int, anchor_time.split(":"))
        local = local.replace(hour=hour, minute=minute)
        eve = local - timedelta(days=1)
        if eve.replace(tzinfo=where).astimezone(UTC) == previous:  # Greenland skips the last hour of a day: 23:30 was moved past midnight
            local = eve
    while True:
        local = _step(local, repeat, anchor)
        candidate = local.replace(tzinfo=where).astimezone(UTC)
        if candidate > after:
            return candidate


def next_slot(slots: list[dict], tz: str, after: datetime, taken: set[str]) -> datetime | None:
    """The next free queue slot. ``slots`` holds {weekday: 0-6 (Monday first), time: "HH:MM"}."""
    where = zone(tz)
    today = after.astimezone(where).replace(tzinfo=None, hour=0, minute=0, second=0, microsecond=0)
    ordered = sorted(slots, key=lambda slot: slot["time"])
    for offset in range(0, 366):
        day = today + timedelta(days=offset)
        for slot in ordered:
            if slot["weekday"] != day.weekday():
                continue
            hour, minute = (int(part) for part in slot["time"].split(":"))
            candidate = day.replace(hour=hour, minute=minute, tzinfo=where).astimezone(UTC)
            if candidate > after and iso(candidate) not in taken:
                return candidate
    return None
