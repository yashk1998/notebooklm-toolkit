"""Publish-slot planner: each dair-ai week owns one Tuesday and one Friday, 10:00 IST.

The slots of a week are the Tuesday and Friday of the Monday-to-Sunday calendar week right
after the dair-ai week's end date. Paper 1 gets the Tuesday and paper 2 the Friday, each at
least 24 h after planning. A slot that has passed, is too close or is held moves the paper to
the week's other free slot; with none left, the paper keeps its own slot and is "late"
(approval then publishes it immediately). A week never takes the following week's slots.
"""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

_SLOT_WEEKDAYS = (1, 4)  # Tuesday, Friday
_SLOT_TIME = time(10, 0)
_MIN_LEAD = timedelta(hours=24)


def _require_aware(value: datetime, name: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")
    return value


def week_slot_pair(week_end: date) -> tuple[datetime, datetime]:
    """Tuesday and Friday 10:00 IST of the Monday-to-Sunday week right after ``week_end``."""
    monday = week_end + timedelta(days=7 - week_end.weekday())
    tue, fri = (monday + timedelta(days=d) for d in _SLOT_WEEKDAYS)
    return datetime.combine(tue, _SLOT_TIME, tzinfo=IST), datetime.combine(fri, _SLOT_TIME, tzinfo=IST)


def plan_week_slots(week_end: date, planned_at: datetime, taken: set[datetime],
                    count: int = 2) -> list[datetime]:
    """Slots for the week's papers, in paper order (paper 1 first).

    A slot is usable when it is at least 24 h after ``planned_at`` and not in ``taken``
    (compared by instant). Each paper takes its own slot (paper 1 Tuesday, paper 2 Friday)
    when usable, else the week's other usable slot no paper took; failing both, it keeps its
    own slot and is late. Never returns a slot outside the week's pair.
    """
    if count not in (1, 2):
        raise ValueError("a week has slots for one or two papers")
    earliest = _require_aware(planned_at, "planned_at") + _MIN_LEAD
    held = {_require_aware(t, "taken item") for t in taken}
    pair = week_slot_pair(week_end)

    def usable(slot: datetime) -> bool:
        return slot >= earliest and slot not in held

    out: list[datetime | None] = [pair[i] if usable(pair[i]) else None for i in range(count)]
    for i in range(count):
        if out[i] is None:
            free = next((s for s in pair if usable(s) and s not in out), None)
            out[i] = free or pair[i]  # late: keeps its own (passed, too close or held) slot
    return out
