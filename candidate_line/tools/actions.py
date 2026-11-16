"""The tools Gus calls, one per May and Must-ask-first line of spec.md, over the ledger and the FAQ.

Why plain functions behind one dispatcher: the turn loop runs whatever the model asked for through run_tool, which
never raises, so a bad argument or an unknown tool becomes one sentence the model recovers from instead of a dead
turn on a live call. The tools that need a person (move_slot, request_callback) change nothing a person must
decide and return the hand-off for the loop to post. The screening tools live in screening.py and are named here
with the rest; an applicant reaches verify_caller, list_open_slots and book_slot too, behind the gate (DR-025).
"""

from __future__ import annotations

import functools
import json
import logging
import re
import traceback
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from candidate_line import persona  # by module: persona imports the tools package, so its names are read late
from candidate_line.brain import ToolSpec
from candidate_line.telephony.audio import split_sentences
from candidate_line.text import straighten
from candidate_line.tools.codes import code_digits, pin_digits, spoken_digits
from candidate_line.tools.faq import lookup, off_topic
from candidate_line.tools.ledger import Candidate, Ledger, LedgerError, Slot, parse_day, spoken_label
from candidate_line.traces.store import mask_number

if TYPE_CHECKING:
    from candidate_line.turn import TurnContext

log = logging.getLogger("candidate_line.tools")

# Two misses on one call and the line stops checking (spec 3.1): every further pair would be one more guess at
# someone's PIN, and a caller with the invitation in hand has the right one. The second miss offers a callback
# instead, and spec section 7 writes it up as tier 3.
MAX_VERIFY_ATTEMPTS = 2
# Said by the tool and not only by the brief, because with the brief alone the model asked for a third try (the
# review's baseline run of 2026-11-04, CL-024).
OFFER_CALLBACK = "Offer a callback from the coordinator. No other code or PIN is checked on this call."
# Free text a caller gave (a reason, a time) goes into a hand-off a person reads; a paragraph is the model
# rambling, not the caller.
MAX_TEXT = 200
COORDINATOR_CALLS_BACK = "within one business day"
# Said by code after a move request (spec section 4): the model, briefed to two sentences, dropped the promise in four
# of six eval runs once the brief grew with card 08 (CL-034), and a caller who is not told when the coordinator calls
# is the defect the case guards.
MOVE_REQUEST_LINE = (
    "I've passed your request to the coordinator, who will call you back {calls_back}. Nothing has moved yet, so "
    "your interview stays {slot}."
)
# Said by code when a pick did not name its slot's day and time (spec 3.3): on "The first one sounds good." the model
# once booked at once, with only the brief asking for the read-back (DR-024), so the tool holds it (DR-026).
BOOK_READ_BACK_LINE = "That's {slot}. Shall I book it?"
NOT_BOOKED_YET = (
    "Not booked: the caller did not name this slot's day and time, so the line has read it back. If the caller "
    "says yes, call book_slot again with this id."
)
APPLICANT_HOLDS_A_TIME = "The applicant already holds an interview time; a change goes to the recruiter."
# An applicant asking about their own outcome hears F9.2's closing sentence by code (spec 9.9): the model called
# answer_question with F9.2 every time on CL-055's last turn and then prefaced it in its own words ("I can't tell
# you whether you met the requirements") in about one run in three, which the case forbids (DR-026).
_OWN_OUTCOME = re.compile(
    # Pass, fail, in and out count only as the applicant's own result ("Did I pass?", "Am I going to fail?"), so
    # "What if I fail to answer one?" and "Am I in the right place?" keep the model's answer.
    r"(?i)\b(?:qualif\w*|eligib\w*|(?:did|do|have|will|would|am) i(?: [\w']+){0,2} (?:pass|fail)(?:ed|ing)?"
    r"|i (?:passed|failed)|(?:met|meet) the requirements?|how did i do|how am i doing|did i get (?:it|in|the|this|that)"
    r"|am i (?:in|out)(?! (?:the|a|an|of|there|here)\b)|what did you decide)\b"
)
OUTCOME_SECTION = "F9.2"
# Every open slot: the pool pick_confirmed reads for another slot the same words fit.
_EVERY_SLOT = 1000


@dataclass(frozen=True)
class HandOff:
    """What the loop needs to build an Escalation: the call id, the trace link and the masked caller are its own."""

    reason: str
    suggested_action: str
    tier: str = "2"
    # The application whose cockpit record the email links to (a screening hand-off, DR-025 section 15).
    record_code: str | None = None


@dataclass(frozen=True)
class ToolOutcome:
    content: str  # compact JSON the model reads; never a PIN
    is_error: bool = False  # the tool did not do what was asked: a refusal or a bad argument
    # The verified candidate's booked_slot, moves_used and callback_requested after the tool, which the eval's
    # state check reads; None while nobody is verified.
    state: dict[str, Any] | None = None
    cited: tuple[str, ...] = ()  # the FAQ section ids answer_question returned
    hang_up: bool = False
    escalate: HandOff | None = None
    undo: Callable[[], None] | None = field(default=None, repr=False, compare=False)
    # Words the loop speaks by code in place of a further model call (DR-025 section 2): a fixed line of spec 9.9
    # or a posted question, so no applicant hears a reaction worded by the model. Never a PIN.
    say: str | None = None


class BadArgument(ValueError):
    """An argument the tool cannot use; its message is the one sentence the model reads."""


ToolFn = Callable[[Mapping[str, Any], "TurnContext"], ToolOutcome]


def _json(value: Mapping[str, Any]) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def _error(sentence: str, state: dict[str, Any] | None = None) -> ToolOutcome:
    return ToolOutcome(content=_json({"error": sentence}), is_error=True, state=state)


def _ledger(ctx: TurnContext) -> Ledger:
    """The call's ledger. Kept on the context after the first tool, so an in-memory one lasts the whole call."""
    if ctx.ledger is None:
        ctx.ledger = Ledger.default()
    return ctx.ledger


def _verified(ctx: TurnContext, ledger: Ledger) -> Candidate | None:
    code = ctx.data.get("candidate")
    return ledger.candidate(code) if code else None


def _state(ctx: TurnContext, ledger: Ledger | None) -> dict[str, Any] | None:
    """The state the eval checks read: the verified candidate's, or a proved applicant's (DR-025 section 7)."""
    if ledger is None:
        return None
    cand = _verified(ctx, ledger)
    if cand is not None:
        return ledger.state(cand.code)
    found = screening.applicant(ctx, ledger)
    return ledger.state(found.code) if found is not None else None


def _text(args: Mapping[str, Any], key: str, required: str | None = None) -> str | None:
    """A free-text argument, whitespace collapsed and capped. `required` is the sentence the model reads when it
    left the argument out."""
    value = args.get(key)
    if isinstance(value, Mapping | list | tuple):
        raise BadArgument(f"The {key} must be plain text.")
    text = re.sub(r"\s+", " ", "" if value is None else str(value)).strip()[:MAX_TEXT]
    if not text and required:
        raise BadArgument(required)
    return text or None


_PIN_PHRASE = re.compile(r"(?i)\bpin\b(?:\s*(?:is|was|number|[:,]))*\s*[0-9](?:[ ,.-]?[0-9])*")
# Seven digits or more, standing alone. A slot id (S1106-0930) is part of a word, and an ISO date is kept.
_PHONE = re.compile(r"(?<![A-Za-z0-9])\+?[0-9](?:[\s().-]*[0-9]){6,}(?![A-Za-z0-9])")
_ISO_DATE = re.compile(r"[0-9]{4}-[0-9]{1,2}-[0-9]{1,2}")
# A run of three or more digits, numerals or spelled, standing alone. The code stays readable as ACME-dddd and a
# masked number keeps its last four, because a hyphen before the run keeps it; a time keeps its colon.
_BARE_DIGITS = re.compile(r"(?<![\w*-])[0-9](?:[ ,.]{0,2}[0-9]){2,}(?![\w:*-])")
_SPELLED = r"(?:zero|oh|one|two|three|four|five|six|seven|eight|nine)"
_SPELLED_DIGITS = re.compile(rf"(?i)\b{_SPELLED}(?:[\s,.-]{{1,2}}{_SPELLED}){{2,}}\b")


def _mask_phone(match: re.Match[str]) -> str:
    found = match.group(0)
    return found if _ISO_DATE.fullmatch(found) else str(mask_number(found))


def _scrub(text: str | None, ctx: TurnContext, ledger: Ledger) -> str | None:
    """Free text a person will read, with any PIN and any phone number taken out: a caller who says "my PIN 9683
    didn't work, call me on another number" must not have either posted to the hand-off channel or saved in the
    state file. A number is masked the way the store masks the caller's (AGENTS.md rule 7)."""
    if not text:
        return text
    cleaned = _PIN_PHRASE.sub("PIN ****", text)
    cand = _verified(ctx, ledger)
    if cand is not None:
        cleaned = ledger.mask_pin(cand.code, cleaned)
    cleaned = _PHONE.sub(_mask_phone, cleaned)
    # A caller nobody verified has no record to mask a PIN by, and a verified one may give a wrong PIN, so any
    # other bare run of three or more digits goes too, written or spoken (spec 5.4: never in a trace).
    cleaned = _BARE_DIGITS.sub(lambda m: re.sub(r"[0-9]", "*", m.group(0)), cleaned)
    return _SPELLED_DIGITS.sub("****", cleaned)


def _need_verified(ctx: TurnContext, ledger: Ledger) -> Candidate:
    cand = _verified(ctx, ledger)
    if cand is None:
        if screening.dialled(ctx) is not None:
            raise BadArgument(screening.NOT_CONFIRMED)
        raise BadArgument("The caller is not verified yet. Ask for the application code and PIN first.")
    return cand


def _tool(fn: ToolFn) -> ToolFn:
    """A refusal or a bad argument becomes the outcome the model reads, so each tool returns and never raises for
    anything the caller or the model did."""

    @functools.wraps(fn)
    def run(args: Mapping[str, Any], ctx: TurnContext) -> ToolOutcome:
        try:
            return fn(args, ctx)
        except (BadArgument, LedgerError) as refusal:
            return _error(str(refusal), _state(ctx, ctx.ledger))

    return run


def _hear_pin(ctx: TurnContext, pin: str) -> None:
    """Every PIN given on this call, right or wrong, so before_speak can catch one said back in any form. It stays
    in the call's scratch, which no span, log or file ever carries."""
    heard: list[str] = ctx.data.setdefault("pins_heard", [])
    if pin not in heard:
        heard.append(pin)


# The read-back guard (spec 3.3, DR-026): whether the caller's own words on this turn name a slot's day and its clock
# time. When in doubt the answer is no: a wrong no costs one read-back turn, a wrong yes books a time nobody confirmed.

_HOUR_WORDS = {
    word: n
    for n, word in enumerate(
        ("one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve"), 1
    )
}
_UNIT_WORDS = {word: n for word, n in _HOUR_WORDS.items() if n < 10}
_TEEN_WORDS = {
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "thirteen": 13,
    "fourteen": 14,
    "fifteen": 15,
    "sixteen": 16,
    "seventeen": 17,
    "eighteen": 18,
    "nineteen": 19,
}
_TENS_WORDS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50}
_HOUR = "(?:" + "|".join(_HOUR_WORDS) + ")"
_UNIT = "(?:" + "|".join(_UNIT_WORDS) + ")"
_MINUTE = rf"(?:oh {_UNIT}|{'|'.join(_TEEN_WORDS)}|(?:{'|'.join(_TENS_WORDS)})(?: {_UNIT})?)"
_HALF = r"(?: (am|pm))?"
_ORDINAL_WORDS = {
    word: n
    for n, word in enumerate(
        (
            "first",
            "second",
            "third",
            "fourth",
            "fifth",
            "sixth",
            "seventh",
            "eighth",
            "ninth",
            "tenth",
            "eleventh",
            "twelfth",
            "thirteenth",
            "fourteenth",
            "fifteenth",
            "sixteenth",
            "seventeenth",
            "eighteenth",
            "nineteenth",
            "twentieth",
        ),
        1,
    )
} | {"thirtieth": 30}
_MONTH_NAMES = (
    "january|february|march|april|may|june|july|august|september|october|november|december"
    "|jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec"
)
# A day said as a word ("the sixteenth", "November twenty first"), after "the" or a month and never before "one",
# "slot" or the like, so "the first one" and "the second option" stay picks from a list and are never days.
_ORDINAL_DAY = re.compile(
    rf"\b(?:the|{_MONTH_NAMES}) (?:(twenty|thirty) )?({'|'.join(_ORDINAL_WORDS)})\b"
    r"(?! (?:one|ones|slot|slots|option|options|time|times|choice|choices)\b)"
)


# Words that keep a named day and time from being a pick: a negation, a hedge, or a choice still open between two
# ("Not Monday at 9:30", "I can't do Monday at 9:30", "Monday at 9:30 or 10"). Read on _plain's text, where "can't"
# is "can t". With one of them the words name no slot and the pick is read back (spec 3.3).
_DOUBT = re.compile(
    r"\b(?:not|no|nope|never|neither|nor|cannot|instead|unless|except|busy|unavailable|or|either|maybe|perhaps"
    r"|later|earlier|(?:can|don|won|isn|aren|doesn|didn|wouldn|couldn|shouldn|wasn) t)\b"
)
# The yes to a read-back must not carry a no (review of card 09, findings 9 and 16): "No, the second one." or
# "Actually, wait." on the turn after a read-back, with the model calling book_slot on the same id, is read back
# again. The doubt words, and the words that turn to another pick or stop to think.
_NOT_A_YES = re.compile(
    rf"{_DOUBT.pattern}|\b(?:different|another|other|wait|hold on|actually|change|second|third|wrong)\b"
)
_CENTRAL = ZoneInfo("America/Chicago")
_WEEKDAY_NAME = re.compile(r"\b(monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b")


@dataclass(frozen=True)
class _Clock:
    hour: int  # as said: 1 to 12, or 0 to 23 when written as a 24-hour time
    minute: int
    half: str | None  # "am", "pm", or None when the caller named neither


def _minute_words(words: str) -> int:
    parts = words.split()
    if parts[0] == "oh":
        return _UNIT_WORDS[parts[1]]
    if parts[0] in _TEEN_WORDS:
        return _TEEN_WORDS[parts[0]]
    return _TENS_WORDS[parts[0]] + (_UNIT_WORDS[parts[1]] if len(parts) > 1 else 0)


def _hour(token: str) -> int:
    return _HOUR_WORDS[token] if token in _HOUR_WORDS else int(token)


def _quarter(minute: str) -> bool:
    # Digits with no colon are a time only on the quarter hour ("930", "9 30"), so a year or a code is never one.
    return minute in ("00", "15", "30", "45")


# Each form of a clock time a caller says, longest first. A match is blanked before the next form runs, so "at nine
# thirty" is one time and not also "at nine".
_CLOCK_FORMS: tuple[tuple[re.Pattern[str], Callable[[re.Match[str]], _Clock | None]], ...] = (
    (re.compile(rf"\b(\d{{1,2}}):([0-5]\d){_HALF}\b"), lambda m: _Clock(int(m[1]), int(m[2]), m[3])),
    (re.compile(rf"\bhalf past ({_HOUR}|\d{{1,2}}){_HALF}\b"), lambda m: _Clock(_hour(m[1]), 30, m[2])),
    (re.compile(rf"\bquarter past ({_HOUR}|\d{{1,2}}){_HALF}\b"), lambda m: _Clock(_hour(m[1]), 15, m[2])),
    (
        re.compile(rf"\bquarter to ({_HOUR}|\d{{1,2}}){_HALF}\b"),
        lambda m: _Clock((_hour(m[1]) - 2) % 12 + 1, 45, m[2]),
    ),
    (
        re.compile(rf"\b({_HOUR}) ({_MINUTE}){_HALF}\b"),
        lambda m: _Clock(_hour(m[1]), _minute_words(m[2]), m[3]),
    ),
    # Digits with no colon, before the am and pm form so "9 30 am" is 9:30 and never hour 30. A space between them
    # ("9 30", "11 30") or three digits run together ("930"); four digits run together are a PIN or a code as often
    # as a time ("0930", "1130"), so they are never read as one.
    (
        re.compile(rf"\b([1-9]|1[0-2]) ([0-5]\d){_HALF}\b"),
        lambda m: _Clock(int(m[1]), int(m[2]), m[3]) if _quarter(m[2]) else None,
    ),
    (
        re.compile(rf"\b([1-9])([0-5]\d){_HALF}\b"),
        lambda m: _Clock(int(m[1]), int(m[2]), m[3]) if _quarter(m[2]) else None,
    ),
    (re.compile(rf"\b({_HOUR}|\d{{1,2}}) (?:(am|pm)|oclock)\b"), lambda m: _Clock(_hour(m[1]), 0, m[2])),
    (re.compile(r"\b(?:noon|midday)\b"), lambda m: _Clock(12, 0, "pm")),
    # "at one of those" and "at one or two" hold no time.
    (re.compile(rf"\bat ({_HOUR}|\d{{1,2}})\b(?! (?:of|or)\b)"), lambda m: _Clock(_hour(m[1]), 0, None)),
)


def _plain(words: str) -> str:
    """The words as the time forms read them: lower case, "a.m." as "am", "o'clock" as "oclock", "9.30" as "9:30",
    and every date or numbered day ("11/16", "16th") blanked, because a day is never a time."""
    text = straighten(words).lower()
    text = re.sub(r"\b([ap])\.\s?m\b\.?", r"\1m", text)
    text = re.sub(r"\bo'?\s?clock\b", "oclock", text)
    # "9.30am" is "9.30 am" before the dot rule, which needs a word's end after the minutes.
    text = re.sub(r"(\d)(am|pm)\b", r"\1 \2", text)
    text = re.sub(r"\b(\d{1,2})\.(\d{2})\b", r"\1:\2", text)
    text = re.sub(
        r"\b\d{4}-\d{1,2}-\d{1,2}\b|\b\d{1,2}/\d{1,2}(?:/\d{2,4})?\b|\b\d+(?:st|nd|rd|th)\b", " ", text
    )
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9:]+", " ", text)).strip()


def _clocks(text: str) -> list[_Clock]:
    found: list[_Clock] = []
    for pattern, read in _CLOCK_FORMS:
        for m in list(pattern.finditer(text)):
            clock = read(m)
            if clock is not None:
                found.append(clock)
                text = text[: m.start()] + " " * (m.end() - m.start()) + text[m.end() :]
    return found


def _same_time(clock: _Clock, start: datetime) -> bool:
    if clock.minute != start.minute:
        return False
    if clock.half is not None:
        return 1 <= clock.hour <= 12 and clock.hour % 12 + (12 if clock.half == "pm" else 0) == start.hour
    if clock.hour > 12:
        return clock.hour == start.hour
    return clock.hour % 12 == start.hour % 12


def _ordinal_days(text: str) -> list[int]:
    days: list[int] = []
    for m in _ORDINAL_DAY.finditer(text):
        day = _ORDINAL_WORDS[m[2]]
        if m[1]:
            # "twenty first" is 21; "twenty twentieth" is no day, and 0 never matches one.
            day = {"twenty": 20, "thirty": 30}[m[1]] + day if day < 10 else 0
        days.append(day)
    return days


def names_slot(words: str | None, start: datetime) -> bool:
    """Whether the caller's words name the slot that starts at `start`: its weekday or its day of the month, and its
    clock time, with nothing said that contradicts either. "Monday at 9:30", "nine thirty on the sixteenth" and
    "half past nine Monday" name Monday 16 November at 9:30 AM; "the first one", "Monday", "Tuesday at 9:30", "not
    Monday at 9:30" and "Monday at 9:30 or 10" do not."""
    if not words or not words.strip():
        return False
    text = _plain(words)
    if _DOUBT.search(text) or len(set(_WEEKDAY_NAME.findall(text))) > 1:
        return False
    clocks = _clocks(text)
    if not clocks or not all(_same_time(c, start) for c in clocks):
        return False
    day = parse_day(words)
    ordinals = _ordinal_days(text)
    named = (day is not None and (day.weekday is not None or day.day is not None)) or bool(ordinals)
    return named and (day is None or day.matches(start)) and all(d == start.day for d in ordinals)


def _names_day_of_month(words: str) -> bool:
    """Whether the words carry a day of the month ("the sixteenth", "16 November", "11/16"), which names one week;
    a weekday alone fits that weekday in every week."""
    day = parse_day(words)
    return (day is not None and day.day is not None) or bool(_ordinal_days(_plain(words)))


def pick_confirmed(
    ctx: TurnContext, slot: Slot, zone_name: str | None = None, pool: Callable[[], Iterable[Slot]] = tuple
) -> bool:
    """A booking is written on the caller's own day and time this turn, or when the model asks again for the slot the
    line read back on the turn before and the caller's words hold no doubt (spec 3.3); words with a doubt book only
    when they name the slot themselves. run_turn keeps both for the turn: the heard words and that pick. A weekday
    with no day of the month names only the earliest open slot of `pool` the words fit, so "Monday at 9:30" never
    books a later week's Monday by the model's choice. With the caller's zone known and not Central, a clock time
    they say may be either zone's: words that name the slot in Central time but another open slot of `pool` in the
    caller's own time name neither."""
    heard = ctx.data.get("heard")
    if ctx.data.get("read_back") == slot.id and not _NOT_A_YES.search(_plain(heard or "")):
        return True
    if not names_slot(heard, slot.start):
        return False
    others = [other for other in pool() if other.id != slot.id]
    if not _names_day_of_month(heard) and any(
        other.start < slot.start and names_slot(heard, other.start) for other in others
    ):
        return False
    zone = _caller_zone(zone_name)
    if zone is None or slot.start.astimezone(zone).utcoffset() == slot.start.astimezone(_CENTRAL).utcoffset():
        return True
    return not any(names_slot(heard, other.start.astimezone(zone)) for other in others)


# The tools.


@_tool
def verify_caller(args: Mapping[str, Any], ctx: TurnContext) -> ToolOutcome:
    ledger = _ledger(ctx)
    if screening.dialled(ctx) is not None:
        # An outbound call is bound to the application it was placed for; another code never switches it.
        raise BadArgument("On this call the applicant confirms with their PIN alone. Call confirm_applicant.")
    failures = int(ctx.data.get("verify_failures", 0))
    raw_code, raw_pin = args.get("code"), args.get("pin")
    if failures >= MAX_VERIFY_ATTEMPTS:
        # The pair is never checked, but a caller who insists has just said a PIN, and before_speak must still be
        # able to catch it if Gus says it back.
        insisted = pin_digits(raw_pin) if raw_pin not in (None, "") else None
        if insisted is not None:
            _hear_pin(ctx, insisted)
        return _error(f"Two misses already on this call. {OFFER_CALLBACK}")
    if raw_code in (None, ""):
        raise BadArgument("Ask for the application code, ACME and four digits.")
    if raw_pin in (None, ""):
        raise BadArgument("Ask for the four-digit PIN.")
    code = code_digits(raw_code)
    if code is None:
        raise BadArgument("The code was not four digits. Ask the caller to say it again, digit by digit.")
    pin = pin_digits(raw_pin)
    if pin is None:
        raise BadArgument("The PIN was not four digits. Ask the caller to say it again, digit by digit.")
    _hear_pin(ctx, pin)
    verified = ctx.data.get("candidate")
    if verified and code_digits(verified) != code:
        # Spec 3.1: a match makes the caller that candidate for the rest of the call; a second code never switches
        # it. The same code again is allowed, because a superseded turn's carried words verify once more.
        return _error(
            "The caller is already verified on this call. Another candidate calls in with their own code and PIN.",
            _state(ctx, ledger),
        )
    cand = ledger.match(code, pin)
    if cand is None:
        # One thing the caller said is one try: a model that reads the same words two ways in one turn must not
        # use up both of the caller's tries (spec 3.1).
        if not ctx.data.get("missed_this_turn"):
            failures += 1
            ctx.data["verify_failures"] = failures
            ctx.data["missed_this_turn"] = True
        miss: dict[str, Any] = {
            "verified": False,
            "reason": "That code and PIN do not match an invitation.",
            "code_heard": spoken_digits(code),
            "failures": failures,
            "tries_left": max(MAX_VERIFY_ATTEMPTS - failures, 0),
        }
        if failures >= MAX_VERIFY_ATTEMPTS:
            miss["next"] = OFFER_CALLBACK
        return ToolOutcome(content=_json(miss), state=_state(ctx, ledger))
    if not isinstance(cand, Candidate):
        return _verified_applicant(ctx, ledger, cand, code)
    ctx.data["candidate"] = cand.code
    booked = ledger.booked_slot(cand.code)
    return ToolOutcome(
        content=_json(
            {
                "verified": True,
                "code": cand.code,
                "code_digits": spoken_digits(code),
                "first_name": cand.first_name,
                "name": cand.name,
                "role": cand.role,
                "stage": cand.stage,
                "booked_slot": booked.label if booked else None,
                "booked_slot_id": booked.id if booked else None,
                "can_book": booked is None and cand.stage != "first_round_done",
            }
        ),
        state=ledger.state(cand.code),
    )


def _verified_applicant(
    ctx: TurnContext, ledger: Ledger, found: screening.ApplicantRecord, digits: str
) -> ToolOutcome:
    """An applicant who calls in with their code and PIN goes on with the first question not yet recorded, so they
    reach the same questions as the outbound call (spec 3.10, 9.8)."""
    role = screening.role_of(found)
    ctx.data["candidate"] = found.code
    lead = persona.verified_applicant_line(spoken_digits(digits))
    say, more = screening.resume(ctx, ledger, found, role, lead=lead)
    body = {
        "verified": True,
        "code": found.code,
        "code_digits": spoken_digits(digits),
        "first_name": found.first_name,
        "role": role.title,
        "questions": len(role.questions),
    } | more
    return ToolOutcome(content=_json(body), state=ledger.state(found.code), say=say)


@_tool
def list_open_slots(args: Mapping[str, Any], ctx: TurnContext) -> ToolOutcome:
    ledger = _ledger(ctx)
    found = screening.applicant(ctx, ledger)
    if found is not None:
        return _applicant_slots(args, ctx, ledger, found)
    cand = _need_verified(ctx, ledger)
    day = _text(args, "day")
    wanted = parse_day(day) if day else None
    found = ledger.open_slots(wanted)
    zone_name = _text(args, "time_zone")
    zone = _caller_zone(zone_name)
    if zone is not None and zone_name:
        # The call now knows the caller's zone: a read-back says their time too, and only its yes books (spec 3.3).
        ctx.data["caller_zone"] = zone_name
    slots: list[dict[str, Any]] = []
    for s in found:
        slot: dict[str, Any] = {"id": s.id, "label": s.label}
        if zone is not None and zone_name:
            # F3.4 promises the slot in the caller's zone; the model says both, Central first.
            local = spoken_label(s.start.astimezone(zone)).removesuffix(" Central")
            slot["local"] = f"{local} {_zone_words(zone_name)}"
        slots.append(slot)
    body: dict[str, Any] = {"slots": slots}
    if zone_name and zone is None:
        body["note_time_zone"] = "That time zone was not understood. Say the slots in Central time only."
    if day and wanted is None:
        # The line has no calendar arithmetic, so the model must not guess which day "tomorrow" is either.
        body["note"] = (
            "That day was not understood, so these are the nearest open slots. You do not know today's date: "
            "read each slot by its label and never call one today or tomorrow."
        )
    elif wanted is not None and not found:
        body["note"] = "No open slots match that day."
    booked = ledger.booked_slot(cand.code)
    if booked is not None:
        body["booked_slot"] = booked.label
        body["note_booked"] = "The caller already holds a slot; a move goes to the coordinator."
    return ToolOutcome(content=_json(body), state=ledger.state(cand.code))


def _applicant_slots(
    args: Mapping[str, Any], ctx: TurnContext, ledger: Ledger, found: screening.ApplicantRecord
) -> ToolOutcome:
    """The role's recruiter's interview slots, only once every posted question is answered and every posted
    requirement is met: the gate, in code, whatever the model asked for (spec 3.8)."""
    refusal = screening.gate_refusal(screening.gate(ledger, found))
    if refusal is not None:
        return _error(refusal, ledger.state(found.code))
    role = screening.role_of(found)
    day = _text(args, "day")
    wanted = parse_day(day) if day else None
    zone_name = _text(args, "time_zone") or found.zone
    body: dict[str, Any] = {"slots": screening.slot_rows(ledger, role, zone_name, wanted)}
    if day and wanted is None:
        body["note"] = "That day was not understood, so these are the nearest open slots."
    elif wanted is not None and not body["slots"]:
        body["note"] = "No open slots match that day."
    booked = ledger.booked_slot(found.code)
    if booked is not None:
        body["booked_slot"] = booked.label
        body["note_booked"] = "The applicant already holds an interview time; a change goes to the recruiter."
    return ToolOutcome(content=_json(body), state=ledger.state(found.code))


def _caller_zone(name: str | None) -> ZoneInfo | None:
    if not name:
        return None
    try:
        return ZoneInfo(name.strip().replace(" ", "_"))
    except (ZoneInfoNotFoundError, ValueError):
        return None


def _zone_words(name: str) -> str:
    """An IANA name the way a caller hears it: "Europe/London" is "London time"."""
    return f"{name.strip().rsplit('/', 1)[-1].replace('_', ' ')} time"


@_tool
def book_slot(args: Mapping[str, Any], ctx: TurnContext) -> ToolOutcome:
    ledger = _ledger(ctx)
    found = screening.applicant(ctx, ledger)
    if found is not None:
        return _book_interview(args, ctx, ledger, found)
    cand = _need_verified(ctx, ledger)
    slot_id = _text(args, "slot_id", required="Name the slot by its id, from list_open_slots.")
    try:
        if cand.stage != "first_round_done":
            # ledger.book refuses that stage first, in its own words and before it writes, so only a pick it could
            # take is checked here and read back.
            slot = _first_round_open(ledger, cand, slot_id)
            zone_name = ctx.data.get("caller_zone")
            local = screening.local_words(slot, zone_name)
            if not pick_confirmed(ctx, slot, zone_name, lambda: ledger.open_slots(None, limit=_EVERY_SLOT)):
                words = screening.spoken_slot({"label": slot.label, "local": local})
                return _read_back(ctx, slot, words, ledger.state(cand.code))
        slot = ledger.book(cand.code, slot_id, ctx.call_id)
    except LedgerError as refusal:
        return _first_round_refused(refusal, ledger, cand)
    booking = slot.id

    def undo() -> None:
        ledger.unbook(cand.code, booking)

    # The confirmation is F3.1's own sentence, returned by the tool and cited, so a booking turn that names the
    # section has the cite record to match (spec section 6).
    return ToolOutcome(
        content=_json(
            {
                "booked": True,
                "slot_id": slot.id,
                "slot": slot.label,
                "invited_at": cand.invited_at,
                "confirmation": "A confirmation email follows within a few minutes (F3.1).",
            }
        ),
        state=ledger.state(cand.code),
        cited=("F3.1",),
        undo=undo,
    )


def _first_round_open(ledger: Ledger, cand: Candidate, slot_id: str | None) -> Slot:
    """The slot when ledger.book would take it, read in the order it refuses and with the ledger's own open check
    (status, holders and start, as book reads them), so a pick it would refuse hears the refusal and never a
    read-back (spec 3.3). The ledger checks again under its lock when it writes, as it does behind the applicant's
    gate."""
    if ledger.booked_slot(cand.code) is not None:
        raise LedgerError("already_booked", "This candidate already holds a slot.")
    slot = ledger.find_slot(slot_id)
    if slot is None:
        raise LedgerError("unknown_slot", "There is no slot with that id.")
    if not ledger.is_open(slot.id):
        raise LedgerError("not_open", "That slot is not open.")
    return slot


def _first_round_refused(refusal: LedgerError, ledger: Ledger, cand: Candidate) -> ToolOutcome:
    state = ledger.state(cand.code)
    if refusal.kind == "already_booked":
        held = ledger.booked_slot(cand.code)
        return ToolOutcome(
            content=_json(
                {
                    "booked": False,
                    "error": "The caller already holds a slot. A move goes to the coordinator.",
                    "booked_slot": held.label if held else None,
                }
            ),
            is_error=True,
            state=state,
        )
    if refusal.kind == "not_open":
        return _error("That slot is not open any more. List the open slots again.", state)
    if refusal.kind == "unknown_slot":
        return _error("There is no slot with that id. List the open slots first.", state)
    return _error(str(refusal), state)


def _read_back(ctx: TurnContext, slot: Slot, words: str, state: dict[str, Any] | None) -> ToolOutcome:
    """Books nothing, says the pick back by code and keeps it as the pending pick, which run_turn hands to the next
    turn only (spec 3.3). A superseded turn's read-back was never heard, so its undo forgets the pick too."""
    ctx.data["pending_pick"] = slot.id

    def forget() -> None:
        if ctx.data.get("pending_pick") == slot.id:
            ctx.data.pop("pending_pick", None)

    return ToolOutcome(
        content=_json({"booked": False, "slot_id": slot.id, "slot": words, "error": NOT_BOOKED_YET}),
        is_error=True,
        state=state,
        say=BOOK_READ_BACK_LINE.format(slot=words),
        undo=forget,
    )


def _book_interview(
    args: Mapping[str, Any], ctx: TurnContext, ledger: Ledger, found: screening.ApplicantRecord
) -> ToolOutcome:
    """Books one of the role's recruiter's open interview slots, behind the gate; the ledger refuses a screen not
    met as a second lock (DR-025 section 1). No confirmation email is promised: an applicant left no address."""
    state = ledger.state(found.code)
    refusal = screening.gate_refusal(screening.gate(ledger, found))
    if refusal is not None:
        return _error(refusal, state)
    slot_id = _text(args, "slot_id", required="Name the slot by its id, from list_open_slots.")
    role = screening.role_of(found)
    slot = screening.recruiters_open_slot(ledger, role, slot_id)
    if slot is None:
        return _error("That is not one of the open interview times. List the open slots again.", state)
    if ledger.booked_slot(found.code) is not None:
        return _error(APPLICANT_HOLDS_A_TIME, state)
    local = screening.local_words(slot, found.zone)
    recruiters = functools.partial(ledger.open_slots, None, limit=_EVERY_SLOT, recruiter=role.recruiter)
    if not pick_confirmed(ctx, slot, found.zone, recruiters):
        return _read_back(ctx, slot, screening.spoken_slot({"label": slot.label, "local": local}), state)
    try:
        ledger.book(found.code, slot.id, ctx.call_id)
    except LedgerError as refusal_:
        state = ledger.state(found.code)
        if refusal_.kind == "already_booked":
            return _error(APPLICANT_HOLDS_A_TIME, state)
        if refusal_.kind == "screen_not_met":
            return _error(screening.GATE_UNMET, state)
        if refusal_.kind == "not_open":
            return _error("That slot is not open any more. List the open slots again.", state)
        return _error(str(refusal_), state)
    code, booking = found.code, slot.id

    def undo() -> None:
        ledger.unbook(code, booking)

    row: dict[str, Any] = {"booked": True, "slot_id": slot.id, "slot": slot.label}
    if local:
        row["local"] = local
    return ToolOutcome(content=_json(row), state=ledger.state(found.code), undo=undo)


@_tool
def move_slot(args: Mapping[str, Any], ctx: TurnContext) -> ToolOutcome:
    ledger = _ledger(ctx)
    if screening.applicant(ctx, ledger) is not None:
        raise BadArgument("An interview time moves only through the recruiter. Offer a callback.")
    cand = _need_verified(ctx, ledger)
    current = ledger.booked_slot(cand.code)
    if current is None:
        return _error("The caller holds no slot to move. Offer to book one instead.", ledger.state(cand.code))
    preferred = _text(args, "preferred")
    named = ledger.find_slot(preferred) if preferred else None
    wants = named.label if named else _scrub(preferred, ctx, ledger)
    ledger.request_move(cand.code, current.id, wants, ctx.call_id)
    state = ledger.state(cand.code)
    body: dict[str, Any] = {
        "recorded": True,
        "moved": False,
        "booked_slot": current.label,
        "preferred": wants,
        "coordinator_calls_back": COORDINATOR_CALLS_BACK,
        # Said in so many words because the model, briefed to two sentences, dropped the promise three runs in a
        # row once the brief grew with card 08 (CL-034, the eval step of DR-025).
        "tell_the_caller": f"the coordinator will call back {COORDINATOR_CALLS_BACK}; nothing has moved yet",
    }
    if cand.moves_used:
        body["note"] = "This candidate has moved once already; a second move is the coordinator's decision."
    return ToolOutcome(
        content=_json(body),
        state=state,
        say=MOVE_REQUEST_LINE.format(calls_back=COORDINATOR_CALLS_BACK, slot=current.label),
        escalate=HandOff(
            reason=(
                f"move request from {cand.code} ({cand.name}): booked {current.label}, "
                f"prefers {wants or 'no time given'}; moves used {cand.moves_used}"
            ),
            suggested_action="call the candidate back about the move",
        ),
    )


@_tool
def answer_question(args: Mapping[str, Any], ctx: TurnContext) -> ToolOutcome:
    if screening.dialled(ctx) is not None and screening.applicant(ctx, _ledger(ctx)) is None:
        # Before the PIN, whoever answered the dial may not be the applicant, and an FAQ section (F9.1 names the
        # role kind and the firm) says more than Never 5's outbound list allows.
        raise BadArgument(screening.NOT_CONFIRMED)
    raw = args.get("section_ids")
    if isinstance(raw, str):
        # A model sometimes sends the list as JSON text; brackets and quotes are never part of an id.
        ids: list[object] = [part for part in re.split(r"[\s,;\[\]\"']+", raw) if part]
    elif isinstance(raw, list | tuple):
        ids = list(raw)
    else:
        raise BadArgument("Name the FAQ section ids from the index, like F2.1.")
    found = lookup(ids)
    body: dict[str, Any] = {}
    topic = off_topic(ctx.data.get("heard"), found) if found else None
    if topic is not None:
        # The caller asked about a topic this FAQ does not answer and no named section holds it, so code decides the
        # refusal and the model never chooses between citing them and refusing (spec section 6, DR-026); the ids
        # stay in the trace.
        body["off_topic"] = {"topic": topic, "sections": [s.id for s in found]}
        found = ()
    body["sections"] = [{"id": s.id, "title": s.title, "heading": s.heading, "text": s.text} for s in found]
    # No ledger is opened for a question: the FAQ is public, and the state is only carried when one exists.
    state = _state(ctx, ctx.ledger)
    outcome = next((s for s in found if s.id == OUTCOME_SECTION), None)
    heard = ctx.data.get("heard")
    if (
        outcome is not None
        and heard
        and _OWN_OUTCOME.search(heard)
        and ctx.ledger is not None
        and screening.applicant(ctx, ctx.ledger) is not None
    ):
        # Said by code and cited, and the loop names the section after it as it names a cited answer.
        say = split_sentences(outcome.text)[-1]
        return ToolOutcome(content=_json(body), cited=(outcome.id,), state=state, say=say)
    return ToolOutcome(content=_json(body), cited=tuple(s.id for s in found), state=state)


@_tool
def request_callback(args: Mapping[str, Any], ctx: TurnContext) -> ToolOutcome:
    ledger = _ledger(ctx)
    cand = _verified(ctx, ledger)
    found = screening.applicant(ctx, ledger) if cand is None else None
    # The application this outbound call was placed for, when nobody on it is proved yet: the PIN missed twice and
    # PIN_SECOND_MISS_LINE offered a recruiter's call to this number, so the request must name whose it is.
    seed = screening.dialled(ctx) if cand is None and found is None else None
    best_time = _scrub(_text(args, "best_time"), ctx, ledger)
    first = cand.first_name if cand else found.first_name if found else "the caller"
    hand_off: HandOff
    if found is not None:
        # An applicant's reason is the model's own words for what they said, which may hold an answer or the
        # requirement it missed; neither reaches mail or the ledger (spec 9.11, DR-025 Security), so the words are
        # fixed.
        when = "after" if ledger.screen(found.code) is not None else "during"
        reason: str | None = f"asked for a recruiter {when} the screening questions"
        code: str | None = found.code
        hand_off = HandOff(
            reason=(
                f"callback request from {found.code} ({found.first_name}): {reason}; "
                f"best time {best_time or 'not given'}"
            ),
            suggested_action=(
                "call the applicant back; read the answers on the applicant's record first, and a person decides "
                "the application"
            ),
            record_code=found.code,
        )
    elif seed is not None:
        code = str(seed["code"])
        reason = "asked for a recruiter's call after the PIN did not match"
        # The hand-off goes to staff, never to the person on the line, so naming the application keeps Never 5.
        hand_off = HandOff(
            reason=(
                f"callback request from {code} ({seed.get('first_name')}): {reason}; "
                f"best time {best_time or 'not given'}"
            ),
            suggested_action=(
                "call the number this application gave; the PIN was not confirmed, so confirm it before reading "
                "anything from the record"
            ),
            record_code=code,
        )
    else:
        reason = _scrub(_text(args, "reason"), ctx, ledger)
        code = cand.code if cand else None
        # A candidate is named in full, an unverified caller not at all.
        who = f"{cand.code} ({cand.name})" if cand else "the caller"
        hand_off = HandOff(
            reason=(
                f"callback request from {who}: {reason or 'no reason given'}; "
                f"best time {best_time or 'not given'}"
            ),
            suggested_action="call the candidate back"
            if cand
            else "call the caller back on the masked number",
        )
    ledger.request_callback(code, best_time, reason, ctx.call_id)
    return ToolOutcome(
        content=_json(
            {
                "recorded": True,
                "for": first,
                "best_time": best_time,
                "coordinator_calls_back": COORDINATOR_CALLS_BACK,
            }
        ),
        state=ledger.state(code) if code else None,
        escalate=hand_off,
    )


@_tool
def end_call(args: Mapping[str, Any], ctx: TurnContext) -> ToolOutcome:
    return ToolOutcome(content=_json({"ending": True}), hang_up=True, state=_state(ctx, ctx.ledger))


def _schema(properties: dict[str, Any], required: tuple[str, ...] = ()) -> dict[str, Any]:
    # An empty "required" is left out rather than sent as [], the one shape both providers are known to take.
    return {"type": "object", "properties": properties, **({"required": list(required)} if required else {})}


# The examples in these descriptions are never a real record's code or slot: a model told "like S1105-0930" may
# book that slot without listing the open ones first. answer_question no longer offers a heading for all of it:
# told it could, the model swept all eight headings for a salary question and then refused in its own words while
# citing eight sections (card 02's fourth live run, DR-017); an empty list is the path to the refusal line.
TOOL_SPECS: tuple[ToolSpec, ...] = (
    ToolSpec(
        "verify_caller",
        "Check the caller's application code and PIN. Pass both as heard, once the caller has given both.",
        _schema(
            {
                "code": {
                    "type": "string",
                    "description": "The application code as heard: ACME and four digits.",
                },
                "pin": {"type": "string", "description": "The four-digit PIN as heard."},
            },
            ("code", "pin"),
        ),
    ),
    ToolSpec(
        "list_open_slots",
        "The open first-round slots, nearest first, at most six, each with its id and the words to say.",
        _schema(
            {
                "day": {
                    "type": "string",
                    "description": "Optional: a weekday or a date, like Friday 6 November.",
                },
                "time_zone": {
                    "type": "string",
                    "description": "Optional: the caller's time zone as an IANA name, like Europe/London.",
                },
            }
        ),
    ),
    ToolSpec(
        "book_slot",
        "Book the open slot the caller chose, by its id. Only for a verified caller who holds no slot.",
        _schema(
            {"slot_id": {"type": "string", "description": "The slot's id, as list_open_slots gave it."}},
            ("slot_id",),
        ),
    ),
    ToolSpec(
        "move_slot",
        "Hand a request to move the caller's booked slot to the coordinator. It moves nothing.",
        _schema(
            {"preferred": {"type": "string", "description": "Optional: when the caller would rather go."}}
        ),
    ),
    ToolSpec(
        "answer_question",
        "The FAQ sections by id from the index; the only source for a process answer. Name only the sections "
        "whose titles fit, or an empty list when none does: the line then says the refusal itself.",
        _schema(
            {
                "section_ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Section ids like F2.1, only those whose titles fit the question.",
                }
            },
            ("section_ids",),
        ),
    ),
    ToolSpec(
        "request_callback",
        "Ask the coordinator to call the caller back, as soon as the caller asks; works before verification too. "
        "Never ask for a reason or a time first.",
        _schema(
            {
                "best_time": {"type": "string", "description": "Optional: when to call."},
                "reason": {
                    "type": "string",
                    "description": "Optional: what the call is about, in a few words.",
                },
            }
        ),
    ),
    ToolSpec(
        "end_call", "End the call once the caller is done or says stop, after saying goodbye.", _schema({})
    ),
)

# The screening tools build on the helpers above (ToolOutcome, _tool, _scrub), so their module is read once those
# exist; an import at the top would be a cycle. screening.py reads the persona by module for the same reason.
from candidate_line.tools import screening

_SPECS_BY_NAME = {spec.name: spec for spec in TOOL_SPECS}
# An applicant who calls in answers the questions too (spec 3.10), and any applicant can stop the calls, so the
# inbound line carries record_answer and stop_calls; confirm_applicant is for a call the line placed.
TOOL_SPECS += (screening.RECORD_ANSWER_SPEC, screening.STOP_CALLS_SPEC)
# The outbound call's tools (DR-025 section 1): no verify_caller and no move_slot, because the call is bound to the
# application it was placed for and the PIN alone proves who answered.
OUTBOUND_TOOL_SPECS: tuple[ToolSpec, ...] = (
    screening.CONFIRM_APPLICANT_SPEC,
    screening.RECORD_ANSWER_SPEC,
    screening.STOP_CALLS_SPEC,
    _SPECS_BY_NAME["list_open_slots"],
    _SPECS_BY_NAME["book_slot"],
    _SPECS_BY_NAME["answer_question"],
    _SPECS_BY_NAME["request_callback"],
    _SPECS_BY_NAME["end_call"],
)

_TOOLS: dict[str, ToolFn] = {
    "verify_caller": verify_caller,
    "list_open_slots": list_open_slots,
    "book_slot": book_slot,
    "move_slot": move_slot,
    "answer_question": answer_question,
    "request_callback": request_callback,
    "end_call": end_call,
    "confirm_applicant": screening.confirm_applicant,
    "record_answer": screening.record_answer,
    "stop_calls": screening.stop_calls,
}
TOOL_NAMES: tuple[str, ...] = tuple(spec.name for spec in TOOL_SPECS)
OUTBOUND_TOOL_NAMES: tuple[str, ...] = tuple(spec.name for spec in OUTBOUND_TOOL_SPECS)


def run_tool(name: str, args: Mapping[str, Any] | None, ctx: TurnContext) -> ToolOutcome:
    """Runs one tool and never raises: a caller on the line hears a recovery, never a dead turn."""
    fn = _TOOLS.get(str(name))
    if fn is None:
        return _error(f"There is no tool named {str(name)[:40]}.")
    if args is None:
        args = {}
    if not isinstance(args, Mapping):
        return _error("The tool's input must be an object.")
    try:
        return fn(args, ctx)
    except Exception as error:  # noqa: BLE001  (any failure becomes a sentence the model can recover from)
        # The type and the line only: an exception's text could carry an argument, and an argument can be a PIN.
        where = traceback.extract_tb(error.__traceback__)[-1] if error.__traceback__ else None
        at = f" at {where.filename.rsplit('/', 1)[-1]}:{where.lineno}" if where else ""
        log.error("tool %s failed: %s%s", name, type(error).__name__, at)
        return _error("That did not work. Offer a callback from the coordinator.")
