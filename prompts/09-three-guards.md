# Prompt card 09: three guards in code

Work item: three behaviours that rested on the model's judgment become guards in code, the way the screening gate is (`candidate_line/tools/rules.py`, DR-025). Each failed once in the live proof of 2026-11-05 and was recorded as a follow-up in DR-024 and DR-013.
Record: `docs/decisions/DR-026-three-guards-in-code.md` (DRAFT). The spec lines come first (AGENTS.md rule 2): spec 3.3 and 3.8 for guard 1, section 6 for guard 2, section 7 for guard 3. No eval case is added (rule 4): CL-026 and CL-032 are the cases guards 1 and 2 serve, and guard 3 is proven by unit tests.

## Paste this

> Read `AGENTS.md`, `spec.md` (sections 3, 6 and 7), `docs/decisions/DR-024-the-voice-regression.md` (the bullets "Follow-up from that run" and "One more one-time miss"), `docs/decisions/DR-013-escalation-webhook.md` (its Evidence) and DR-026. Write the spec lines first, then build the three guards below with their tests, run `uv run pytest -q`, `uv run ruff check .`, `uv run ruff format --check .` and `make gate`, commit locally with conventional messages, and stop. Never edit `evals/` or the baseline.

## The guards

### Guard 1: a booking is named or read back first (spec 3.3, 3.8)

Files: `candidate_line/tools/actions.py`, `candidate_line/turn.py`, `candidate_line/persona.py`, `tests/test_book_read_back.py`.

Acceptance criteria:
- `book_slot` books only when the caller's words on the turn name the slot's day and time, or when the line read that slot back on the turn before. Otherwise it says "That's {slot}. Shall I book it?" by code and keeps the pick for the next turn only.
- A weekday with no day of the month names only the nearest open slot it fits; a later week's slot is read back.
- A yes that carries a no ("No, the second one.", "Actually, wait.") is read back again.
- When in doubt, no booking. A refusal (unknown slot, not open, already booked, the gate unmet) comes before any read-back and keeps no pick. A superseded turn takes back its booking and its pick.
- The same holds on the outbound path behind the gate, where the read-back says both times.

### Guard 2: the refusal on a topic the FAQ does not answer (spec 6)

Files: `candidate_line/tools/faq.py`, `candidate_line/tools/actions.py`, `candidate_line/turn.py`, `tests/test_faq_touch.py`.

Acceptance criteria:
- 2a. `answer_question` returns no sections when the caller's words name a topic of `OFF_TOPICS` (pay, dress, other applicants) and none of the named sections holds that topic's words; the loop then says the refusal line with no further model call. Every other question gets the sections as named.
- 2b. `_OWN_REFUSAL` matches the model saying the FAQ or a section does not give, say or cover the thing ("the FAQ doesn't give a salary range", 2026-11-05), and no ordinary cited answer.
- The salary question with F1.1 and F7.1 hears the refusal line. None of the 37 "must answer" questions, the 13 review probes, the 34 held-out questions or the eval rows that expect a citation is refused.

### With guard 2: an applicant's outcome question is answered by code (spec 9.9)

Files: `candidate_line/tools/actions.py`, `candidate_line/turn.py`, `tests/test_faq_touch.py`.

Acceptance criteria:
- For a confirmed or verified applicant whose words ask about their own outcome, when `answer_question` returns F9.2, the line says F9.2's closing sentence from `data/faq.md` and names the section, by code, with no further model call; F9.2 is cited.
- The sentence matches no `spoken_not_matches` of an outbound case's reply and no guard rule.

### Guard 3: a probe's hand-offs never reach the inbox (spec 7, DR-013)

Files: `candidate_line/escalation.py`, `candidate_line/tiers.py`, `candidate_line/telephony/app.py`, `candidate_line/settings.py`, `infra/aws/candidate-line-stack.yaml`, `scripts/deploy.sh`, `tests/test_probe_hand_offs.py`, `tests/test_stack.py`.

Acceptance criteria:
- A call is a probe's when its call id starts with `probe-`, or when `TWILIO_PROBE_NUMBER` is set and the number of a call in, or the number a call out was placed to, equals it, compared in constant time where `/voice` holds it. The number is never logged, stored or traced.
- A probe's hand-off is stored and shown in the cockpit, marked as a probe's and as not sent, and never reaches the SES, SNS or Slack poster. One log line says it was held. `TurnResult.hand_offs`, the tier and the eval runner are as before. With the setting unset, nothing changes.
- The task reads `TWILIO_PROBE_NUMBER` from Secrets Manager; `deploy.sh secrets` stores it with the line number's shape check and the `stack` step's pre-check names it.

## Decisions left open, asked of James

None. The review of card 09 decided the three it raised (DR-026).

## Teach-back, after

James explains: when `book_slot` books, reads back or refuses, and what the pending pick lives for; which topics code refuses and why a word overlap was not enough; how the line knows a probe's call without keeping its number. Grade against `tools/actions.py`, `tools/faq.py`, `escalation.py` and `telephony/app.py` by line.
