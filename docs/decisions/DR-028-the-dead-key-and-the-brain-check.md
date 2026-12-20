# DR-028: The dead key, and the line's check of its own brain

Status: DRAFT
Built: post-tag, 2026-12-20 (card 11, `prompts/11-brain-check.md`)
Commit: this commit

## What it is

Two things in one record, because the second exists only for the first. The record of an outage: the deployed line greeted a caller and could not answer, because its model key was dead, and nobody was told. And the check that would have caught it: the line asks its brain for one short reply when it starts and every 15 minutes, mails the operator on the second failure in a row, and has one deploy step that puts a new key on the running line (spec section 10).

## What broke

- **The call.** On 2026-12-20 at 1:49:29 PM Central the operator dialled the deployed line. Gus greeted at 1:49:36. The line heard "Does the interview process take?" at 1:49:43 and "How long does the interview process take?" at 1:49:51, and both turns raised `anthropic.AuthenticationError`, HTTP 401, `authentication_error`, "invalid x-api-key". Each time the media path said the recovery line, "Sorry, I lost that. Could you say it again?" (`candidate_line/telephony/media.py`, the `except` of `_end_of_turn`). The call ended at 1:49:56 with no model span, no hand-off and no alert. Read 2026-12-20 from the line's log group and the trace store on the task's volume; n = 1 call, 2 turns.
- **It was not a mishearing.** The second transcript is the question word for word.
- **Since when.** Not known from the line's own records. The last model reply the deployed line got was on 2026-11-15 at 11:13 PM Central (the last model span in the trace store, a probe case of DR-027's live proof). The log group, searched from 2026-11-19 to 2026-12-20, holds one call, the one above, and the store holds no call between the two dates. So the key died at some point in those five weeks and no call was there to show it. (To be filled if the provider's console dates it: the key's status and last use.)
- **The same key was dead everywhere.** The Mac's keychain copy answered 401 on 2026-12-20, and the task's copy has the same fingerprint (a salted SHA-256 of each, compared without printing either). The secret in Secrets Manager was last written on 2026-11-04. No key is in the repository's history (searched for the key's shape, 0 hits).
- **Why nothing noticed.** `/health` answers `{"status": "ok", "brain": "anthropic"}`, the provider's name from the settings, without touching the brain, so the load balancer's target stayed healthy and the service at 1 of 1. The warm-up at start opens the speech clients and makes no model call. The task that took the call had started on 2026-11-23 and read the secret then; ECS does not test a secret's value, and a running task keeps the value it started with. A failed turn is logged and spoken over, and no path told a person. Text mode on the Mac failed the same way on its first turn.

## The cure

(To be filled when it is done, with times: the new key in the keychain and in Secrets Manager, the service restarted on the same task definition and image, the check inside the task, the dialled proof calls, `make text` and `make gate`.)

## The decision

- **The check runs inside the line, through the same `Brain` interface a turn uses.** It tests the thing that failed: this process, with the key it holds, getting a reply from the model it is set to. A new key in Secrets Manager does not change what a running task holds, so only the task can say whether its own key works.
- **A real reply, not a look at the key.** One call with a fixed system line, one user message and at most 8 output tokens. It also fails on a spent balance, a retired model id and a provider outage, which a key lookup would pass.
- **Two failures in a row before anyone is told**, the second 60 seconds after the first, so one slow or dropped call mails nobody. The check's client waits no longer than the check's 10 seconds and makes no retry (the SDK's own default is a 600-second read and two retries, anthropic 2.3.0), so a stalled call has ended before the recheck and the recheck asks again. Then one reminder a day, and one note when it answers again.
- **The count lives in the process.** A restart starts it again: a line restarted while it fails sends a new alert at its second check, and a line restarted with a good key sends no recovery note, so the alert's closing words say so and `make deploy STEP=brain-key` ends on its own check in the new task. Keeping the count on the volume was the alternative; it was not built, because the one restart that matters here is the rotation, and that step reports its own proof.
- **The alert leaves by the hand-off topic's email.** The task role may already publish to it and the operator's address is already subscribed and confirmed, so the alert needs no new resource, no new permission and no stack change. The weak point of this channel is the footer SNS adds to every note: its unsubscribe link ends the subscription for whoever opens it, a mail scanner included, and every publish still succeeds afterwards. The live subscription was confirmed by the operator's click in the mail (DR-023) and not with `AuthenticateOnUnsubscribe=true`: its `ConfirmationWasAuthenticated` attribute read false on 2026-12-20, so the link works. Until the subscription is confirmed again through the API with that flag, which needs the token from a new confirmation mail and so the operator, the guard is by hand: `make deploy STEP=brain-check` reads the topic's count of confirmed subscriptions and fails at none. It is not sent through SES, because the SES note still lands in the operator's spam folder (DR-023, 2026-11-04, 21:07) and an alert must be seen.
- **The alert carries the class and the status of the error and never its message**, so no key, request id or account id can ride in it.
- **Nothing a caller hears changes.** The check tells the operator; it does not close the line.
- **The key's rotation is one step, `make deploy STEP=brain-key`.** `deploy.sh secrets` never covered the model's key, and the outage's cure needed the same three moves in order: the secret, a restart, a check in the new task. The step restarts the service on the task definition it already has, so no stack parameter changes and the dialler's switch stays as it was. The image is the one its tag names when the new task starts, which is the old task's unless the tag was pushed again; the step compares the two digests and says so if they differ. The new task's check runs against the Anthropic API whatever brain the line is set to, since on a line set to Bedrock its own check would never use the key.

## The alternative rejected, and why

- **A CloudWatch metric filter on the log's "turn failed" lines with an alarm to the same topic.** It needs no code in the line, and it costs about 0.10 USD a month for the alarm. It was rejected because it fires only after a caller has hit the failure: on 2026-12-20 it would have told the operator at the moment he found out himself. In five weeks one call reached the line, so a check that waits for a caller waits for weeks.
- **A scheduled function outside the line that calls the model with the secret's value.** It tests the secret, not the key the running task holds, which are different things after a rotation without a restart. It also adds a function, a schedule, a role and their cost.
- **A call to the provider's models endpoint in place of a reply.** Free, and it would have caught a dead key. It passes when the balance is spent or the model id is retired, and it is an Anthropic-only path beside the one interface both providers share.
- **Failing `/health` while the brain fails.** The service would stop and start the task in a loop, the closed-line fallback would answer only between tasks, and a restart cannot mend a dead key. A health check that restarts is for a fault a restart cures.
- **A public endpoint that runs the check on request**, for an outside monitor to call. Anyone who found it could spend the model budget.

## What would change the decision

- The operator's ruling that a line which cannot answer should say the closed-line message. Recommended, and not built here because it changes what a caller hears: `/voice` would answer the closed-line message while the watch reads failing, as it does past the daily cap, so a caller is told to try later and is never greeted by a line that cannot answer.
- A firm whose coordinator is not the operator: then the alert gets a topic of its own, because the hand-off topic's readers are the coordinator's.
- The process itself down or the task unable to start: this check cannot see that, since it runs inside the process. ECS restarts a stopped task, and Twilio's fallback answers while none is up, but neither mails anyone. A check from outside is the cure and a separate decision.
- The budget stop on a Bedrock brain: the stop's deny policy would fail the check and deny the alert's publish in the same stroke. The stop has its own mail from AWS Budgets.
- The check's own calls showing up in the provider's rate limit or the bill beyond spec 10.10's arithmetic.

## Evidence

- The outage's facts, each with where it was read, are under "What broke".
- The fallback brain answered on the Mac on 2026-12-20 at about 2:16 PM Central: `BRAIN_PROVIDER=bedrock make text`, "How long does the interview process take?", answered from F1.2 with the section named, 2,483 ms, 5,533 tokens in and 114 out, n = 1. So the line had a way back without the dead key, by one stack parameter.
- The tests on 2026-12-20, `STATE_PATH=":memory:" uv run pytest -q` on this Mac as CI runs it: 1,370 passed before card 11 and 1,397 after, the 27 new being 25 in `tests/test_brain_check.py` (the card's ten examples and the other criteria) and one each in `tests/test_settings.py` and `tests/test_escalation.py`; n = 1 run before and 2 after. The first run after failed one hand-off test that waits 2 seconds on the queue's thread (`test_a_call_out_dialled_to_the_probe_number_is_held`) while ruff ran beside it; it passed alone and in the second full run.
- (To be filled: the tests' count, the check failing on a bad key and passing on a good one on the Mac with the live line untouched, the measured tokens of one check, the review.)

## Say it like this

> (Written after the teach-back.)

## Teach-back

Not yet.
