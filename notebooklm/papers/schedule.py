"""Publish-slot planner: Tuesday and Friday 10:00 IST, at least 24 h after staging."""

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

_SLOT_WEEKDAYS = (1, 4)  # Tuesday, Friday
_SLOT_TIME = time(10, 0)
_MIN_LEAD = timedelta(hours=24)


def _require_aware(value: datetime, name: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")
    return value


def next_free_slot(after: datetime, taken: set[datetime]) -> datetime:
    """Next Tue/Fri 10:00 IST that is >= ``after`` + 24 h and not in ``taken``.

    ``taken`` is compared by instant, so any tz-aware datetimes are accepted.
    """
    earliest = _require_aware(after, "after").astimezone(IST) + _MIN_LEAD
    taken_instants = {_require_aware(t, "taken item") for t in taken}

    day = earliest.date()
    while True:
        if day.weekday() in _SLOT_WEEKDAYS:
            slot = datetime.combine(day, _SLOT_TIME, tzinfo=IST)
            if slot >= earliest and slot not in taken_instants:
                return slot
        day += timedelta(days=1)


def plan_week_slots(staging_at: datetime, taken: set[datetime]) -> list[datetime]:
    """Two distinct free slots (earlier first) at least 24 h after ``staging_at``."""
    first = next_free_slot(staging_at, taken)
    second = next_free_slot(staging_at, taken | {first})
    return sorted([first, second])
