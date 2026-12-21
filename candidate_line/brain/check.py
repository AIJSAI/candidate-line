"""The line checks its own brain (spec section 10, DR-028).

Why: on 2026-12-20 a caller heard the greeting and then the recovery line on every turn, because the model's key
was dead, and nobody was told. `/health` answered without touching the brain, so the load balancer saw nothing.
Now the line asks its brain for one short reply when it starts and every BRAIN_CHECK_MINUTES, through the same
`Brain` interface, provider, model and key a call's turn uses, and tells the operator on the second failure in a
row. It writes no call, span or hand-off to the trace store, and nothing a caller hears changes.

Why the error is kept as its class name and status only: an SDK's message can carry part of a key, a request id
or an account id, and the alert is an email. The exception never leaves the thread that caught it.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import sys
import threading
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal, Protocol

from candidate_line.brain.provider import (
    AnthropicMessagesBrain,
    BedrockConverseBrain,
    Brain,
    Message,
    make_brain,
)
from candidate_line.escalation import SnsPoster, spoken_central
from candidate_line.settings import DEFAULT_BRAIN_CHECK_MINUTES, Settings

log = logging.getLogger("candidate_line.brain")

# About 30 input tokens (29 measured, DR-028) and at most 8 out (spec 10.10). Any reply passes; the words only keep it short.
CHECK_SYSTEM = "This is a health check. Reply with the one word ok."
CHECK_MESSAGES = (Message(role="user", text="Are you there?"),)
CHECK_MAX_TOKENS = 8
# A reply that has not come in this long is a failure (spec 10.2).
CHECK_TIMEOUT_S = 10.0
# The check's Bedrock client gives up on a connection this soon, so connect and read end inside the recheck's minute.
CHECK_CONNECT_TIMEOUT_S = 5.0
# One failure tells nobody and the line checks again this much later (spec 10.3).
RECHECK_AFTER_S = 60.0
# While the failures go on, one reminder this long after the alert or the last reminder (spec 10.3).
REMINDER_AFTER = timedelta(hours=24)
# A note's publish is bounded too, so a topic that never answers cannot stall the watch; the note is then owed.
SEND_TIMEOUT_S = 30.0
# The SNS client's own bounds: two attempts of at most 5 seconds to connect and 8 to read end inside SEND_TIMEOUT_S,
# so a publish the watch gave up on is never delivered after it and counted as owed (sent twice).
SNS_CONNECT_TIMEOUT_S = 5
SNS_READ_TIMEOUT_S = 8
SNS_ATTEMPTS = 2
# The provider and model of a brain that could not even be built, when the watch is not told them.
UNKNOWN = "unknown"

# The words, fixed (spec 10.5).
ALERT_SUBJECT = "Candidate Line: the line cannot answer callers"
REMINDER_SUBJECT = "Candidate Line: the line still cannot answer callers"
RECOVERY_SUBJECT = "Candidate Line: the line answers again"
ALERT_OPENING = (
    "The Candidate Line cannot get a reply from its model. A caller hears the greeting, and then "
    '"Sorry, I lost that. Could you say it again?" on every turn.'
)
# The count and the alert live in the process, so the closing says what a restart does (spec 10.3).
ALERT_CLOSING = (
    "This note repeats once a day while the check fails. One note follows when the line answers again, unless the "
    "line restarts first: a restarted line starts its count again and sends no recovery note, so after "
    '"make deploy STEP=brain-key" its own check is the proof.'
)
KEY_ADVICE = (
    'What to do: make a new key, store it with "make secret NAME=ANTHROPIC_API_KEY" and run '
    '"make deploy STEP=brain-key".'
)
LOG_ADVICE = 'What to do: read the line\'s log for "brain check".'
# The Anthropic API's statuses that a new key cures: a refused key (401) or one without access (403). A Bedrock
# refusal is about the task role, never this key, so its advice is the log's.
KEY_STATUSES = (401, 403)
# The SDK raises this, with no status, when it finds no key at all (anthropic 2.3.0, _client.py).
NO_KEY_ERROR = "TypeError"
# The Anthropic API's other statuses with a cure of their own (the API's errors page, read 2026-12-20): a spend limit
# reached answers 400, a billing problem 402, and a model id it does not know 404.
STATUS_ADVICE = {
    400: (
        "What to do: check the Anthropic account's spend limits in the Claude Console (a reached limit answers 400), "
        'then run "make brain-check" on the Mac.'
    ),
    402: (
        "What to do: check the Anthropic account's billing and payment details in the Claude Console, then run "
        '"make brain-check" on the Mac.'
    ),
    404: "What to do: the model id was not found; set a current model id and deploy a new image.",
}

NoteKind = Literal["alert", "reminder", "recovery"]


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class CheckResult:
    """One check. For a failure, the exception's class name and its integer `status_code` when it has one; never
    its message, so nothing a provider wrote into an error can reach a log line or an alert (spec 10.6)."""

    passed: bool
    provider: str
    model: str
    ms: int
    error: str | None = None
    status: int | None = None


@dataclass(frozen=True)
class Note:
    kind: NoteKind
    subject: str
    text: str


@dataclass(frozen=True)
class _Failure:
    error: str
    status: int | None = None


def _status_code(error: BaseException) -> int | None:
    status = getattr(error, "status_code", None)
    if status is None:
        # botocore's ClientError, Bedrock's refusals among them, carries its status in the response's metadata.
        response = getattr(error, "response", None)
        meta = response.get("ResponseMetadata") if isinstance(response, dict) else None
        status = meta.get("HTTPStatusCode") if isinstance(meta, dict) else None
    return status if isinstance(status, int) and not isinstance(status, bool) else None


def _failure(error: BaseException) -> _Failure:
    return _Failure(type(error).__name__, _status_code(error))


async def _off_loop(fn: Callable[[], object], timeout: float, name: str) -> _Failure | None:
    """Runs `fn` on a daemon thread of its own and waits at most `timeout` seconds. None when it returned; the class
    and status of what it raised; or TimeoutError when it had not finished in time.

    Why a daemon thread and not asyncio.to_thread: the default executor's threads are joined when the process exits,
    so a call the provider never answers would hold the task's shutdown until it did. A daemon thread is left
    behind at exit. Why the exception stays in the thread: only its class and status cross to the loop, so its
    message is never in a future whose unretrieved error asyncio would print."""
    loop = asyncio.get_running_loop()
    future: asyncio.Future[_Failure | None] = loop.create_future()

    def settle(outcome: _Failure | None) -> None:
        if not future.done():  # the check that waited for it timed out or was cancelled, and has moved on
            future.set_result(outcome)

    def work() -> None:
        outcome: _Failure | None
        try:
            fn()
            outcome = None
        # BaseException too: one left uncaught would end the thread with the future unsettled, and the thread's
        # excepthook would print its traceback, message and all, to the line's log.
        except BaseException as error:  # noqa: BLE001  (named by class and status only; the message stays here)
            outcome = _failure(error)
        # The loop is closed when the process stopped while the call ran; nobody is waiting then.
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(settle, outcome)

    threading.Thread(target=work, name=name, daemon=True).start()
    try:
        return await asyncio.wait_for(future, timeout)
    except TimeoutError:
        return _Failure("TimeoutError")


# The brains with a check's call still running, by identity. The brain is held while its call runs, so its id is
# not reused by another object in that time.
_calls_running: dict[int, Brain] = {}
_calls_lock = threading.Lock()


async def check_brain(
    brain: Brain, timeout: float = CHECK_TIMEOUT_S, timer: Callable[[], float] = time.perf_counter
) -> CheckResult:
    """One call through `Brain.reply`: the fixed system line, one user message, at most 8 output tokens. A reply
    within `timeout` passes; an error or no reply in time fails. Never raises, except a cancellation at shutdown.

    While an earlier check's call to the same brain is still running, this one starts no second call and fails
    as TimeoutError, since that call has had no reply for longer than the timeout: calls do not pile up on a
    provider that is not answering, and the count of failures in a row goes on rising."""
    provider, model = str(brain.name), str(brain.model)
    key = id(brain)
    with _calls_lock:
        if key in _calls_running:
            return CheckResult(False, provider, model, 0, "TimeoutError")
        _calls_running[key] = brain

    def call() -> None:
        try:
            brain.reply(CHECK_SYSTEM, CHECK_MESSAGES, max_tokens=CHECK_MAX_TOKENS)
        finally:
            with _calls_lock:
                _calls_running.pop(key, None)

    started = timer()
    try:
        failure = await _off_loop(call, timeout, "brain-check")
    except Exception as error:  # noqa: BLE001  (the thread did not start, so nothing will release the brain)
        with _calls_lock:
            _calls_running.pop(key, None)
        failure = _failure(error)
    ms = max(0, round((timer() - started) * 1000))
    if failure is None:
        return CheckResult(True, provider, model, ms)
    return CheckResult(False, provider, model, ms, failure.error, failure.status)


# The words, built by pure functions so the tests read them whole.


def error_words(error: str | None, status: int | None) -> str:
    """ "AuthenticationError, HTTP 401", or the class alone when the error carries no status."""
    name = error or "unknown error"
    return f"{name}, HTTP {status}" if status is not None else name


def check_words(result: CheckResult, in_a_row: int = 1) -> str:
    """The check's one log line (spec 10.7)."""
    if result.passed:
        return f"brain check passed {result.provider} {result.model} {result.ms} ms"
    words = error_words(result.error, result.status)
    return f"brain check failed {result.provider} {result.model} {words}, {in_a_row} in a row"


def advice_words(result: CheckResult) -> str:
    """What to do (spec 10.5). The key's and the statuses' cures are the Anthropic API's; any other provider, and
    any other error, sends the operator to the log."""
    if result.provider != "anthropic":
        return LOG_ADVICE
    if result.status in KEY_STATUSES or (result.status is None and result.error == NO_KEY_ERROR):
        return KEY_ADVICE
    return STATUS_ADVICE.get(result.status, LOG_ADVICE) if result.status is not None else LOG_ADVICE


def alert_note(result: CheckResult, first_failed_at: datetime, count: int, reminder: bool = False) -> Note:
    """The alert, or the reminder: the same words under the reminder's subject (spec 10.5)."""
    advice = advice_words(result)
    facts = (
        f"The provider is {result.provider} and the model is {result.model}. "
        f"The error is {error_words(result.error, result.status)}. "
        f"The line has failed {count} checks in a row since {spoken_central(first_failed_at)}."
    )
    text = f"{ALERT_OPENING}\n\n{facts}\n\n{advice}\n\n{ALERT_CLOSING}"
    if reminder:
        return Note("reminder", REMINDER_SUBJECT, text)
    return Note("alert", ALERT_SUBJECT, text)


def recovery_note(replied_at: datetime, count: int, first_failed_at: datetime) -> Note:
    text = (
        f"The Candidate Line's model replied at {spoken_central(replied_at)}. "
        f"It had failed {count} checks in a row since {spoken_central(first_failed_at)}."
    )
    return Note("recovery", RECOVERY_SUBJECT, text)


class NotePoster(Protocol):
    def publish(self, subject: str, text: str) -> None: ...


class LogNotes:
    """No topic (a Mac, a test): the note is written to the log only (spec 10.4), on one line."""

    def publish(self, subject: str, text: str) -> None:
        log.warning("[brain note] %s: %s", subject, " ".join(text.split()))


def note_poster(sns_topic_arn: str | None) -> NotePoster:
    """The hand-off topic's email when SNS_TOPIC_ARN is set, the log otherwise. Never SES, whose notes land in the
    operator's spam folder (DR-023); the task role may already publish to the topic (DR-028). The client is bounded
    so a publish ends inside SEND_TIMEOUT_S: one that ended after the watch gave up would be delivered and still
    counted as owed, and the alert would go again at every failed check."""
    if not sns_topic_arn:
        return LogNotes()
    parts = sns_topic_arn.split(":")
    if len(parts) != 6 or not parts[3]:
        return SnsPoster(sns_topic_arn)  # refuses the malformed ARN with its own message
    import boto3
    from botocore.config import Config

    config = Config(
        connect_timeout=SNS_CONNECT_TIMEOUT_S,
        read_timeout=SNS_READ_TIMEOUT_S,
        retries={"total_max_attempts": SNS_ATTEMPTS},
    )
    return SnsPoster(sns_topic_arn, client=boto3.client("sns", region_name=parts[3], config=config))


def make_check_brain(settings: Settings) -> Brain:
    """The brain a call builds (the same provider, model and key), with its client's own wait bounded to the check's
    10 seconds and no retry. The SDKs' defaults wait far longer (the Anthropic client 600 seconds to read, twice
    more on a retry), so a stalled call would still be running at the 60-second recheck and count as a second
    failure; bounded, it has ended by then, the recheck asks again, and one stalled call mails nobody (DR-028).
    The provider switch is make_brain's (DR-003); only the clients' bounds differ."""
    if settings.brain_provider == "anthropic":
        import anthropic

        client = anthropic.Anthropic(timeout=CHECK_TIMEOUT_S, max_retries=0)
        return AnthropicMessagesBrain(settings.anthropic_model_id, client=client)
    if settings.brain_provider == "bedrock":
        import boto3
        from botocore.config import Config

        config = Config(
            connect_timeout=CHECK_CONNECT_TIMEOUT_S,
            read_timeout=CHECK_TIMEOUT_S,
            retries={"total_max_attempts": 1},
        )
        client = boto3.client("bedrock-runtime", region_name=settings.aws_region, config=config)
        return BedrockConverseBrain(settings.bedrock_model_id, settings.aws_region, client=client)
    return make_brain(settings)


def configured_names(settings: Settings) -> tuple[str, str]:
    """The provider and the model the settings name, for a check whose brain could not be built."""
    model = settings.bedrock_model_id if settings.brain_provider == "bedrock" else settings.anthropic_model_id
    return settings.brain_provider, model


class BrainWatch:
    """Checks the brain for the life of the process and decides what the operator is told (spec 10.3).

    The brain is built on the first check, as a call builds its own, so a brain that cannot be built is a failed
    check and not a process that cannot start. The clock, the timer and the sleep are passed in, so the tests run
    the real rules on fake time. The count and the alert live in this object, so a restart starts them again."""

    def __init__(
        self,
        brain: Callable[[], Brain],
        poster: NotePoster,
        interval_s: float = DEFAULT_BRAIN_CHECK_MINUTES * 60,
        clock: Callable[[], datetime] = _utc_now,
        timer: Callable[[], float] = time.perf_counter,
        timeout_s: float = CHECK_TIMEOUT_S,
        send_timeout_s: float = SEND_TIMEOUT_S,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        provider: str = UNKNOWN,
        model: str = UNKNOWN,
    ) -> None:
        # A shorter interval would call the model in a tight loop on a working brain (spec 10.1 allows 1 minute).
        if interval_s < RECHECK_AFTER_S:
            raise ValueError(f"interval_s must be at least {RECHECK_AFTER_S:.0f} seconds, not {interval_s}")
        self._make_brain = brain
        self._provider = provider
        self._model = model
        self._brain: Brain | None = None
        self._poster = poster
        self.interval_s = interval_s
        self._clock = clock
        self._timer = timer
        self._timeout_s = timeout_s
        self._send_timeout_s = send_timeout_s
        self._sleep = sleep
        # The failed checks in a row, and when the first of them ran.
        self.failures = 0
        self.first_failed_at: datetime | None = None
        # When the alert or the last reminder reached the poster; None while no alert has been sent for this run.
        self.alerted_at: datetime | None = None
        # A recovery note the poster refused, tried again at the next check that passes.
        self.owed_recovery: Note | None = None

    def next_delay(self) -> float:
        """60 seconds after a first failure, so one slow or dropped call mails nobody; the interval otherwise. The
        check's client gives up well inside that minute (make_check_brain), so the recheck makes a fresh call; a
        call still running at the recheck, which a bounded client never leaves, counts as the second failure."""
        return RECHECK_AFTER_S if self.failures == 1 else self.interval_s

    def decide(self, result: CheckResult, now: datetime) -> Note | None:
        """Counts the result and says what to send, if anything. A note counts as sent only when the poster takes
        it (`delivered`), so an alert or reminder the poster refused is built again at the next failed check."""
        if result.passed:
            note: Note | None = None
            if self.alerted_at is not None and self.first_failed_at is not None:
                note = recovery_note(now, self.failures, self.first_failed_at)
            elif self.owed_recovery is not None:
                note = self.owed_recovery
            self.failures, self.first_failed_at, self.alerted_at = 0, None, None
            return note
        self.failures += 1
        if self.failures == 1:
            # One failure tells nobody, so a recovery still owed for an alert that was sent stays owed.
            self.first_failed_at = now
            return None
        # A new run of failures that alerts: a recovery the poster refused would now say the wrong thing.
        self.owed_recovery = None
        first = self.first_failed_at or now
        if self.alerted_at is None:
            return alert_note(result, first, self.failures)
        if now - self.alerted_at >= REMINDER_AFTER:
            return alert_note(result, first, self.failures, reminder=True)
        return None

    def delivered(self, note: Note, now: datetime, ok: bool) -> None:
        if note.kind == "recovery":
            self.owed_recovery = None if ok else note
        elif ok:
            self.alerted_at = now

    async def check_once(self) -> CheckResult:
        """One check, its log line, and the note it calls for. A send that fails is logged by its class."""
        now = self._clock()
        result = await self._check()
        note = self.decide(result, now)
        if result.passed:
            log.info("%s", check_words(result))
        else:
            log.error("%s", check_words(result, self.failures))
        if note is not None:
            await self._send(note, now)
        return result

    async def _check(self) -> CheckResult:
        if self._brain is None:
            try:
                self._brain = self._make_brain()
            except Exception as error:  # noqa: BLE001  (a brain that cannot be built is a failed check)
                failure = _failure(error)
                return CheckResult(False, self._provider, self._model, 0, failure.error, failure.status)
        return await check_brain(self._brain, self._timeout_s, self._timer)

    async def _send(self, note: Note, now: datetime) -> None:
        poster = self._poster
        failure = await _off_loop(
            lambda: poster.publish(note.subject, note.text), self._send_timeout_s, "brain-note"
        )
        self.delivered(note, now, ok=failure is None)
        if failure is None:
            log.info("brain check %s sent", note.kind)
        else:
            log.error("brain check %s not sent: %s", note.kind, failure.error)

    async def run(self) -> None:
        """Checks at once, then after each `next_delay`, until cancelled. A check that raises is logged by its
        class and the next one runs, so one bad check never ends the watch."""
        while True:
            try:
                await self.check_once()
            except Exception as error:  # noqa: BLE001  (logged by class only; the message may hold anything)
                log.error("brain check could not run: %s", type(error).__name__)
            await self._sleep(self.next_delay())


def watch_from_settings(settings: Settings) -> BrainWatch | None:
    """The lifespan's watch (spec 10.1): none for the echo brain, which has no model to check, or with
    BRAIN_CHECK_MINUTES=0. Its brain is built the way a call's is, with the check's bounded client."""
    if settings.brain_provider == "echo" or not settings.brain_check_minutes:
        return None
    provider, model = configured_names(settings)
    return BrainWatch(
        lambda: make_check_brain(settings),
        note_poster(settings.sns_topic_arn),
        interval_s=settings.brain_check_minutes * 60,
        provider=provider,
        model=model,
    )


def main() -> int:
    """`python -m candidate_line.brain.check`: one check from the settings, its log words printed, 0 on a pass and
    1 on a failure (spec 10.9). It sends nothing. With no check run, 2: the echo brain has no model, and settings
    that do not load are not the key's fault, so `deploy.sh brain-key` never blames the key for them."""
    try:
        settings = Settings.from_env()
    except ValueError:
        print("brain check not run: the settings did not load")
        return 2
    if settings.brain_provider == "echo":
        print("brain check not run: the echo brain has no model to check")
        return 2
    provider, model = configured_names(settings)
    try:
        brain = make_check_brain(settings)
    except Exception as error:  # noqa: BLE001  (named by class and status only)
        failure = _failure(error)
        result = CheckResult(False, provider, model, 0, failure.error, failure.status)
    else:
        result = asyncio.run(check_brain(brain))
    print(check_words(result))
    return 0 if result.passed else 1


if __name__ == "__main__":
    sys.exit(main())
