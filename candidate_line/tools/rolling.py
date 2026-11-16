"""The rolling calendar: each of the data's slots recurs every 14 days (spec 3, DR-027).

Why recurrence and not new dates in the files: data/ regenerates byte for byte from a seed (DR-009) and the eval
cases name fixed dates at a pinned clock (EVAL_CLOCK), so the files keep their dates and the ledger reads each slot
at its current occurrence. Why 14 days: it is the length of the data's calendar, so the slots keep their weekdays
and the set stays a working fortnight. Why each slot on its own and not the whole calendar at once: a slot leaves
the calendar only when its own day is over, so a slot never moves while anyone could still be waiting for it, and
its next occurrence does not exist until its last one is over, so nobody can have booked that one first. Why Central
wall-clock time: the coordinator's day runs in Central time (data/slots.yaml), so a 9:30 AM slot is 9:30 AM on both
sides of a daylight-saving change and its UTC offset follows the zone.

Everything here is pure: no file, no clock. The ledger, the one place that reads the calendar, gives it the data's
slots and the time of the call.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import replace
from datetime import date, datetime, timedelta
from typing import Any, Protocol, cast
from zoneinfo import ZoneInfo

CENTRAL = ZoneInfo("America/Chicago")
# The length of the data's calendar: every slot recurs this many days after its last occurrence.
PERIOD_DAYS = 14
# An occurrence joins the calendar the day after the one before it, so a booking of it is made under 14 days before
# it starts. The 21 days kept from the first build is wider than that and still far short of the years after which
# the same id names another slot.
BOOKING_HORIZON = timedelta(days=21)
# The data's ids: S, the month and day, a hyphen, the Central clock time (S1105-0930).
_ID_SHAPE = re.compile(r"S(\d{2})(\d{2})-(\d{2})(\d{2})")


class _Dated(Protocol):
    @property
    def id(self) -> str: ...

    @property
    def start(self) -> datetime: ...


def central_date(now: datetime) -> date | None:
    """Today as the calendar counts it: the Central date of now. None for a now with no zone, so the calendar is
    the data's and every check that compares a slot with now refuses it as it always has."""
    return None if now.tzinfo is None else now.astimezone(CENTRAL).date()


def check_span(starts: Iterable[datetime], what: str) -> None:
    """Refuses a set of slots whose Central dates span 14 days or more: two of its slots could then read as the same
    date and time on one calendar, and the ledger would book one of them twice."""
    days = sorted(s.astimezone(CENTRAL).date() for s in starts)
    if days and (days[-1] - days[0]).days >= PERIOD_DAYS:
        raise ValueError(
            f"{what} span {days[0].isoformat()} to {days[-1].isoformat()}, 14 days or more; each slot recurs "
            "every 14 days, so two of them would fall on the same date (DR-027)"
        )


def occurrence(start: datetime, today: date) -> int:
    """How many periods on the slot's current occurrence is: the first whose Central date is today or later."""
    behind = (today - start.astimezone(CENTRAL).date()).days
    return max(0, -(-behind // PERIOD_DAYS))


def moved_start(start: datetime, n: int) -> datetime:
    """The start n periods later at the same Central clock time, in the zone it came in when that is a named zone."""
    if n == 0:
        return start
    wall = start.astimezone(CENTRAL).replace(tzinfo=None) + timedelta(days=PERIOD_DAYS * n)
    moved = wall.replace(tzinfo=CENTRAL)
    return moved.astimezone(start.tzinfo) if isinstance(start.tzinfo, ZoneInfo) else moved


def moved_id(slot_id: str, moved: datetime) -> str:
    """The id written again from the moved date in its own shape: S1105-0930 two weeks later is S1119-0930. An id
    in another shape names no date, so it is kept as it is."""
    found = _ID_SHAPE.fullmatch(slot_id)
    if found is None:
        return slot_id
    return f"S{moved.astimezone(CENTRAL):%m%d}-{found.group(3)}{found.group(4)}"


def current[SlotT: _Dated](slot: SlotT, today: date | None) -> SlotT:
    """The slot at its current occurrence, its id written again from that date. With no today, or on or before the
    slot's own date, it is the slot as read."""
    n = 0 if today is None else occurrence(slot.start, today)
    if n == 0:
        return slot
    start = moved_start(slot.start, n)
    # replace() keeps every other field (the interviewer, the status, held_by): a hold moves with its slot.
    return cast(SlotT, replace(cast(Any, slot), id=moved_id(slot.id, start), start=start))


def roll[SlotT: _Dated](slots: Mapping[str, SlotT], today: date | None) -> dict[str, SlotT]:
    """Each slot at its current occurrence, keyed by its id there, nearest first. With no today, or on or before
    the date of every slot, it is the data as read."""
    moved = sorted((current(slot, today) for slot in slots.values()), key=lambda s: s.start)
    return {slot.id: slot for slot in moved}


def counts(made: datetime | None, start: datetime, first: bool) -> bool:
    """Whether a stored booking made at `made` holds the occurrence of a slot that starts at `start`. A booking is
    made before its slot starts and at most 21 days before it. A record with no stamp the ledger can read counts
    only while the slot reads at its own date in the data (`first`), as every booking did before the roll: the
    ledger stamps each one it writes, so its date cannot be told, and an id recurs years later."""
    if made is None:
        return first
    return timedelta(0) < start - made <= BOOKING_HORIZON


def names_a_date(slot_id: str) -> bool:
    """Whether an id in the data's shape names a real month, day and clock time, so some occurrence can have it
    (29 February counts)."""
    found = _ID_SHAPE.fullmatch(slot_id)
    if found is None:
        return False
    month, day, hour, minute = (int(x) for x in found.groups())
    try:
        datetime(2028, month, day, hour, minute)
    except ValueError:
        return False
    return True


def start_of_id(slot_id: str, made: datetime | None) -> datetime | None:
    """The start a stored id named when it was booked: the first Central date with the id's month, day and clock
    time after 21 days before the booking was made, because a slot is booked only before it starts and at most 21
    days ahead. None when the id names no date or the booking has no stamp, so a reader shows the id as stored and
    never a guessed date."""
    found = _ID_SHAPE.fullmatch(slot_id)
    if found is None or made is None or made.tzinfo is None:
        return None
    month, day, hour, minute = (int(x) for x in found.groups())
    # From 21 days before the booking: one the ledger wrote names a start ahead of it, and a record stamped after
    # its slot started (never the ledger's) still names the date it was made near, never the same day a year on.
    after = made.astimezone(CENTRAL) - BOOKING_HORIZON
    # Five years reach the next 29 February from any date.
    for year in range(after.year, after.year + 5):
        try:
            start = datetime(year, month, day, hour, minute, tzinfo=CENTRAL)
        except ValueError:
            continue  # 29 February in a year that has none, or a month or hour out of range
        if start > after:
            return start
    return None
