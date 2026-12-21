# Prompt card 11: the line checks its own brain

Work item: on 2026-12-20 a caller heard the greeting and then the recovery line on every turn. The model's key was dead, `/health` answered 200, the load balancer's target was healthy, and nobody was told (DR-028). The line now asks its brain for one short reply when it starts and every 15 minutes, tells the operator on the second failure in a row, and has one deploy step that puts a new key on the running line.
Record: `docs/decisions/DR-028-the-dead-key-and-the-brain-check.md`. The spec line comes first (AGENTS.md rule 2): spec section 10. No eval case is added or changed (rule 4): the check says nothing to a caller, so no case can see it; its tests are unit tests.

## Paste this

> Read `AGENTS.md`, `spec.md` (section 10), DR-028 and this card. Build the check below with its tests, run `uv run pytest -q`, `uv run ruff check .` and `uv run ruff format --check .`, commit locally with one conventional message, and stop. Never edit `evals/`, the baseline, `data/` or the stack template. Never print, log or write a key.

## The rule

Files: `candidate_line/brain/check.py` (new), `candidate_line/brain/__init__.py` (exports only), `candidate_line/settings.py` (one setting), `candidate_line/escalation.py` (one public method on `SnsPoster` that publishes a subject and a text), `candidate_line/telephony/app.py` (`Deps`, `default_deps`, the lifespan), `scripts/deploy.sh` (the steps `brain-check` and `brain-key`), `Makefile` (`brain-check` and the help lines), `tests/test_brain_check.py` (new), and one case each in `tests/test_settings.py` and `tests/test_escalation.py`. `candidate_line/telephony/media.py`, `candidate_line/turn.py` and the turn path are not touched.

Acceptance criteria:
- `check_brain(brain)` makes one call through `Brain.reply` with a short fixed system line, one user message and `max_tokens` of 8, and returns a frozen result: passed or not, the provider, the model, the milliseconds, and for a failure the exception's class name and its `status_code` when it has an integer one. It never raises and never keeps the exception's message.
- A reply that has not come in 10 seconds is a failure named `TimeoutError`. The call runs off the event loop. While an earlier check's call is still running, a new check starts no second call and counts as a failure.
- `BrainWatch` holds the count of failures in a row and decides what is sent, as spec 10.3 says, with the clock passed in so the tests run on a fake one: nothing on the first failure and a recheck 60 seconds later; the alert on the second failure in a row; a reminder when 24 hours have passed since the last alert or reminder and the check still fails; the recovery on the first pass after an alert; nothing on a pass with no alert before it.
- The words are spec 10.5's, built by pure functions and tested word for word. Times are Central, in the form the hand-off note uses.
- The alert is sent through `SnsPoster` on SNS_TOPIC_ARN when it is set, and to the log otherwise. A send that raises is logged by its class name, the watch goes on, and the same alert is tried again at the next failed check.
- Every check writes one log line starting "brain check" (spec 10.7), at INFO for a pass and ERROR for a failure.
- The lifespan runs the watch as a task beside the dialler's, cancelled at shutdown the same way, only when `Deps.brain_watch` is set. `default_deps` sets it when the brain is not the echo brain and BRAIN_CHECK_MINUTES is not 0. Startup never waits for a check, and `/health` is unchanged.
- `Settings.brain_check_minutes` reads BRAIN_CHECK_MINUTES: 15 by default, 0 for off, 1 to 1,440 allowed, anything else refused at start with the other settings' kind of error.
- `python -m candidate_line.brain.check` runs one check from the settings, prints the log line's words, and exits 0 on a pass, 1 on a failure, and 2, with no call, for the echo brain or settings that do not load. `make brain-check` runs it with the keychain's secrets, as `make text` does.
- `scripts/deploy.sh brain-check` runs that module inside the running task, then reads the alert topic's count of confirmed subscriptions and fails at none. `scripts/deploy.sh brain-key` checks the keychain holds an ANTHROPIC_API_KEY, runs the check on this Mac with it and stops if it fails, stores it with `store_secret`, forces a new deployment of the service on its current task definition, waits until the service is stable, and runs the check in the new task against the Anthropic API. It prints no value and no account id, as the script's other steps do.

Examples of correct, written before the code from spec section 10 (the tests carry each one):
1. A brain that replies in 400 ms: the result passed, one INFO line "brain check passed anthropic claude-haiku-5-5 400 ms", nothing sent.
2. A failure, then a pass 60 seconds later: one ERROR line, one INFO line, nothing sent.
3. Two failures in a row, the brain raising an error whose class is `AuthenticationError` and whose `status_code` is 401: exactly one alert, subject "Candidate Line: the line cannot answer callers", its body naming "AuthenticationError, HTTP 401", the Central time of the first failure and "2 checks in a row".
4. 200 failures in a row over 50 hours at a 15-minute interval: the alert at the second, a reminder after 24 hours and another after 48, three notes in all.
5. Three failures, the alert sent, then a pass: one recovery note, "It had failed 3 checks in a row since" and the first failure's time. A later failure and its confirmation send a new alert.
6. A brain whose reply takes 30 seconds: the check returns at 10 seconds as a failure named `TimeoutError`, and a check started while that call still runs makes no second call.
7. A poster that raises on the alert: an ERROR line with the class name, no crash, and the alert sent at the next failed check.
8. An error whose message holds `sk-ant-api03-EXAMPLE`: that string is in no log line and in no alert.
9. BRAIN_CHECK_MINUTES of 0, and the echo brain: the lifespan starts no watch. BRAIN_CHECK_MINUTES of `-5`, `1441` or `soon`: the settings refuse to load.
10. An error with no `status_code`, such as a connection error: the alert reads the class name alone, with no "HTTP" part.

## Decisions left open, asked of James

1. The check costs about 0.02 USD a month in model calls on Haiku 5.5 (under 0.015 by the one measured check), and about 0.21 USD a month on the Bedrock fallback (spec 10.10). A new recurring cost is his to approve before the image that carries the check is deployed.
2. Whether the line should say the closed-line message while the check fails (spec 10.8). Not built; DR-028 holds the recommendation.

## Teach-back, after

James explains: why `/health` could not see a dead key; why the check goes through the same `Brain` interface as a turn and not to the provider's key endpoint; why one failure tells nobody and two do; why the alert leaves by the hand-off topic and not SES; why a new key in Secrets Manager does nothing until the task restarts. Grade against `candidate_line/brain/check.py`, the lifespan in `candidate_line/telephony/app.py` and the `brain-key` step of `scripts/deploy.sh` by line.
