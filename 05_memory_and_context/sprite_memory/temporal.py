from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

_WEEKDAYS: dict[str, int] = {
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
}

_PAST_DAYS_RE = re.compile(r"\b(?:past|last)\s+(\d{1,3})\s+days?\b", re.IGNORECASE)
_ON_WEEKDAY_RE = re.compile(
    r"\bon\s+(monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b",
    re.IGNORECASE,
)


def _normalize_utc(now: datetime | None) -> datetime:
    if now is None:
        return datetime.now(UTC)
    if now.tzinfo is None:
        return now.replace(tzinfo=UTC)
    return now.astimezone(UTC)


def _day_start(dt: datetime) -> datetime:
    return dt.replace(hour=0, minute=0, second=0, microsecond=0)


def _month_bounds(ref: datetime, *, previous: bool) -> tuple[datetime, datetime]:
    this_month = _day_start(ref).replace(day=1)
    if previous:
        prev_end = this_month
        prev_start = (this_month - timedelta(days=1)).replace(day=1)
        return prev_start, prev_end
    next_month = (this_month + timedelta(days=32)).replace(day=1)
    return this_month, next_month


def parse_time_window(
    text: str,
    now: datetime | None = None,
) -> tuple[str | None, str | None, str]:
    """Parse natural-language time phrases into (since_iso, until_iso, label) in UTC."""
    low = text.strip().lower()
    if not low:
        return None, None, ""
    ref = _normalize_utc(now)
    today = _day_start(ref)

    if re.search(r"\byesterday\b", low):
        return (today - timedelta(days=1)).isoformat(), today.isoformat(), "yesterday"
    if re.search(r"\btoday\b", low):
        return today.isoformat(), (today + timedelta(days=1)).isoformat(), "today"

    m_days = _PAST_DAYS_RE.search(low)
    if m_days:
        days = max(1, min(365, int(m_days.group(1))))
        since = ref - timedelta(days=days)
        until = max(ref, today + timedelta(days=1))
        return since.isoformat(), until.isoformat(), f"past {days} days"

    week_start = today - timedelta(days=today.weekday())
    if re.search(r"\blast\s+week\b", low):
        return (week_start - timedelta(days=7)).isoformat(), week_start.isoformat(), "last week"
    if re.search(r"\bthis\s+week\b", low):
        return week_start.isoformat(), (week_start + timedelta(days=7)).isoformat(), "this week"

    if re.search(r"\blast\s+month\b", low):
        start, end = _month_bounds(ref, previous=True)
        return start.isoformat(), end.isoformat(), "last month"
    if re.search(r"\bthis\s+month\b", low):
        start, end = _month_bounds(ref, previous=False)
        return start.isoformat(), end.isoformat(), "this month"

    m_wd = _ON_WEEKDAY_RE.search(low)
    if m_wd:
        name = m_wd.group(1).lower()
        target_wd = _WEEKDAYS[name]
        delta_days = (today.weekday() - target_wd) % 7
        day = today - timedelta(days=delta_days)
        return day.isoformat(), (day + timedelta(days=1)).isoformat(), f"on {name}"

    return None, None, ""
