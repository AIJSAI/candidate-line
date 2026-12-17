# PREBUILT

Everything committed before the tag `prebuilt-2026-11-03` is listed here with its commit date. No hidden finished branch exists. Nothing on this list decides anything about a caller: the spec, the eval cases, the guard, the tiers, the persona and the tools were built on the evening of 4 November 2026, after the session, and the outbound screening call on 5 November; both are listed at the end of this file with their records.

Each row carries the commit date and short sha, its decision record, and the date of the teach-back (KICKOFF.md, Rule 1).

## Pre-built and declared

The teach-backs that Rule 1 required on the build days did not happen; the build ran faster than the lessons. They are scheduled after the session, which is why every record's Teach-back column and say-it line is empty.


| # | Item | Landed (date, sha) | Record | Teach-back |
| - | - | - | - | - |
| 0 | The repository skeleton: `KICKOFF.md`, `AGENTS.md` (draft), DR-000, DR-001 with its rule (draft), `docs/learn/` (moved out of this tree in December 2026), this file, the `Makefile` stub, `.gitignore` | 2026-11-01, the first commit | DR-000, DR-001 | |
| 1 | AWS account, CLI profile with no long-lived key in a file, budget alarm, model access | 2026-11-02, a9c143e (Identity Center live 15:40 CT, old key inactive 15:46 CT; budget 11-01; model access: Haiku 4.5 on Bedrock, Haiku 5.5 on the Anthropic API) | DR-002, DR-003 | |
| 2 | Twilio number (upgraded), tunnel, webhook | 2026-11-02, 9883c71 (number, webhook and tunnel live 15:16 CT; account and identity check by James) | DR-004, DR-005 | |
| 3 | Arm A's audio path and turn loop, with a brain that only echoes; barge-in; the grace window after a final transcript | 2026-11-02, first real call 15:17 CT (code 7b90371, 2026-11-01); the grace window the same evening | DR-006 | |
| 4 | Arm B: the AWS sample, as-is | 2026-11-02 (built 13:40 CT, first call 16:05 CT; settings patch `bakeoff/arm-b-settings.patch`) | DR-007 | |
| 5 | Text-mode REPL; four empty hooks (`on_turn`, `before_speak`, `on_silence`, `on_tool`) | 2026-11-01, a5cb9a4 | DR-008 | |
| 6 | Synthetic data: eight candidates with codes and PINs, two weeks of slots, a three-page FAQ with section ids, and a labelled baseline of past invites with their invite-to-booked hours for the scorecard; the generating prompt committed | 2026-11-01, 656fc6a | DR-009 | |
| 7 | `bakeoff/2026-11-01.csv`, its probe list `bakeoff/probes.yaml`, the bake-off's test persona prompt, and the rule written before it; the measurement | 2026-11-01, 1ff8983; measured 2026-11-02, aea8edd | DR-001 | |
| 8 | `docs/refs/`: dated saved copies of the Nova 2.5 Sonic and Claude model cards, the pricing pages and the two statute pages | 2026-11-01, 0b54bfa | cited by each record | |
| 9 | An eval runner with zero cases | 2026-11-01, 886bf12 | DR-010 | |
| 10 | The probe caller: a scripted synthetic candidate that dials the line and is scored against the case file; the cases it plays are written live | 2026-11-01, 7fd0a0a | DR-011 | |
| 11 | The trace store and the cockpit's list view; the spans from the turn loop, the kill switch and the override log are written live | 2026-11-01, 99a7d58 | DR-012 | |
| 12 | The escalation webhook and its message template; the rule for when it posts is written live, with the tiers | 2026-11-01, 5e0ed27 | DR-013 | |
| 13 | The coding tool: Claude Code, with the comparison that could not run (Codex quarantined by Gatekeeper, its reinstall refused to the session) | 2026-11-02, bd0eda9 | DR-014 | |
| 14 | `AGENTS.md`, finished; `prompts/01` to `07`, one work item each with acceptance criteria and its decisions left open; the five-line problem card drafted in `prompts/01`; the room notes | 2026-11-02, 76ffda3; the draft, the room notes and the dry-run amendments the same evening (b87fe22, 34ffb91); the hour sized to sixty minutes on 2026-11-03 (the room notes, the 60-minute line in cards 01 and 06) and `make restart` the same day, so a card's code reaches the phone without touching the tunnel or the webhook | DR-015 | |
| 15 | The tag `prebuilt-2026-11-03` | 2026-11-02, 7a0f977 (22:00 CT); what came after it is listed below the table | | |

## After the tag, 2026-11-03

The tag marks what the dry run of 2026-11-02 left; Tuesday changed the shape of the session and a second dry run of the cards followed (DR-015). Everything after the tag is pre-built plumbing or a record, never a decision about a caller, and it is listed here with the table:

- the hour sized to sixty minutes and the 60-minute problem card (3c83ab9, 1e2e084); `data/faq.md` F3.2 and F8.1 say the line hands a move to the coordinator, to agree with that card (1e2e084);
- `make restart`, so a card's code reaches the phone without touching the tunnel or the webhook (49f7005);
- the eval runner leaves a `channel: voice` case to the probe caller (4fa076a);
- the probe caller counts only audio after its own last frame as Gus's reply (fe8efcc, DR-011's open quirk);
- the phone drains its hand-off queue when it stops (89f2f43);
- every test traces in memory and never in the room's store, the transcriber's finals carry a confidence and a lag from the end of speech, the cost carries no float noise (4776e65), and the phone app is built when uvicorn asks for it rather than at import (81f12a4);
- two records corrected to the code, DR-001's grace figure and DR-003's cached-read sentence (a36c552);
- no module but settings reads the environment, as DR-004 says: the store's default path is a constant, the Slack poster takes its URL from settings, the probe caller's Twilio identifiers are typed settings (8a1b119);
- the eval runner prints the cases that moved between runs and each case's brain time, `make baseline` writes the baseline from a green run, and a trace meta key named pin is stored masked (4805614); the direct probe target runs on the line's profile (a9281ae);
- the quote-straightening table in its own module, `candidate_line/text.py`, so the guard and the eval checks share it without a circular import (eaf5152);
- the hand-off message names the caller, the store looks up one call, the trace link has a setting (`COCKPIT_BASE_URL`), the log poster shows `[hand-off]` on screen, a hook fires when a call ends, and the silence path and a turn hook can ask for the hang-up through the context (a56b5c7, 328f605);
- the amendments to the cards after each card's second dry run, named in DR-015's second table;
- `make down` waits for the port before it lists what is left (3eeec7f);
- the room notes say who types the tunnel commands, give the one-line bring-up, and record the 2026-11-03 drill on the committed head in their section "The line, the hour before" (that commit touched only the run sheet and is not in the published history);
- the read-only commands are allowlisted for the room's tool in `.claude/settings.json` (a1150c9);
- DR-011's live note closes with the direct and dialled probe runs of 15:01 and 15:03 CT, both PASS (733464f);
- the Bedrock fallback's default model id is the dated Haiku 4.5 profile, found when the first fallback turn was refused, and Haiku 5.5 on Bedrock is still closed to the account (7d5c822);
- the Identity Center session raised to 7 days so no sign-in stands between the room and the phone (that commit touched only the run sheet and is not in the published history);
- `make text`, `make eval`, `make baseline` and `make gate` run on the line's AWS profile like the phone and the probe targets, so the Bedrock spare answers a text turn with nothing set in the shell, proven with one Haiku 4.5 turn (fe2abb2);
- the minute-2 line in the room notes states the problem as the plan (that commit touched only the run sheet and is not in the published history);
- the cockpit's two pages restyled so a recruiter can read them, rendering only, with the routes, the reply form and the store untouched (3919773);
- a turn that raises now speaks one fixed recovery line instead of leaving the caller in silence, the exception still logged, found by the readiness check (03d5f8e).

## A dry run of the cards, and what came of it

On the evening of 2026-11-02 all seven cards were run one at a time, in order, by a coding agent in a detached scratch worktree, against a clock, with the session's draft answers standing in for James's (cards 02 and 04 twice, after the fixes their first pass forced). The worktree was discarded and pruned; nothing it built exists in this repository or on any branch. What entered the repository is its defect list, as pre-built plumbing fixed before the tag and named commit by commit in DR-015's table: the eval schema's keys and the runner's pending verdicts; one persona and one hooks object for every path; a trace store per path and the span kinds; the brain's native tool channel with the prompt cache mark; the escalation queue on the turn context, the phone's silence hook and hang-up; the rate table's speech rows; and the cards' own wording wherever it said something the code could not do. The decisions the cards leave open are still open: no spec, case, tool, persona, guard, tier or scorecard from the dry run exists here. The per-card times are in DR-015: about 68 minutes of tool time end to end.

## Built the evening of 4 November 2026, after the session (see the README)

The hour went to another topic and built nothing. A test call at 16:26 CT with a valid code found the placeholder prompt refusing it, and the cards' work was done that evening in their order, outside the session, by the author's build helper with the open decisions taken as defaults (`spec.md`). Each item below names its record.

- `spec.md`, from the five-line problem card, with the open decisions answered as defaults (DR-016)
- The eval cases, 36 of them, and the first baseline from the first green run (DR-017)
- Tracing: the spans from the turn loop and the media session into the store (DR-018)
- DR-001's decision text stands as written on 2026-11-02; the counter-case did not run
- The tools over `data/` and the persona (DR-019)
- The guard with its red-proof (DR-020); the tiers, the hand-offs and the kill switch (DR-021)
- The escalation rule, with the tiers (DR-021)
- The kill switch (DR-021); the override spoken on the next turn is not built and DR-021 says what it would touch
- The probe caller's cases: run from scratch files on 4 November, not committed under `evals/cases` (a `channel: voice` case there waits for the runner to pass them to the probe)
- The scorecard, with CI for the linters and the tests (DR-022)
- Not in any card: the line in a container on AWS, the operator's controls and the hand-off note by email (DR-023)
- The change the room asks for: none was asked

## Built 5 November 2026

Card 08 was written on 5 November, after James ruled the outbound call's shape with the gate in code, and built the same day by three lanes to DR-025's contracts. Each item names its record and its commits.

- The voice regression: every eval case through the deployed line's audio path, one case at a time, scored from the line's own trace store (DR-024; 0accfd6, the rerun after the fixes in 35053e1)
- Spec section 9 and the new lines in sections 3, 4, 5, 7 and 8, card 08 and DR-025 (200bb34), with the allow-list, the intake nonce, the secret references and the retention defaults added before the lanes started (7645a85)
- The synthetic roles with their posted questions, the six applications with their consent text, the synthetic screening baseline, FAQ section F9 and the saved pages DR-025 relies on (9d30cb8)
- Lane A: the screening tools, the gate (`candidate_line/tools/rules.py`), the loop's say branch, the stop phrases and the hello rule, the guard's screening rules with their red-proof, tiers by outcome and the screening hand-off email (DR-025; merged in 5737fb2)
- Lane B: the signed intake, the contacts store, the calling window, the dialler, the outbound `/voice` with its status and detection callbacks, the outbound media session, the outbound settings and the probe's answer mode (DR-025; merged in 8a92601)
- Lane C: the ledger's applications, answers, dials and opt-outs, the cockpit's applicants pages, the scorecard's four outbound rows, the eval support, the stack's three secret references, and `make apply`, `make forget`, `make dial-off` and `make dial-on` (DR-025; merged in ab2c4c0)
- The three lanes on each other's code with one hello rule (7921694), and the fixes of the merged build's first review (5f079b5)
- Never 1 reworded and Never 7 added on James's ruling of 09:21 CT, `AGENTS.md` rule 4 amended and card 08's row added, and the sixteen outbound eval cases, CL-041 to CL-056, entered in `evals/cases` (card 08's eval step, 5a82634)
- The eval step's seven baseline runs (fde0575) and the live proof, two dialled calls to the probe's number through the deployed container on 5 November, one met and booked, one not met and handed off (a748fce), both recorded in DR-025's evidence; the operator's own call was withdrawn on his word before any dial; the voice regression of the 38 inbound cases ran on the outbound image the same afternoon, 36 pass and the one fail passing twice on rerun (DR-024's evidence)
- The hand-off notes read in the operator's inbox the same evening and fixed: a write-up in recruiter words with a to-do and the call's link, the cockpit address of the port-forward in every link (DR-013, DR-023); the spoken cap drops a greeting or filler before the sentence that matters, found by CL-005 on the gate (DR-024); the confirmation email F3.1 promises recorded as ACME's scheduling system's (spec section 3)

## Built 15 November 2026

- Card 09, three guards in code: `book_slot` reads a pick back unless the caller named its day and time, `answer_question` refuses in code a question on pay, dress code or other applicants that no named section answers, and a probe's hand-offs are stored and never sent (DR-026, this commit)
- Card 10, the rolling calendar: each of the data's slots recurs every 14 days, and the ledger reads it at its first occurrence dated today or later, so the line always has slots ahead and a slot never moves while anyone could still be waiting for it; a stored booking off the calendar is kept as history and read past (DR-027, this commit)
