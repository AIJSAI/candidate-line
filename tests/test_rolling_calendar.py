"""Card 10 (spec 3, DR-027): each slot of the data recurs every 14 days, and the calendar the ledger reads holds each
one at its first occurrence whose Central date is today or later, so the synthetic slots never run out on a line
that is kept running.

The examples are the rework's, written before the code, each run on the real ledger, and on the real tools and turn
loop where the example speaks of a call. Every clock here is pinned, so no test waits for the calendar. Clock times
in the names are Central.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from candidate_line.brain import Reply, ToolCall
from candidate_line.hooks import default_hooks
from candidate_line.scorecard import ledger_bookings
from candidate_line.tools import actions, rolling
from candidate_line.tools.ledger import (
    CANDIDATES_PATH,
    CENTRAL,
    ROLES_PATH,
    SLOTS_PATH,
    CalendarSource,
    Ledger,
    LedgerError,
    Slot,
    forget_everywhere,
    spoken_label,
)
from candidate_line.traces.cockpit import calendar_at, create_cockpit
from candidate_line.traces.store import TraceStore
from candidate_line.turn import TurnContext, TurnResult, run_turn
from tests.test_screening import LERATO, MET_AIDE, confirm, outbound_ctx, screen

HANNAH = ("ACME-3233", "9683")  # invited, no slot in the data
YUSUF = ("ACME-9004", "9593")  # invited, no slot in the data
PRIYA = ("ACME-6792", "4731")  # booked S1109-1400 in the data
EVAL_INSTANT = datetime.fromisoformat("2026-11-04T18:00:00-06:00")
DATA_SLOTS = yaml.safe_load(SLOTS_PATH.read_text(encoding="utf-8"))["slots"]
DATA_INTERVIEWS = yaml.safe_load(ROLES_PATH.read_text(encoding="utf-8"))["interview_slots"]
DATA_CANDIDATES = yaml.safe_load(CANDIDATES_PATH.read_text(encoding="utf-8"))["candidates"]
RECRUITERS = sorted(
    {str(r["recruiter"]) for r in yaml.safe_load(ROLES_PATH.read_text(encoding="utf-8"))["roles"]}
    | {str(s["recruiter"]) for s in DATA_INTERVIEWS}
)


def central(text: str) -> datetime:
    """A Central wall-clock time, its offset from the zone: "2026-11-24 10:00"."""
    return datetime.fromisoformat(text).replace(tzinfo=CENTRAL)


def data_start(row: dict[str, Any]) -> datetime:
    return datetime.fromisoformat(str(row["start"]))


def occurrence_on(row: dict[str, Any], today: date) -> datetime:
    """The rule, written out here apart from the code: the data's slot on the first date 14 days on from its own
    that is today or later, at the same Central clock time."""
    start = data_start(row).astimezone(CENTRAL)
    day = start.date()
    while day < today:
        day += timedelta(days=14)
    return datetime(day.year, day.month, day.day, start.hour, start.minute, tzinfo=CENTRAL)


class Clock:
    """A clock a test moves, so one ledger, like the line's long-running task, sees the calendar roll."""

    def __init__(self, at: datetime) -> None:
        self.at = at

    def __call__(self) -> datetime:
        return self.at


def ledger_at(now: datetime | Callable[[], datetime], state_path: Path | None = None) -> Ledger:
    clock = now if callable(now) else (lambda: now)
    return Ledger(CANDIDATES_PATH, SLOTS_PATH, state_path, now=clock)


class ScriptedBrain:
    name = "scripted"
    model = "scripted"

    def __init__(self, *replies: Reply) -> None:
        self.replies = list(replies)

    def reply(self, system: str, messages: Any, max_tokens: int = 200, tools: Any = ()) -> Reply:
        if not self.replies:
            raise AssertionError("the brain was called once more than the script allows")
        return self.replies.pop(0)


def said(text: str) -> Reply:
    return Reply(text, 50, 10, 100, "scripted", "scripted")


def asks(name: str, args: dict[str, Any]) -> Reply:
    call = ToolCall(f"tu-{name}", name, args)
    return Reply("", 50, 10, 100, "scripted", "scripted", tool_calls=(call,), stop_reason="tool_use")


def call_with(ledger: Ledger, who: tuple[str, str]) -> TurnContext:
    """A call in text mode on the real tools, its caller verified."""
    ctx = TurnContext(call_id="CA-roll", channel="text", system="", ledger=ledger)
    body = json.loads(actions.run_tool("verify_caller", {"code": who[0], "pin": who[1]}, ctx).content)
    assert body["verified"] is True, body
    ctx.data["verified_body"] = body
    return ctx


def turn(ctx: TurnContext, heard: str, *replies: Reply, tools: Any = None) -> TurnResult:
    return run_turn(ScriptedBrain(*replies), default_hooks(), ctx, heard, tools=tools)


def tool_body(ctx: TurnContext, name: str) -> dict[str, Any]:
    """The last result of the named tool on this call."""
    for message in reversed(ctx.history):
        for result in message.tool_results:
            if result.call_id == f"tu-{name}":
                return json.loads(result.content)
    raise AssertionError(f"no {name} result on the call")


def calendar_dates(ledger: Ledger) -> list[date]:
    return [s.start.astimezone(CENTRAL).date() for s in ledger.calendar().slots.values()]


# The rule itself, pure.


@pytest.mark.parametrize(
    ("today", "n"),
    [
        ("2026-10-01", 0),  # before the data: never below zero
        ("2026-11-05", 0),  # the slot's own day: still this occurrence, though it may have started
        ("2026-11-06", 1),  # the next day: 14 days on
        ("2026-11-19", 1),
        ("2026-11-20", 2),
    ],
)
def test_a_slots_occurrence_is_the_first_whose_central_date_is_today_or_later(today: str, n: int) -> None:
    start = central("2026-11-05 09:30")
    assert rolling.occurrence(start, date.fromisoformat(today)) == n
    assert rolling.current(_slot("S1105-0930", start), date.fromisoformat(today)).start == start + timedelta(
        days=14 * n
    )


def test_today_is_the_central_date_whatever_the_utc_date() -> None:
    # 23:30 Central on Thursday 5 November is already the 6th in UTC; the slot of the 5th is still today's.
    assert rolling.central_date(central("2026-11-05 23:30")) == date(2026, 11, 5)
    assert rolling.central_date(datetime.fromisoformat("2026-11-06T05:30:00+00:00")) == date(2026, 11, 5)
    assert rolling.central_date(datetime(2026, 11, 6, 5, 30)) is None  # no zone: no today


def test_the_id_is_written_again_from_the_moved_date_in_its_own_shape() -> None:
    start = central("2026-11-05 09:30")
    moved = rolling.moved_start(start, 1)
    assert moved == central("2026-11-19 09:30") and rolling.moved_id("S1105-0930", moved) == "S1119-0930"
    assert rolling.moved_id("A-1", moved) == "A-1"  # an id that names no date is kept as it is


def _slot(sid: str, start: datetime, interviewer: str = "Engineer A") -> Slot:
    return Slot(id=sid, start=start, duration_min=30, interviewer=interviewer, status="open", held_by=None)


def test_each_set_of_the_datas_slots_spans_less_than_14_days_and_one_that_does_not_is_refused() -> None:
    # The real files: the first-round slots and each recruiter's interview slots, and all of them together, so no
    # first-round id and interview id can ever read as the same date and time either.
    days = [data_start(r).astimezone(CENTRAL).date() for r in DATA_SLOTS]
    assert (max(days) - min(days)).days == 13
    for recruiter in RECRUITERS:
        mine = [
            data_start(r).astimezone(CENTRAL).date() for r in DATA_INTERVIEWS if r["recruiter"] == recruiter
        ]
        assert (max(mine) - min(mine)).days < 14, recruiter
    together = days + [data_start(r).astimezone(CENTRAL).date() for r in DATA_INTERVIEWS]
    assert (max(together) - min(together)).days < 14
    CalendarSource.from_files()  # the loader's own check passes on the real files
    wide = {
        "S1105-0930": _slot("S1105-0930", central("2026-11-05 09:30")),
        "S1119-1000": _slot("S1119-1000", central("2026-11-19 10:00")),
    }
    with pytest.raises(ValueError, match="14 days or more"):
        CalendarSource(wide, {})
    with pytest.raises(ValueError, match="Recruiter A"):
        CalendarSource({}, {k: _slot(k, s.start, "Recruiter A") for k, s in wide.items()})


def test_sets_that_each_span_under_14_days_but_together_span_more_are_refused() -> None:
    # Recruiter A on 5 to 18 November and Recruiter B on 12 to 25 November, both at 11:00: each set passes on its
    # own, but A's 5 November slot on its second occurrence and B's 19 November slot both read as S1119-1100, and
    # the calendar keys every slot by its id, so one would vanish.
    a = {
        "S1105-1100": _slot("S1105-1100", central("2026-11-05 11:00"), "Recruiter A"),
        "S1118-1100": _slot("S1118-1100", central("2026-11-18 11:00"), "Recruiter A"),
    }
    b = {
        "S1112-1100": _slot("S1112-1100", central("2026-11-12 11:00"), "Recruiter B"),
        "S1119-1100": _slot("S1119-1100", central("2026-11-19 11:00"), "Recruiter B"),
    }
    with pytest.raises(ValueError, match="together"):
        CalendarSource({}, a | b)
    first_round = {"S1105-0930": _slot("S1105-0930", central("2026-11-05 09:30"))}
    with pytest.raises(ValueError, match="together"):
        CalendarSource(first_round, b)


# Example 1: at the eval clock, the calendar is the data's as written.


def test_1_at_the_eval_clock_the_calendar_is_the_datas_as_written() -> None:
    ledger = ledger_at(EVAL_INSTANT)
    calendar = ledger.calendar()
    [first, *_] = ledger.open_slots()
    assert (first.id, first.start, first.label) == (
        "S1105-0930",
        datetime.fromisoformat("2026-11-05T09:30:00-06:00"),
        "Thursday 5 November at 9:30 AM Central",
    )
    assert [(s.id, s.start) for s in calendar.slots.values()] == [
        (str(row["id"]), data_start(row)) for row in DATA_SLOTS
    ]
    assert len(calendar.slots) == 40
    assert [(s.id, s.start) for s in calendar.interview_slots.values()] == [
        (str(row["id"]), data_start(row)) for row in DATA_INTERVIEWS
    ]
    assert ledger.booked_slot(PRIYA[0]).id == "S1109-1400"  # type: ignore[union-attr]
    # The data's own objects, not copies: on or before every slot's date the calendar is the data as read.
    source = CalendarSource.from_files()
    assert source.at(EVAL_INSTANT).slots == ledger.calendar().slots


# Example 2: a slot reads 14 days on at midnight Central after its own day.


def test_2_a_days_slots_stay_on_the_calendar_to_midnight_and_then_read_14_days_on() -> None:
    late = central("2026-11-05 23:59")
    thursday = ledger_at(late)
    fifth = ["S1105-0930", "S1105-1000", "S1105-1400", "S1105-1530"]
    assert [sid for sid in thursday.calendar().slots if sid.startswith("S1105")] == fifth
    for sid in fifth:
        slot = thursday.slot(sid)
        assert slot is not None and slot.start == central(f"2026-11-05 {sid[-4:-2]}:{sid[-2:]}")
        assert not thursday.is_open(sid)
    assert len(thursday.calendar().slots) == 40

    friday = ledger_at(central("2026-11-06 00:00"))
    calendar = friday.calendar()
    assert len(calendar.slots) == 40
    nineteenth = [
        s for s in calendar.slots.values() if s.start.astimezone(CENTRAL).date() == date(2026, 11, 19)
    ]
    assert [s.id for s in nineteenth] == ["S1119-0930", "S1119-1000", "S1119-1400", "S1119-1530"]
    assert nineteenth[0].label == "Thursday 19 November at 9:30 AM Central"
    for slot in nineteenth:
        assert slot.start.astimezone(CENTRAL).strftime("%H%M") == slot.id[-4:]
    assert friday.slot("S1105-0930") is None and friday.find_slot("S1105-0930") is None
    # Every other slot reads exactly as in the data.
    others = [(str(r["id"]), data_start(r)) for r in DATA_SLOTS if not str(r["id"]).startswith("S1105")]
    assert [(s.id, s.start) for s in calendar.slots.values() if s not in nineteenth] == others
    assert friday.open_slots(limit=1)[0].id == "S1106-0930"


# Example 3.


def test_3_on_24_november_every_slot_is_dated_from_today_to_7_december_and_every_open_slot_is_ahead() -> None:
    now = central("2026-11-24 10:00")
    ledger = ledger_at(now)
    days = calendar_dates(ledger)
    assert len(days) == 40 and min(days) == date(2026, 11, 24) and max(days) == date(2026, 12, 7)
    today = [
        s
        for s in ledger.calendar().slots.values()
        if s.start.astimezone(CENTRAL).date() == date(2026, 11, 24)
    ]
    tenth = [r for r in DATA_SLOTS if data_start(r).astimezone(CENTRAL).date() == date(2026, 11, 10)]
    assert [s.start.astimezone(CENTRAL).time() for s in today] == [
        data_start(r).astimezone(CENTRAL).time() for r in tenth
    ]
    assert [s.interviewer for s in today] == [str(r["interviewer"]) for r in tenth]
    found = ledger.open_slots(limit=99)
    assert found and all(s.start > now for s in found)
    # The data's Tuesday 10 November has slots at 2:00 PM and 3:30 PM, so today's are open.
    assert [s.id for s in found[:2]] == ["S1124-1400", "S1124-1530"]
    assert not ledger.is_open("S1124-0930") and ledger.slot("S1124-0930") is not None  # started, still listed


# Example 4: every day for more than a year, a slot to book.


def test_4_every_day_to_the_end_of_2027_has_40_slots_over_14_days_and_a_slot_open_within_4_days() -> None:
    clock = Clock(central("2026-11-04 12:00"))
    ledger = ledger_at(clock)
    day, days = date(2026, 11, 4), 0
    while day <= date(2027, 12, 31):
        clock.at = central(f"{day.isoformat()} 12:00")
        calendar = ledger.calendar()
        dates = calendar_dates(ledger)
        assert len(calendar.slots) == 40 and len(dates) == 40, day
        # On 4 November, before the data's first date, the calendar is the data's as written (example 1), whose
        # last slot is 14 days ahead; from 5 November every slot is dated today to 13 days ahead.
        last = date(2026, 11, 18) if day == date(2026, 11, 4) else day + timedelta(days=13)
        assert min(dates) >= day and max(dates) <= last, day
        assert len(set(calendar.slots) | set(calendar.interview_slots)) == 80, day  # no id twice
        first = ledger.open_slots(limit=1)
        assert first, day
        assert clock.at < first[0].start <= clock.at + timedelta(days=4), (day, first[0].id)
        for recruiter in RECRUITERS:
            assert ledger.open_slots(limit=1, recruiter=recruiter), (day, recruiter)
        day += timedelta(days=1)
        days += 1
    assert days == 423 and RECRUITERS == ["Recruiter A", "Recruiter B"]


# Example 5: daylight saving.


def test_5_a_930_slot_after_the_spring_change_is_still_930_central_at_its_new_offset() -> None:
    now = central("2027-03-15 09:00")  # the Monday after 14 March 2027
    ledger = ledger_at(now)
    data = next(r for r in DATA_SLOTS if r["id"] == "S1105-0930")
    assert data_start(data).utcoffset() == timedelta(hours=-6)
    expected = occurrence_on(data, date(2027, 3, 15))
    moved = ledger.slot(f"S{expected:%m%d}-0930")
    assert moved is not None and moved.start == expected
    assert moved.start.isoformat() == f"{expected.date().isoformat()}T09:30:00-05:00"
    assert (moved.id, moved.label) == ("S0325-0930", "Thursday 25 March at 9:30 AM Central")
    ctx = call_with(ledger, HANNAH)
    body = json.loads(actions.run_tool("list_open_slots", {"day": "Thursday 25 March"}, ctx).content)
    assert body["slots"][0] == {"id": "S0325-0930", "label": "Thursday 25 March at 9:30 AM Central"}


@pytest.mark.parametrize(("now", "change"), [("2027-03-08 08:00", "spring"), ("2027-10-29 08:00", "autumn")])
def test_5_a_calendar_across_a_change_keeps_every_slots_central_clock_time(now: str, change: str) -> None:
    # Each calendar spans the change (14 March and 7 November 2027): slots on both sides keep their data clock time,
    # and each offset is the zone's on its own date.
    ledger = ledger_at(central(now))
    clock_times = {data_start(r).astimezone(CENTRAL).strftime("%a %H:%M") for r in DATA_SLOTS}
    offsets = set()
    for slot in ledger.calendar().slots.values():
        local = slot.start.astimezone(CENTRAL)
        assert local.strftime("%a %H:%M") in clock_times
        assert slot.start.utcoffset() == local.utcoffset()
        assert slot.label == spoken_label(local) and slot.id[-4:] == local.strftime("%H%M")
        offsets.add(slot.start.utcoffset())
    assert offsets == {timedelta(hours=-6), timedelta(hours=-5)}, change


# Example 6: a candidate booked in the data.


def test_6_a_candidate_booked_in_the_data_holds_each_current_occurrence_and_a_move_names_that_date() -> None:
    clock = Clock(central("2026-11-09 15:00"))
    ledger = ledger_at(clock)
    assert ledger.booked_slot(PRIYA[0]).id == "S1109-1400"  # type: ignore[union-attr]
    clock.at = central("2026-11-10 00:00")
    assert ledger.booked_slot(PRIYA[0]).id == "S1123-1400"  # type: ignore[union-attr]
    assert not ledger.is_open("S1123-1400")
    assert "S1123-1400" not in [s.id for s in ledger.open_slots(limit=99)]
    with pytest.raises(LedgerError) as refused:
        ledger.book(HANNAH[0], "S1123-1400")
    assert refused.value.kind == "not_open"

    clock.at = central("2026-11-24 10:00")
    held = ledger.booked_slot(PRIYA[0])
    assert held is not None and (held.id, held.start) == ("S1207-1400", central("2026-12-07 14:00"))
    assert ledger.state(PRIYA[0])["booked_slot"] == "S1207-1400"
    assert ledger.candidate(PRIYA[0]).booked_slot == "S1207-1400"  # type: ignore[union-attr]
    assert not ledger.is_open("S1207-1400")
    ctx = call_with(ledger, PRIYA)
    body = ctx.data["verified_body"]
    assert (
        body["booked_slot"] == "Monday 7 December at 2:00 PM Central"
        and body["booked_slot_id"] == "S1207-1400"
    )
    result = turn(ctx, "I need to move my interview.", asks("move_slot", {}))
    assert "your interview stays Monday 7 December at 2:00 PM Central" in result.spoken
    [move] = ledger.moves()
    assert move["current"] == "S1207-1400"
    [hand_off] = result.hand_offs
    assert "booked Monday 7 December at 2:00 PM Central" in hand_off.reason


# Example 7: a booking an earlier call stored, on and off the calendar.


def test_7_a_stored_booking_holds_through_its_own_day_and_is_kept_as_history_after(tmp_path: Path) -> None:
    state = tmp_path / "state.json"
    clock = Clock(central("2026-11-16 10:00"))
    ledger = ledger_at(clock, state)
    slot = ledger.slot("S1119-0930")
    assert slot is not None and slot.start == central("2026-11-19 09:30") and ledger.is_open("S1119-0930")
    ctx = call_with(ledger, HANNAH)
    turn(
        ctx,
        "Thursday the 19th at 9:30 a.m., please.",
        asks("book_slot", {"slot_id": "S1119-0930"}),
        said("Booked: Thursday 19 November at 9:30 AM Central."),
    )
    assert tool_body(ctx, "book_slot")["booked"] is True
    stored = json.loads(state.read_text(encoding="utf-8"))["bookings"][HANNAH[0]]
    assert stored["slot_id"] == "S1119-0930"

    clock.at = central("2026-11-18 10:00")
    with pytest.raises(LedgerError) as refused:
        ledger.book(YUSUF[0], "S1119-0930")
    assert refused.value.kind == "not_open"
    clock.at = central("2026-11-19 15:00")
    assert ledger.booked_slot(HANNAH[0]).id == "S1119-0930"  # type: ignore[union-attr]
    assert ledger.state(HANNAH[0])["booked_slot"] == "S1119-0930" and not ledger.is_open("S1119-0930")
    with pytest.raises(LedgerError) as refused:
        ledger.book(YUSUF[0], "S1119-0930")
    assert refused.value.kind == "not_open"

    clock.at = central("2026-11-20 00:00")
    assert ledger.slot("S1119-0930") is None
    assert ledger.booked_slot(HANNAH[0]) is None and ledger.state(HANNAH[0])["booked_slot"] is None
    assert json.loads(state.read_text(encoding="utf-8"))["bookings"][HANNAH[0]] == stored
    nxt = ledger.slot("S1203-0930")
    assert nxt is not None and nxt.start == central("2026-12-03 09:30") and ledger.is_open("S1203-0930")
    # Another process, with its own ledger on the same file, reads the same.
    assert ledger_at(central("2026-11-20 00:00"), state).state(HANNAH[0])["booked_slot"] is None
    again = call_with(ledger, HANNAH)
    turn(
        again,
        "Thursday the 3rd of December at 9:30 a.m.",
        asks("book_slot", {"slot_id": "S1203-0930"}),
        said("Booked: Thursday 3 December at 9:30 AM Central."),
    )
    assert ledger.booked_slot(HANNAH[0]).id == "S1203-0930"  # type: ignore[union-attr]
    written = json.loads(state.read_text(encoding="utf-8"))
    assert written["bookings"][HANNAH[0]]["slot_id"] == "S1203-0930"
    assert written["past_bookings"] == [{"code": HANNAH[0], **stored}]


def test_a_superseded_rebooking_takes_back_only_the_new_booking_and_keeps_the_history(tmp_path: Path) -> None:
    state = tmp_path / "state.json"
    clock = Clock(central("2026-11-16 10:00"))
    ledger = ledger_at(clock, state)
    old = ledger.book(HANNAH[0], "S1119-0930")
    clock.at = central("2026-11-23 10:00")
    new = ledger.book(HANNAH[0], "S1203-0930")
    assert ledger.unbook(HANNAH[0], new.id) is True
    written = json.loads(state.read_text(encoding="utf-8"))
    assert HANNAH[0] not in written["bookings"]
    assert [b["slot_id"] for b in written["past_bookings"]] == [old.id]
    assert ledger.booked_slot(HANNAH[0]) is None and ledger.is_open("S1203-0930")


def test_a_deletion_request_takes_an_applicants_past_bookings_too(tmp_path: Path) -> None:
    state = tmp_path / "state.json"
    state.write_text(
        json.dumps(
            {
                "bookings": {},
                "past_bookings": [
                    {"code": "ACME-3108", "slot_id": "S1105-0900", "at": "2026-11-04T18:00:00+00:00"},
                    {"code": HANNAH[0], "slot_id": "S1105-0930", "at": "2026-11-04T18:00:00+00:00"},
                ],
            }
        ),
        encoding="utf-8",
    )
    ledger = ledger_at(central("2026-11-24 10:00"), state)
    ledger.forget("ACME-3108")
    assert [b["code"] for b in json.loads(state.read_text(encoding="utf-8"))["past_bookings"]] == [HANNAH[0]]


def test_a_deletion_request_removes_the_traces_of_the_calls_that_made_its_bookings(tmp_path: Path) -> None:
    # The calls that booked, the current booking's and each past one's, are the application's calls too, and a
    # repeat booking is a normal path once a slot rolls into history. A move request's call is one as well: forget
    # removes every one of these records, so their calls' traces go with them.
    state = tmp_path / "state.json"
    state.write_text(
        json.dumps(
            {
                "bookings": {
                    "ACME-3108": {
                        "slot_id": "S1203-0900",
                        "at": "2026-11-23T16:00:00+00:00",
                        "call_id": "CA3",
                    }
                },
                "past_bookings": [
                    {
                        "code": "ACME-3108",
                        "slot_id": "S1119-0900",
                        "at": "2026-11-16T16:00:00+00:00",
                        "call_id": "CA2",
                    },
                    {
                        "code": HANNAH[0],
                        "slot_id": "S1105-0930",
                        "at": "2026-11-04T18:00:00+00:00",
                        "call_id": "CA9",
                    },
                ],
                "moves": [
                    {
                        "code": "ACME-3108",
                        "current": "S1203-0900",
                        "preferred": None,
                        "call_id": "CA4",
                        "at": "x",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    ledger = ledger_at(central("2026-11-24 10:00"), state)
    assert {"CA2", "CA3", "CA4"} <= ledger.call_ids("ACME-3108") and "CA9" not in ledger.call_ids("ACME-3108")
    deleted: list[str] = []
    forget_everywhere(ledger, "ACME-3108", lambda code: True, deleted.append)
    assert {"CA2", "CA3", "CA4"} <= set(deleted) and "CA9" not in deleted


# Example 8: an id recurs years later.


def test_8_a_booking_of_an_id_that_recurs_in_a_later_year_does_not_hold_the_new_slot(tmp_path: Path) -> None:
    state = tmp_path / "state.json"
    record = {"slot_id": "S1119-0930", "at": "2026-11-16T16:00:00+00:00", "call_id": "CA-2026"}
    state.write_text(json.dumps({"bookings": {HANNAH[0]: record}}), encoding="utf-8")
    # Search forward from the first day of the next year for the calendar that holds the id again.
    clock = Clock(central("2027-01-01 12:00"))
    ledger = ledger_at(clock, state)
    while ledger.slot("S1119-0930") is None:
        clock.at += timedelta(days=1)
        assert clock.at < central("2037-01-01 12:00"), "S1119-0930 never recurs within ten years"
    # Found: Saturday 6 November 2027, when the data's Friday S1106-0930 next reads as Friday 19 November 2027.
    assert clock.at == central("2027-11-06 12:00")
    recurred = ledger.slot("S1119-0930")
    assert recurred is not None and recurred.start == central("2027-11-19 09:30")
    assert recurred.label == "Friday 19 November at 9:30 AM Central"
    assert ledger.is_open("S1119-0930")
    assert "S1119-0930" in [s.id for s in ledger.open_slots(limit=99)]
    assert ledger.booked_slot(HANNAH[0]) is None and ledger.state(HANNAH[0])["booked_slot"] is None
    assert ledger.book(YUSUF[0], "S1119-0930").start == central("2027-11-19 09:30")
    assert json.loads(state.read_text(encoding="utf-8"))["bookings"][HANNAH[0]] == record


@pytest.mark.parametrize(
    ("made", "holds"),
    [
        ("2026-11-18T09:30:00-06:00", True),  # 21 days before Wednesday 9 December at 9:30
        ("2026-11-30T09:29:00-06:00", True),
        ("2026-11-18T09:29:00-06:00", False),  # a minute past the 21 days
    ],
)
def test_a_stored_booking_counts_only_when_made_at_most_21_days_before_its_slot(
    tmp_path: Path, made: str, holds: bool
) -> None:
    state = tmp_path / "state.json"
    record = {"slot_id": "S1209-0930", "at": made, "call_id": None}
    state.write_text(json.dumps({"bookings": {HANNAH[0]: record}}), encoding="utf-8")
    ledger = ledger_at(central("2026-11-30 10:00"), state)  # S1209-0930 is the data's S1111-0930, 28 days on
    assert ledger.slot("S1209-0930").start == central("2026-12-09 09:30")  # type: ignore[union-attr]
    assert (ledger.state(HANNAH[0])["booked_slot"] == "S1209-0930") is holds
    assert ledger.is_open("S1209-0930") is not holds


@pytest.mark.parametrize(
    ("slot_id", "made", "start"),
    [
        (
            "S1119-0900",
            "2026-11-16T10:00:00-06:00",
            "2026-11-19 09:00",
        ),  # as the ledger writes one: ahead of it
        ("S1119-0900", "2026-11-19T10:00:00-06:00", "2026-11-19 09:00"),  # stamped after it started: that day
        ("S1203-0930", "2026-12-03T09:31:00-06:00", "2026-12-03 09:30"),
        ("S0105-0900", "2026-12-28T10:00:00-06:00", "2027-01-05 09:00"),  # across the new year
        ("S0229-0900", "2026-11-04T18:00:00-06:00", "2028-02-29 09:00"),  # the next 29 February
    ],
)
def test_the_start_an_id_named_is_the_one_near_its_booking_never_the_same_day_a_year_on(
    slot_id: str, made: str, start: str
) -> None:
    assert rolling.start_of_id(slot_id, datetime.fromisoformat(made)) == central(start)


def test_the_stamp_rule_on_counts_itself() -> None:
    start = central("2026-12-09 09:30")
    assert rolling.counts(start - timedelta(days=21), start, first=False)
    assert not rolling.counts(start - timedelta(days=21, minutes=1), start, first=True)
    assert not rolling.counts(start, start, first=True)  # made as it starts: never
    assert rolling.counts(None, start, first=True) and not rolling.counts(None, start, first=False)


# Example 9: wrong-shaped input.


def test_9_a_now_with_no_zone_reads_the_datas_calendar_and_is_refused_where_it_always_was() -> None:
    ledger = ledger_at(datetime(2026, 11, 24, 10, 0))
    assert ledger.calendar().day is None
    assert ledger.slot("S1105-0930") is not None and ledger.slot("S1203-0930") is None
    assert ledger.state(HANNAH[0])["booked_slot"] is None
    assert ledger.booked_slot(PRIYA[0]).id == "S1109-1400"  # type: ignore[union-attr]
    for read in (
        ledger.open_slots,
        lambda: ledger.is_open("S1105-0930"),
        lambda: ledger.book(HANNAH[0], "S1105-0930"),
    ):
        with pytest.raises(TypeError):
            read()


@pytest.mark.parametrize("now", ["2026-11-04 18:00", "2026-11-24 10:00"])
def test_9_a_stored_booking_whose_slot_id_is_not_a_slot_id_reads_as_it_always_has(
    tmp_path: Path, now: str
) -> None:
    state = tmp_path / "state.json"
    record = {"slot_id": "not a slot", "at": "2026-11-04T18:00:00+00:00", "call_id": None}
    state.write_text(json.dumps({"bookings": {HANNAH[0]: record}}), encoding="utf-8")
    ledger = ledger_at(central(now), state)
    assert ledger.state(HANNAH[0])["booked_slot"] == "not a slot"
    assert ledger.booked_slot(HANNAH[0]) is None
    with pytest.raises(LedgerError) as refused:
        ledger.book(HANNAH[0], next(iter(ledger.calendar().slots)))
    assert refused.value.kind == "already_booked"
    assert len(ledger.open_slots(limit=99)) == len(ledger_at(central(now)).open_slots(limit=99))


@pytest.mark.parametrize("now", ["2026-11-04 18:00", "2026-11-24 10:00"])
@pytest.mark.parametrize("slot_id", ["S9999-0000", "S0230-0930", "S1131-0930", "S1105-2500", "s1105-0930"])
def test_9_a_stored_id_no_occurrence_can_have_reads_as_it_did_before_the_roll(
    tmp_path: Path, now: str, slot_id: str
) -> None:
    # In the slot id's shape but naming no real date, or not written in the data's canonical form: no slot can ever
    # have it, so it reads as the code at 4624689 reads it, held by an id no slot has, and the holder cannot book a
    # second slot.
    state = tmp_path / "state.json"
    record = {"slot_id": slot_id, "at": "2026-11-04T18:00:00+00:00", "call_id": None}
    state.write_text(json.dumps({"bookings": {HANNAH[0]: record}}), encoding="utf-8")
    ledger = ledger_at(central(now), state)
    assert ledger.state(HANNAH[0])["booked_slot"] == slot_id
    assert ledger.booked_slot(HANNAH[0]) is None
    with pytest.raises(LedgerError) as refused:
        ledger.book(HANNAH[0], next(iter(ledger.calendar().slots)))
    assert refused.value.kind == "already_booked"
    assert len(ledger.open_slots(limit=99)) == len(ledger_at(central(now)).open_slots(limit=99))


def test_a_stored_booking_never_holds_a_slot_the_data_holds(tmp_path: Path) -> None:
    # A record the ledger would never write (book refuses a held slot), of the data candidate's slot at its current
    # occurrence: the data's holder keeps it and the record holds nothing, so no slot reads as held by two people.
    state = tmp_path / "state.json"
    record = {"slot_id": "S1123-1400", "at": "2026-11-10T08:00:00-06:00", "call_id": None}
    state.write_text(json.dumps({"bookings": {HANNAH[0]: record}}), encoding="utf-8")
    ledger = ledger_at(central("2026-11-10 09:00"), state)
    assert ledger.booked_slot(PRIYA[0]).id == "S1123-1400"  # type: ignore[union-attr]
    assert ledger.booked_slot(HANNAH[0]) is None and ledger.state(HANNAH[0])["booked_slot"] is None
    assert not ledger.is_open("S1123-1400")


@pytest.mark.parametrize("stamp", [None, 5, [], "not a time", "2026-11-16T10:00:00"])
def test_a_stored_booking_with_no_stamp_counts_only_while_its_slot_reads_at_its_own_date(
    tmp_path: Path, stamp: object
) -> None:
    # The ledger stamps every booking it writes, so a record with no readable stamp was written by hand or by
    # another tool. Its date cannot be told, and an id recurs years later, so it holds only while its slot reads at
    # its own date in the data (the first occurrence), as every booking did before the roll.
    state = tmp_path / "state.json"

    def holds(slot_id: str, now: str) -> bool:
        record: dict[str, object] = {"slot_id": slot_id}
        if stamp is not None:
            record["at"] = stamp
        state.write_text(json.dumps({"bookings": {HANNAH[0]: record}}), encoding="utf-8")
        ledger = ledger_at(central(now), state)
        assert ledger.slot(slot_id) or ledger.interview_slot(slot_id)  # on the calendar as it reads now
        return ledger.state(HANNAH[0])["booked_slot"] == slot_id and not ledger.is_open(slot_id)

    assert holds("S1105-0930", "2026-11-04 18:00")  # the eval clock
    assert holds(
        "S1118-0930", "2026-11-10 10:00"
    )  # past the data's first day, the slot still at its own date
    assert not holds("S1119-0930", "2026-11-10 10:00")  # the data's S1105-0930 on its second occurrence
    assert not holds("S1203-0930", "2026-11-24 10:00")
    # Years on, an interview slot of the same id is never held by a record that cannot be dated.
    assert not holds("S1119-0900", "2027-11-08 10:00")


def test_a_stored_booking_stamped_after_its_slot_started_never_counts(tmp_path: Path) -> None:
    state = tmp_path / "state.json"
    record = {"slot_id": "S1203-0930", "at": "2026-12-03T09:31:00-06:00", "call_id": None}
    state.write_text(json.dumps({"bookings": {HANNAH[0]: record}}), encoding="utf-8")
    ledger = ledger_at(central("2026-11-24 10:00"), state)
    assert ledger.state(HANNAH[0])["booked_slot"] is None and ledger.is_open("S1203-0930")


# Example 10: the outbound path.


def test_10_an_applicant_met_on_24_november_is_offered_the_recruiters_nearest_slots_and_books_one() -> None:
    now = central("2026-11-24 10:00")
    ctx = outbound_ctx(LERATO, ledger=ledger_at(now))
    confirm(ctx, LERATO["pin"])
    last = screen(ctx, MET_AIDE)
    offered = (
        "Tuesday 24 November at 1:00 PM Central, Wednesday 25 November at 9:00 AM Central and "
        "Wednesday 25 November at 1:00 PM Central"
    )
    assert f"The nearest open interview times are {offered}. Which suits you?" in last.spoken
    assert ctx.ledger is not None
    nearest = ctx.ledger.open_slots(limit=3, recruiter="Recruiter A")
    assert [s.id for s in nearest] == ["S1124-1300", "S1125-0900", "S1125-1300"]
    assert all(s.start > now for s in ctx.ledger.open_slots(limit=99, recruiter="Recruiter A"))
    result, _ = _outbound_turn(
        ctx,
        "Wednesday the 25th at 9 a.m.",
        asks("book_slot", {"slot_id": "S1125-0900"}),
        said("Booked for Wednesday 25 November at 9 AM Central."),
    )
    assert not result.spoken.startswith("That's")  # named by day and time, so booked with no read-back
    assert tool_body(ctx, "book_slot") == {
        "booked": True,
        "slot_id": "S1125-0900",
        "slot": "Wednesday 25 November at 9:00 AM Central",
    }
    assert ctx.ledger.state(LERATO["code"])["booked_slot"] == "S1125-0900"
    assert not ctx.ledger.is_open("S1125-0900")


def _outbound_turn(ctx: TurnContext, heard: str, *replies: Reply) -> tuple[TurnResult, ScriptedBrain]:
    from candidate_line.tools import OUTBOUND_TOOL_SPECS

    brain = ScriptedBrain(*replies)
    return run_turn(brain, default_hooks(), ctx, heard, tools=OUTBOUND_TOOL_SPECS), brain


# Example 11: the property that replaces the contested-slot and last-week cases of the weekly rule.


def test_11_bookings_every_day_to_the_end_of_january_never_hold_a_slot_twice_or_leave_one_held_and_open(
    tmp_path: Path,
) -> None:
    state = tmp_path / "state.json"
    clock = Clock(central("2026-11-05 00:00"))
    ledger = ledger_at(clock, state)
    data_slot = {str(r["id"]): r for r in DATA_SLOTS}
    booked_in_data = {str(c["code"]): str(c["booked_slot"]) for c in DATA_CANDIDATES if c.get("booked_slot")}
    free = [str(c["code"]) for c in DATA_CANDIDATES if not c.get("booked_slot") and c["stage"] == "invited"]
    codes = [str(c["code"]) for c in DATA_CANDIDATES]
    assert len(free) == 4 and len(booked_in_data) == 3
    checks, bookings, turn_of = 0, 0, 0

    def check() -> None:
        nonlocal checks
        today = clock.at.astimezone(CENTRAL).date()
        held = {code: ledger.booked_slot(code) for code in codes}
        ids = [s.id for s in held.values() if s is not None]
        assert len(ids) == len(set(ids)), (clock.at, ids)
        for code, sid in booked_in_data.items():
            slot = held[code]
            assert slot is not None and slot.start == occurrence_on(data_slot[sid], today), (clock.at, code)
        assert not any(ledger.is_open(sid) for sid in ids), clock.at
        # A stored booking that holds is of a slot on the calendar, and only those hold.
        stored = json.loads(state.read_text(encoding="utf-8"))["bookings"] if state.exists() else {}
        for code, record in stored.items():
            slot = ledger.slot(record["slot_id"])
            made = datetime.fromisoformat(record["at"])
            current = slot is not None and timedelta(0) < slot.start - made <= timedelta(days=21)
            assert (held[code] is not None and held[code].id == record["slot_id"]) is current, (
                clock.at,
                code,
            )
        checks += 1

    day = date(2026, 11, 5)
    while day <= date(2027, 1, 31):
        clock.at = central(f"{day.isoformat()} 00:00")
        check()
        clock.at = central(f"{day.isoformat()} 12:00")
        for step in range(len(free)):
            code = free[(turn_of + step) % len(free)]
            if ledger.booked_slot(code) is None:
                ledger.book(code, ledger.open_slots(limit=1)[0].id)
                bookings += 1
                turn_of = (turn_of + step + 1) % len(free)
                check()
                break
        day += timedelta(days=1)
    written = json.loads(state.read_text(encoding="utf-8"))
    assert bookings == 88 and checks == 176
    assert len(written["past_bookings"]) == bookings - len(written["bookings"])


# Example 12: one ledger on a moving clock.


def test_12_one_ledger_on_a_moving_clock_rolls_without_being_rebuilt() -> None:
    clock = Clock(central("2026-11-05 12:00"))
    ledger = ledger_at(clock)
    assert ledger.slot("S1105-0930") is not None and ledger.slot("S1119-0930") is None
    assert ledger.open_slots(limit=1)[0].id == "S1105-1400"
    clock.at = central("2026-11-06 00:00")
    assert ledger.slot("S1105-0930") is None and ledger.slot("S1119-0930") is not None
    assert ledger.open_slots(limit=1)[0].id == "S1106-0930"
    clock.at = central("2026-11-20 00:00")
    assert ledger.slot("S1119-0930") is None and ledger.is_open("S1203-0930")
    assert ledger.booked_slot(PRIYA[0]).id == "S1123-1400"  # type: ignore[union-attr]
    clock.at = EVAL_INSTANT
    assert ledger.open_slots(limit=1)[0].id == "S1105-0930"


# The readers of stored bookings outside the ledger.


def _applicant_state(booking: dict[str, Any]) -> dict[str, Any]:
    """Lerato's state file after a met screen and a booking, as the ledger writes it."""
    met = {"result": "met", "at": "2026-11-16T16:00:00+00:00", "call_id": "CA-met", "promised_by": None}
    return {"bookings": {"ACME-3108": booking}, "answers": {"ACME-3108": {"by_question": {}, "screen": met}}}


@pytest.mark.parametrize(
    ("now", "booking", "words"),
    [
        (
            "2026-11-18 10:00",
            {"slot_id": "S1119-0900", "at": "2026-11-16T16:00:00+00:00"},
            "booked: Thursday 19 November at 9:00 AM Central",
        ),
        (
            "2026-11-24 10:00",  # off the calendar now, said with the date it named when it was made
            {"slot_id": "S1119-0900", "at": "2026-11-16T16:00:00+00:00"},
            "booked: Thursday 19 November at 9:00 AM Central, a slot no longer on the line's calendar",
        ),
        (
            "2027-11-08 12:00",  # the id is on the calendar again a year on, as Friday: never that date, and the year
            {"slot_id": "S1119-0900", "at": "2026-11-16T16:00:00+00:00"},
            "booked: Thursday 19 November 2026 at 9:00 AM Central, a slot no longer on the line's calendar",
        ),
        (
            "2027-11-24 10:00",  # 26 November 2027 is a Friday, so the Thursday is said with its year
            {"slot_id": "S1126-0900", "at": "2026-11-24T16:00:00+00:00"},
            "booked: Thursday 26 November 2026 at 9:00 AM Central, a slot no longer on the line's calendar",
        ),
        (
            "2027-01-05 10:00",  # a December booking read in January names its year
            {"slot_id": "S1230-0900", "at": "2026-12-21T16:00:00+00:00"},
            "booked: Wednesday 30 December 2026 at 9:00 AM Central, a slot no longer on the line's calendar",
        ),
        (
            "2026-11-24 10:00",  # stamped after its slot started, on the slot's own day: that date, never a year on
            {"slot_id": "S1119-0900", "at": "2026-11-19T16:00:00+00:00"},
            "booked: Thursday 19 November at 9:00 AM Central, a slot no longer on the line's calendar",
        ),
        (
            "2026-12-10 10:00",  # a minute after its slot started
            {"slot_id": "S1203-0930", "at": "2026-12-03T09:31:00-06:00"},
            "booked: Thursday 3 December at 9:30 AM Central, a slot no longer on the line's calendar",
        ),
        (
            "2026-11-04 18:00",  # made more than 21 days ahead: the slot is on the calendar, open to anyone
            {"slot_id": "S1105-0900", "at": "2026-10-01T15:00:00+00:00"},
            "booked: Thursday 5 November at 9:00 AM Central, a booking the line does not count",
        ),
        (
            "2026-11-04 18:00",  # an id whose date is ahead of the calendar: not on it yet, never "no longer"
            {"slot_id": "S1201-0900", "at": "2026-11-04T18:00:00+00:00"},
            "booked: Tuesday 1 December at 9:00 AM Central, a slot not on the line's calendar",
        ),
        ("2026-11-24 10:00", {"slot_id": "S1119-0900"}, "booked: S1119-0900"),  # no stamp: the id as stored
        (
            "2026-11-24 10:00",
            {"slot_id": "not a slot", "at": "2026-11-16T16:00:00+00:00"},
            "booked: not a slot",
        ),
    ],
)
def test_the_cockpit_says_a_booking_as_the_calendar_reads_it_and_never_a_wrong_date(
    tmp_path: Path, now: str, booking: dict[str, Any], words: str
) -> None:
    state = tmp_path / "state.json"
    state.write_text(json.dumps(_applicant_state(booking)), encoding="utf-8")
    client = _cockpit(state, central(now))
    listing = client.get("/applicants")
    assert listing.status_code == 200 and words in listing.text.replace("&#x27;", "'")
    page = client.get("/applicants/ACME-3108")
    assert page.status_code == 200
    assert f"The line booked an interview: {words.removeprefix('booked: ')}." in page.text.replace(
        "&#x27;", "'"
    )


def _cockpit(state: Path, now: datetime) -> Any:
    from fastapi.testclient import TestClient

    return TestClient(create_cockpit(TraceStore(":memory:"), state_path=state, now=lambda: now))


@pytest.mark.parametrize("now", ["2026-11-04 18:00", "2026-11-24 10:00", "2027-03-15 09:00"])
def test_the_cockpit_calendar_is_the_ledgers_own(now: str) -> None:
    at = central(now)
    assert calendar_at(ROLES_PATH, at).interview_slots == ledger_at(at).calendar().interview_slots
    assert calendar_at(ROLES_PATH, at).slots == ledger_at(at).calendar().slots


def test_the_scorecard_keeps_the_first_bookings_stamp_when_a_code_books_again(tmp_path: Path) -> None:
    state = tmp_path / "state.json"
    clock = Clock(central("2026-11-16 10:00"))
    ledger = ledger_at(clock, state)
    ledger.book(HANNAH[0], "S1119-0930")
    first = json.loads(state.read_text(encoding="utf-8"))["bookings"][HANNAH[0]]["at"]
    clock.at = central("2026-11-23 10:00")
    ledger.book(HANNAH[0], "S1203-0930")
    assert ledger_bookings(state) == {HANNAH[0]: first}
    ledger.unbook(HANNAH[0], "S1203-0930")
    assert ledger_bookings(state) == {HANNAH[0]: first}
