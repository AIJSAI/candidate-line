# Prompt card 10: each slot of the calendar recurs every two weeks

Work item: the line is kept running on AWS as a showcase, and its interview calendar is synthetic: 40 first-round slots in `data/slots.yaml` and the recruiters' interview slots in `data/roles.yaml`, 5 to 18 November 2026. The ledger offers only slots that start after now, so after 18 November 2026 at 3:30 PM Central the line has nothing to book and every booking call ends in a hand-off. The data files regenerate byte for byte from a seed (DR-009) and the eval cases name fixed dates at a pinned clock (`EVAL_CLOCK`), so the dates in the files cannot change. The ledger reads each slot at its current occurrence instead.
Record: `docs/decisions/DR-027-the-calendar-rolls.md` (DRAFT). The spec line comes first (AGENTS.md rule 2): spec section 3, beside `list_open_slots`. No eval case is added or changed (rule 4): at the eval clock the calendar is the data's as written.

## Paste this

> Read `AGENTS.md`, `spec.md` (section 3), `docs/decisions/DR-009-synthetic-data.md`, `docs/decisions/DR-024-the-voice-regression.md` and DR-027. Write the spec line first, then build the rule below with its tests, run `uv run pytest -q`, `uv run ruff check .`, `uv run ruff format --check .` and `make gate`, commit locally with conventional messages, and stop. Never edit `evals/`, the baseline or `data/`.

## The rule

Files: `candidate_line/tools/rolling.py` (new), `candidate_line/tools/ledger.py`, `candidate_line/traces/cockpit.py`, `candidate_line/scorecard.py`, `tests/test_rolling_calendar.py` (new), and clock pins in the existing tests that wait for the calendar.

Acceptance criteria:
- Every slot of the data recurs every 14 days, the length of the data's calendar, at the same weekday and Central clock time; its UTC offset follows the zone across a daylight-saving change.
- The calendar holds, for each slot of the data, exactly one occurrence: the first whose Central date is today or later. A slot that started earlier today is still on it under today's date, and not open; at midnight Central it reads 14 days later. It is read at each call, so a process that runs for weeks rolls on its own.
- Each set of slots (the first-round slots, and each recruiter's interview slots) spans less than 14 days, checked where the data is loaded, so no two slots ever read as the same date and time.
- An occurrence's id is written again from its date in its own shape (`S1105-0930` two weeks on is `S1119-0930`). Everything the data says about a slot moves with it: its status, `held_by`, and a candidate's `booked_slot`, so a candidate booked in the data always holds that slot's current occurrence and nobody else is offered it.
- On or before the date of every slot in the data the calendar is the data's as written: the eval clock sees no change.
- A stored booking counts while its id is on the calendar as it reads now, which is through the end of its slot's own Central day, and only if it was made before that slot starts and no more than 21 days before. A record with no stamp counts only while its slot reads at its own date in the data. Any other is history: kept in `var/state.json`, never deleted, ignored when the ledger reads who holds what. The person then reads as the data has them.
- No reader of a stored booking (the ledger, the tools, the cockpit, the scorecard, the hand-offs) raises or says a wrong date for one whose id is off the calendar.
- A test that built a ledger on the real clock and named a fixed slot is pinned before the data's first date, or given the setup it needs, with its reason in the commit; no expected value changes.

## Decisions left open, asked of James

None. The orchestrating session held his approval for this card, and replaced its first rule (the whole calendar moved a week at a time) after the review of that build; DR-027 says why.

## Teach-back, after

James explains: why the line moves the dates it reads and never the dates in the files; why each slot recurs on its own every 14 days and when one reads 14 days later; why a candidate booked in the data can never collide with a caller; why a slot keeps 9:30 AM across the spring change; what makes a stored booking history, and why 21 days. Grade against `tools/rolling.py`, `tools/ledger.py` (`Calendar`, `CalendarSource`, `_booked_id`, `_holders`) and `traces/cockpit.py` (`_booked`) by line.
