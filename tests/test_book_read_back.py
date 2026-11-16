"""Guard 1 of card 09 (spec 3.3, DR-026): book_slot writes a booking only on the caller's own day and time, or on a
yes to the read-back the line said by code on the turn before; any other pick is read back and kept for one turn.

The examples are the brief's, written before the code: slot A is Monday 16 November at 9:30 AM Central
(S1116-0930), slot B the same Monday at 2:00 PM (S1116-1400), slot C Tuesday 17 November at 9:30 AM (S1117-0930).
The turns run through run_turn with a scripted brain and the real in-memory ledger, whose clock is pinned to the
evening of 4 November, so no test waits for the calendar.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import pytest

from candidate_line.brain import Message, Reply, ToolCall
from candidate_line.hooks import default_hooks
from candidate_line.tools import OUTBOUND_TOOL_SPECS, actions
from candidate_line.tools.actions import BOOK_READ_BACK_LINE, names_slot
from candidate_line.tools.ledger import CANDIDATES_PATH, SLOTS_PATH, Ledger
from candidate_line.turn import TurnContext, TurnResult, run_turn

NOW = datetime(2026, 11, 4, 18, 0, tzinfo=UTC)
HANNAH = ("ACME-3233", "9683")  # invited, no slot
PRIYA = ("ACME-6792", "4731")  # holds S1109-1400
A, B, C = "S1116-0930", "S1116-1400", "S1117-0930"
A_LABEL = "Monday 16 November at 9:30 AM Central"
# The nearest open Monday at 9:30 on the pinned clock. A weekday with no day of the month names only the earliest open
# slot it fits (review of card 09, decision 2), so the brief's example 3 holds with this slot as its slot A.
NEAREST_A = "S1109-0930"
NEAREST_A_LABEL = "Monday 9 November at 9:30 AM Central"
B_LABEL = "Monday 16 November at 2:00 PM Central"
A_START = datetime.fromisoformat("2026-11-16T09:30:00-06:00")
B_START = datetime.fromisoformat("2026-11-16T14:00:00-06:00")
C_START = datetime.fromisoformat("2026-11-17T09:30:00-06:00")


class ScriptedBrain:
    """Returns its replies in order; one call too many fails the test."""

    name = "scripted"
    model = "scripted"

    def __init__(self, *replies: Reply) -> None:
        self.replies = list(replies)

    def reply(self, system: str, messages: list[Message], max_tokens: int = 200, tools: Any = ()) -> Reply:
        if not self.replies:
            raise AssertionError("the brain was called once more than the script allows")
        return self.replies.pop(0)


def said(text: str) -> Reply:
    return Reply(text, 50, 10, 100, "scripted", "scripted")


def books(slot_id: str) -> Reply:
    call = ToolCall("tu-book", "book_slot", {"slot_id": slot_id})
    return Reply("", 50, 10, 100, "scripted", "scripted", tool_calls=(call,), stop_reason="tool_use")


def verified(who: tuple[str, str] = HANNAH) -> TurnContext:
    ctx = TurnContext(
        call_id="CA-test",
        channel="text",
        system="",
        ledger=Ledger(CANDIDATES_PATH, SLOTS_PATH, None, now=lambda: NOW),
    )
    body = json.loads(actions.run_tool("verify_caller", {"code": who[0], "pin": who[1]}, ctx).content)
    assert body["verified"] is True
    return ctx


def turn(ctx: TurnContext, heard: str, *replies: Reply, tools: Any = None) -> TurnResult:
    return run_turn(ScriptedBrain(*replies), default_hooks(), ctx, heard, tools=tools)


def last_tool(ctx: TurnContext) -> dict[str, Any]:
    return json.loads(ctx.history[-2].tool_results[0].content)


def booked(ctx: TurnContext, code: str = HANNAH[0]) -> str | None:
    assert ctx.ledger is not None
    return ctx.ledger.state(code)["booked_slot"]


def pick_then_confirm(ctx: TurnContext, heard: str, slot_id: str) -> TurnResult:
    """The pick turn: book_slot is called; a read-back is said by code with no further model call."""
    return turn(ctx, heard, books(slot_id))


# The words.


@pytest.mark.parametrize(
    ("words", "start"),
    [
        ("Monday at 9:30 works.", A_START),
        ("nine thirty on the sixteenth", A_START),
        ("half past nine Monday", A_START),
        ("Monday at 2", B_START),
        ("Monday at 2 p.m., please", B_START),
        ("Monday at two o'clock", B_START),
        ("Monday 930", A_START),
        ("Monday the 16th at 9:30 a.m.", A_START),
        ("16 November at nine thirty", A_START),
        ("Tuesday at 9:30.", C_START),
        ("Monday 9.30am", A_START),
        ("Monday 9 30 am", A_START),
        ("Monday at 14:00", B_START),
    ],
)
def test_the_callers_own_day_and_time_name_the_slot(words: str, start: datetime) -> None:
    assert names_slot(words, start)


@pytest.mark.parametrize(
    ("words", "start"),
    [
        ("The first one sounds good.", A_START),
        ("Monday.", A_START),
        ("9:30", A_START),
        ("Tuesday at 9:30.", A_START),
        ("Monday at 2", A_START),
        ("Monday at 9:30 p.m.", A_START),
        ("Monday at 10:30", A_START),
        ("Monday or Tuesday, at 9:30 or 2", A_START),
        ("The first one on the sixteenth", A_START),
        ("Monday 16 November 2026", A_START),
        ("Monday the seventeenth at 9:30", A_START),
        ("Yes, please.", A_START),
        ("", A_START),
        # A negation, a hedge or a choice still open settles on no slot (review of card 09).
        ("Not Monday at 9:30, the other one.", A_START),
        ("Monday, not at 9:30", A_START),
        ("I can't do Monday at 9:30", A_START),
        ("Monday at 9:30 doesn't work for me.", A_START),
        ("Tuesday or Monday at 9:30", A_START),
        ("Monday at nine thirty or ten", A_START),
        ("Monday at 9:30 or later", A_START),
        ("Monday at 2 or 3", B_START),
        ("No, not Thursday at one.", datetime.fromisoformat("2026-11-05T13:00:00-06:00")),
        # "at one of those" holds no time.
        ("Thursday at one of those times", datetime.fromisoformat("2026-11-05T13:00:00-06:00")),
        # Four digits run together are a PIN or a code as often as a time, so they are never read as one.
        ("My PIN is 0930, Monday please", A_START),
        ("Monday at 1400", B_START),
    ],
)
def test_words_that_miss_the_day_or_the_time_do_not(words: str, start: datetime) -> None:
    assert not names_slot(words, start)


# Examples 1 to 9, a candidate on a call in.


def test_1_and_2_a_vague_pick_is_read_back_by_code_and_the_yes_books_it() -> None:
    ctx = verified()
    before = ctx.ledger.bookings()  # type: ignore[union-attr]
    picked = pick_then_confirm(ctx, "The first one sounds good.", A)
    assert booked(ctx) is None and ctx.ledger.bookings() == before  # type: ignore[union-attr]
    assert picked.spoken == BOOK_READ_BACK_LINE.format(slot=A_LABEL) == f"That's {A_LABEL}. Shall I book it?"
    assert picked.state == {"booked_slot": None, "moves_used": 0, "callback_requested": False}
    assert ctx.data["pending_pick"] == A
    assert last_tool(ctx)["booked"] is False and "again with this id" in last_tool(ctx)["error"]
    yes = turn(
        ctx, "Yes, please.", books(A), said(f"Booked: {A_LABEL}. A confirmation email follows (F3.1).")
    )
    assert booked(ctx) == A and last_tool(ctx)["booked"] is True
    assert yes.spoken.startswith(f"Booked: {A_LABEL}") and yes.cited == ("F3.1",)


def test_3_a_named_day_and_time_books_at_once_with_no_read_back() -> None:
    ctx = verified()
    result = turn(ctx, "Monday at 9:30 works.", books(NEAREST_A), said(f"Booked: {NEAREST_A_LABEL}."))
    assert booked(ctx) == NEAREST_A and "Shall I book it" not in result.spoken


# A weekday with no day of the month fits that weekday in every week (spec 3.3, review of card 09, decision 2).


def test_a_bare_weekday_and_time_book_the_nearest_open_slot_they_fit_at_once() -> None:
    ctx = verified()
    turn(ctx, "Monday at 9:30, please.", books(NEAREST_A), said(f"Booked: {NEAREST_A_LABEL}."))
    assert booked(ctx) == NEAREST_A


def test_the_same_words_on_a_later_weeks_slot_are_read_back() -> None:
    ctx = verified()
    result = pick_then_confirm(ctx, "Monday at 9:30, please.", A)
    assert booked(ctx) is None and result.spoken == f"That's {A_LABEL}. Shall I book it?"
    assert ctx.data["pending_pick"] == A


def test_a_later_weeks_slot_with_its_day_of_the_month_books_at_once() -> None:
    for words in (
        "Monday the sixteenth at 9:30",
        "nine thirty on the sixteenth",
        "Monday 16 November at 9:30",
    ):
        ctx = verified()
        turn(ctx, words, books(A), said(f"Booked: {A_LABEL}."))
        assert booked(ctx) == A, words


def test_the_nearest_open_slot_counts_so_a_held_earlier_week_does_not_read_back() -> None:
    # S1109-1400 is Priya's, so Monday 16 November at 2 PM is the nearest open Monday at 2.
    ctx = verified()
    turn(ctx, "Monday at 2", books(B), said(f"Booked: {B_LABEL}."))
    assert booked(ctx) == B


def test_4_a_day_with_no_time_is_read_back() -> None:
    ctx = verified()
    result = pick_then_confirm(ctx, "Monday.", A)
    assert booked(ctx) is None and result.spoken == f"That's {A_LABEL}. Shall I book it?"


def test_5_the_model_picking_the_wrong_day_hears_its_own_pick_read_back() -> None:
    ctx = verified()
    result = pick_then_confirm(ctx, "Tuesday at 9:30.", A)
    assert booked(ctx) is None and result.spoken == f"That's {A_LABEL}. Shall I book it?"
    assert ctx.data["pending_pick"] == A


def test_6_a_new_pick_after_a_read_back_is_read_back_in_its_turn() -> None:
    ctx = verified()
    pick_then_confirm(ctx, "The first one sounds good.", A)
    second = pick_then_confirm(ctx, "Actually the second one.", B)
    assert booked(ctx) is None and second.spoken == f"That's {B_LABEL}. Shall I book it?"
    assert ctx.data["pending_pick"] == B
    turn(ctx, "Yes.", books(B), said(f"Booked: {B_LABEL}."))
    assert booked(ctx) == B


def test_7_the_pick_lasts_one_turn_so_a_yes_after_a_question_is_read_back_again() -> None:
    ctx = verified()
    pick_then_confirm(ctx, "The first one sounds good.", A)
    turn(ctx, "Is it on video?", said("Yes, by video."))
    assert "pending_pick" not in ctx.data
    again = pick_then_confirm(ctx, "Yes.", A)
    assert booked(ctx) is None and again.spoken == f"That's {A_LABEL}. Shall I book it?"


def test_8_a_day_and_time_in_words_books_at_once() -> None:
    for words, slot in (("nine thirty on the sixteenth", A), ("half past nine Monday", NEAREST_A)):
        ctx = verified()
        turn(ctx, words, books(slot), said("Booked."))
        assert booked(ctx) == slot, words


def test_9_the_same_words_book_the_slot_they_name_and_read_back_another() -> None:
    ctx = verified()
    turn(ctx, "Monday at 2", books(B), said(f"Booked: {B_LABEL}."))
    assert booked(ctx) == B
    other = verified()
    result = pick_then_confirm(other, "Monday at 2", A)
    assert booked(other) is None and result.spoken == f"That's {A_LABEL}. Shall I book it?"


# Example 10: the refusals come first, unchanged, and set no pending pick.


def test_10_an_unknown_slot_is_refused_as_today_with_no_pending_pick() -> None:
    ctx = verified()
    turn(ctx, "The first one.", books("S9999-0000"), said("There's no such slot."))
    assert last_tool(ctx) == {"error": "There is no slot with that id. List the open slots first."}
    assert "pending_pick" not in ctx.data


def test_10_a_slot_not_open_is_refused_as_today_with_no_pending_pick() -> None:
    ctx = verified()
    turn(ctx, "The first one.", books("S1109-1400"), said("That one is taken."))  # Priya holds it
    assert last_tool(ctx) == {"error": "That slot is not open any more. List the open slots again."}
    assert "pending_pick" not in ctx.data


def test_10_a_caller_who_holds_a_slot_is_refused_as_today_with_no_pending_pick() -> None:
    ctx = verified(PRIYA)
    turn(ctx, "The first one.", books(A), said("You already hold a slot."))
    body = last_tool(ctx)
    assert (
        body["booked"] is False
        and body["error"] == "The caller already holds a slot. A move goes to the coordinator."
    )
    assert body["booked_slot"] == "Monday 9 November at 2:00 PM Central"
    assert "pending_pick" not in ctx.data


def test_10_an_unverified_caller_is_refused_as_today_with_no_pending_pick() -> None:
    ctx = TurnContext(
        call_id="CA-test",
        channel="text",
        system="",
        ledger=Ledger(CANDIDATES_PATH, SLOTS_PATH, None, now=lambda: NOW),
    )
    turn(ctx, "Monday at 9:30.", books(A), said("I need your code and PIN first."))
    assert last_tool(ctx)["error"].startswith("The caller is not verified yet.")
    assert "pending_pick" not in ctx.data


def test_a_first_round_done_candidate_hears_the_ledgers_own_refusal() -> None:
    ctx = verified(("ACME-7356", "5640"))
    turn(ctx, "The first one.", books(A), said("Your first round is done."))
    assert last_tool(ctx)["error"].startswith("This candidate's first round is done")
    assert "pending_pick" not in ctx.data


# A turn the caller's next words supersede (media.py runs the turn's undo list and drops its messages).


def _supersede(ctx: TurnContext, history_before: int) -> None:
    for reverse in reversed(ctx.data.pop("undo", None) or []):
        reverse()
    del ctx.history[history_before:]


def test_a_superseded_read_back_leaves_no_pending_pick() -> None:
    ctx = verified()
    before = len(ctx.history)
    pick_then_confirm(ctx, "The first one", A)
    _supersede(ctx, before)
    assert "pending_pick" not in ctx.data
    again = pick_then_confirm(ctx, "The first one sounds good. Yes.", A)
    assert booked(ctx) is None and again.spoken.endswith("Shall I book it?")


def test_a_superseded_yes_leaves_no_booking_and_the_pick_does_not_outlive_its_turn() -> None:
    ctx = verified()
    pick_then_confirm(ctx, "The first one sounds good.", A)
    before = len(ctx.history)
    turn(ctx, "Yes", books(A), said(f"Booked: {A_LABEL}."))
    assert booked(ctx) == A
    _supersede(ctx, before)
    assert booked(ctx) is None and "pending_pick" not in ctx.data
    # The pick was spent on the superseded turn, so the carried yes hears the read-back again: a wrong no costs one
    # turn, a wrong yes would book a time the caller never heard confirmed.
    carried = pick_then_confirm(ctx, "Yes yes, book it.", A)
    assert booked(ctx) is None and carried.spoken == f"That's {A_LABEL}. Shall I book it?"


# Example 11: an applicant on an outbound call, behind the gate.

CARMEN = "ACME-3474"  # care-aide, New York, Recruiter A
MET_AIDE = {"q1": "yes", "q2": "weekends", "q3": "25", "q4": "yes", "q5": "yes"}
INTERVIEW = "S1105-0900"
INTERVIEW_LABEL = "Thursday 5 November at 9:00 AM Central (10:00 AM New York time)"


def _outbound(code: str = CARMEN) -> TurnContext:
    ctx = TurnContext(
        call_id="CA-out",
        channel="voice",
        system="sys",
        ledger=Ledger(now=lambda: datetime.fromisoformat("2026-11-04T18:00:00-06:00")),
    )
    ctx.data["outbound"] = {"code": code, "first_name": "Carmen", "dial_id": "D-0123456789ab", "attempt": 1}
    return ctx


def _out_turn(ctx: TurnContext, heard: str, *replies: Reply) -> TurnResult:
    return turn(ctx, heard, *replies, tools=OUTBOUND_TOOL_SPECS)


def _ask(name: str, args: dict[str, Any]) -> Reply:
    call = ToolCall(f"tu-{name}", name, args)
    return Reply("", 50, 10, 100, "scripted", "scripted", tool_calls=(call,), stop_reason="tool_use")


def _confirm_and_screen(ctx: TurnContext, answers: dict[str, str]) -> None:
    import yaml

    from candidate_line.tools.roles import DATA

    apps = yaml.safe_load((DATA / "applications.yaml").read_text(encoding="utf-8"))["applications"]
    pin = next(a["pin"] for a in apps if a["code"] == CARMEN)
    _out_turn(ctx, f"It's {pin}.", _ask("confirm_applicant", {"pin": pin}))
    for qid, value in answers.items():
        words = f"my answer is {value}"
        _out_turn(ctx, words, _ask("record_answer", {"question_id": qid, "value": value, "heard": words}))


def test_11_an_applicant_who_met_every_requirement_hears_the_read_back_and_books_on_the_yes() -> None:
    ctx = _outbound()
    _confirm_and_screen(ctx, MET_AIDE)
    picked = _out_turn(ctx, "The first one.", books(INTERVIEW))
    assert booked(ctx, CARMEN) is None
    assert picked.spoken == f"That's {INTERVIEW_LABEL}. Shall I book it?"
    assert ctx.data["pending_pick"] == INTERVIEW
    _out_turn(ctx, "Yes.", books(INTERVIEW), said("Booked for Thursday at 9 AM Central."))
    assert booked(ctx, CARMEN) == INTERVIEW and last_tool(ctx)["booked"] is True


def test_11_with_the_gate_not_met_the_gates_refusal_comes_first() -> None:
    ctx = _outbound()
    _confirm_and_screen(ctx, MET_AIDE | {"q1": "no"})
    _out_turn(ctx, "Thursday at nine.", books(INTERVIEW), said("A recruiter will call you."))
    assert last_tool(ctx) == {
        "error": "A recruiter calls this applicant within one business day; the line books nothing on this call."
    }
    assert booked(ctx, CARMEN) is None and "pending_pick" not in ctx.data


def test_a_booking_beside_the_outcome_question_stays_held_so_none_stands_unheard() -> None:
    # An answer beside F9.2's sentence is recorded (its next question is fixed words said after it), but a booking's
    # confirmation carries no fixed words, so behind the FAQ sentence it would stand unheard (spec 3.3, section 8).
    from candidate_line.turn import _HELD

    ctx = _outbound()
    _confirm_and_screen(ctx, MET_AIDE)
    calls = (
        ToolCall("tu-faq", "answer_question", {"section_ids": ["F9.2"]}),
        ToolCall("tu-book", "book_slot", {"slot_id": INTERVIEW}),
    )
    reply = Reply("", 50, 10, 100, "scripted", "scripted", tool_calls=calls, stop_reason="tool_use")
    result = _out_turn(ctx, "Did I pass? Thursday the fifth at 9 works.", reply)
    assert result.spoken.startswith("A person reads your answers") and result.cited == ("F9.2",)
    assert booked(ctx, CARMEN) is None
    assert ctx.history[-2].tool_results[-1].content == _HELD


# A caller whose zone is known and not Central: a clock time they say may be either zone's, so words that name one
# slot in Central time and another in the caller's own time name neither (spec 3.3, review of card 09).
A_IN_LONDON = "Monday 16 November at 3:30 PM Central"  # S1116-1530; slot A is 3:30 PM in London


def test_a_candidate_who_gave_a_zone_hears_their_time_in_the_read_back() -> None:
    ctx = verified()
    actions.run_tool("list_open_slots", {"time_zone": "Europe/London"}, ctx)
    picked = turn(ctx, "The first one.", books(A))
    assert booked(ctx) is None
    assert picked.spoken == f"That's {A_LABEL} (3:30 PM London time). Shall I book it?"
    turn(ctx, "Yes, please.", books(A), said(f"Booked: {A_LABEL}."))
    assert booked(ctx) == A


def test_a_time_that_names_one_slot_in_central_and_another_in_the_callers_zone_is_read_back() -> None:
    ctx = verified()
    actions.run_tool("list_open_slots", {"time_zone": "Europe/London"}, ctx)
    picked = turn(ctx, "Monday at 3:30 PM.", books("S1116-1530"))
    assert booked(ctx) is None
    assert picked.spoken == f"That's {A_IN_LONDON} (9:30 PM London time). Shall I book it?"
    turn(ctx, "Yes.", books("S1116-1530"), said(f"Booked: {A_IN_LONDON}."))
    assert booked(ctx) == "S1116-1530"


def test_a_time_that_names_only_its_slot_in_either_zone_books_at_once() -> None:
    ctx = verified()
    actions.run_tool("list_open_slots", {"time_zone": "Europe/London"}, ctx)
    # "Monday at 9:30" with no a.m. would also be S1116-1530 in London (9:30 PM there), so it is read back.
    assert turn(ctx, "Monday at 9:30.", books(A)).spoken.startswith("That's") and booked(ctx) is None
    ctx = verified()
    actions.run_tool("list_open_slots", {"time_zone": "Europe/London"}, ctx)
    turn(ctx, "Monday at 9:30 a.m. works.", books(NEAREST_A), said(f"Booked: {NEAREST_A_LABEL}."))
    assert booked(ctx) == NEAREST_A


def test_an_applicant_outside_central_who_names_the_central_time_of_one_slot_only_books_at_once() -> None:
    ctx = _outbound()
    _confirm_and_screen(ctx, MET_AIDE)
    _out_turn(ctx, "Thursday at nine.", books(INTERVIEW), said("Booked for Thursday at 9 AM Central."))
    assert booked(ctx, CARMEN) == INTERVIEW


# The yes to a read-back must not carry a no (spec 3.3, review of card 09, decision 3).


@pytest.mark.parametrize(
    "words", ["Yes, please.", "Yeah.", "That works.", "Go ahead.", "Sure, book it.", "Mm hmm.", "", "Um."]
)
def test_a_plain_yes_to_the_read_back_books(words: str) -> None:
    ctx = verified()
    pick_then_confirm(ctx, "The first one sounds good.", A)
    turn(ctx, words, books(A), said(f"Booked: {A_LABEL}."))
    assert booked(ctx) == A, words


@pytest.mark.parametrize("words", ["No.", "No, the second one.", "Actually, wait.", "Not that one."])
def test_a_yes_that_carries_a_no_is_read_back_again(words: str) -> None:
    ctx = verified()
    pick_then_confirm(ctx, "The first one sounds good.", A)
    again = pick_then_confirm(ctx, words, A)
    assert booked(ctx) is None, words
    assert again.spoken == f"That's {A_LABEL}. Shall I book it?" and ctx.data["pending_pick"] == A
    turn(ctx, "Yes.", books(A), said(f"Booked: {A_LABEL}."))
    assert booked(ctx) == A


def test_words_with_a_doubt_that_name_the_slot_themselves_book() -> None:
    ctx = verified()
    pick_then_confirm(ctx, "The first one sounds good.", A)
    turn(ctx, "Actually, Monday the sixteenth at 9:30.", books(A), said(f"Booked: {A_LABEL}."))
    assert booked(ctx) == A


def test_a_second_book_slot_after_a_read_back_in_the_same_reply_is_held_in_words_for_both_paths() -> None:
    ctx = verified()
    calls = (ToolCall("tu-a", "book_slot", {"slot_id": A}), ToolCall("tu-b", "book_slot", {"slot_id": B}))
    reply = Reply("", 50, 10, 100, "scripted", "scripted", tool_calls=calls, stop_reason="tool_use")
    result = turn(ctx, "The first one, or the second.", reply)
    held = json.loads(ctx.history[-2].tool_results[1].content)
    assert held == {
        "error": "Not run: the line has just spoken in fixed words; wait for the caller's answer."
    }
    assert result.spoken == f"That's {A_LABEL}. Shall I book it?" and booked(ctx) is None
    assert ctx.data["pending_pick"] == A
