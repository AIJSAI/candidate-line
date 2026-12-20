"""The line's check of its own brain (spec section 10, card 11, DR-028).

Every test runs the real check, the real watch and the real words against a fake brain, a fake clock and timer and
a fake poster: the stand-ins replace the provider and the mail beneath the code, never the code under test. The
errors are the Anthropic SDK's own classes, so the class name and the status come from where the live line gets
them. Each "Example" test is one of the card's ten examples of correct, written before the code.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import anthropic
import httpx2
import pytest
from fastapi.testclient import TestClient

from candidate_line.brain import check
from candidate_line.brain.check import (
    ALERT_SUBJECT,
    CHECK_MAX_TOKENS,
    CHECK_SYSTEM,
    CHECK_TIMEOUT_S,
    RECOVERY_SUBJECT,
    REMINDER_SUBJECT,
    BrainWatch,
    CheckResult,
    LogNotes,
    check_brain,
)
from candidate_line.brain.provider import AnthropicMessagesBrain, BedrockConverseBrain, Reply
from candidate_line.escalation import SnsPoster
from candidate_line.hooks import default_hooks
from candidate_line.persona import RECOVERY_LINE
from candidate_line.settings import Settings
from candidate_line.telephony.app import Deps, create_app, default_deps

ROOT = Path(__file__).resolve().parent.parent
# 1:49:29 PM Central on 2026-12-20, the minute the dead key was found (DR-028).
T0 = datetime(2026, 12, 20, 19, 49, 29, tzinfo=UTC)
T0_WORDS = "1:49 PM Central on Sunday 20 December 2026"
REQUEST = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
# A string in the shape of a key, made up for the test: it must reach no log line and no alert.
KEY_SHAPE = "sk-ant-api03-EXAMPLE"


def auth_error(message: str = "invalid x-api-key") -> anthropic.AuthenticationError:
    return anthropic.AuthenticationError(message, response=httpx2.Response(401, request=REQUEST), body=None)


def connection_error() -> anthropic.APIConnectionError:
    return anthropic.APIConnectionError(request=REQUEST)


def ok_reply() -> Reply:
    return Reply("ok", 20, 1, 400, "anthropic", "claude-haiku-5-5")


class FakeClock:
    def __init__(self, start: datetime = T0) -> None:
        self.at = start

    def now(self) -> datetime:
        return self.at

    def advance(self, seconds: float) -> None:
        self.at += timedelta(seconds=seconds)


class FakeTimer:
    """The check's millisecond timer; the fake brain moves it by the time its reply takes."""

    def __init__(self) -> None:
        self.at = 100.0

    def __call__(self) -> float:
        return self.at


class FakeBrain:
    """Answers each call with the next outcome (a Reply, or an exception to raise), the last one repeating. With a
    gate it waits on it first, standing for a provider that takes that long to answer."""

    name = "anthropic"
    model = "claude-haiku-5-5"

    def __init__(
        self,
        *outcomes: Reply | Exception,
        timer: FakeTimer | None = None,
        takes_s: float = 0.0,
        gate: threading.Event | None = None,
    ) -> None:
        self.outcomes = list(outcomes) or [ok_reply()]
        self.timer = timer
        self.takes_s = takes_s
        self.gate = gate
        self.calls: list[tuple[str, tuple, int, tuple]] = []
        self.entered = threading.Event()

    def reply(self, system, messages, max_tokens=200, tools=()):  # the Brain protocol's signature
        self.calls.append((system, tuple(messages), max_tokens, tuple(tools)))
        self.entered.set()
        if self.gate is not None:
            self.gate.wait(30)  # a reply that takes 30 seconds, unless the test releases it sooner
        if self.timer is not None:
            self.timer.at += self.takes_s
        outcome = self.outcomes.pop(0) if len(self.outcomes) > 1 else self.outcomes[0]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class FakePoster:
    """Records each note with the fake clock's time, or raises for the first `fails` notes."""

    def __init__(self, clock: FakeClock | None = None, fails: int = 0) -> None:
        self.clock = clock
        self.fails = fails
        self.sent: list[tuple[datetime | None, str, str]] = []

    def publish(self, subject: str, text: str) -> None:
        if self.fails:
            self.fails -= 1
            raise RuntimeError(f"SNS publish failed for {KEY_SHAPE}")
        self.sent.append((self.clock.now() if self.clock else None, subject, text))


class StopWatch(BaseException):
    """Ends a watch's run in a test; a BaseException, so the run's own guard does not catch it."""


class FakeSleep:
    """The watch's sleep on fake time: records each delay, moves the clock by it, and ends the run after
    `checks` checks."""

    def __init__(self, clock: FakeClock, checks: int) -> None:
        self.clock = clock
        self.checks = checks
        self.delays: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.delays.append(seconds)
        if len(self.delays) >= self.checks:
            raise StopWatch
        self.clock.advance(seconds)


def watch_over(
    brain: FakeBrain,
    poster: object,
    clock: FakeClock,
    timer: FakeTimer | None = None,
    sleep: FakeSleep | None = None,
) -> BrainWatch:
    kwargs: dict = {"clock": clock.now, "interval_s": 15 * 60}
    if timer is not None:
        kwargs["timer"] = timer
    if sleep is not None:
        kwargs["sleep"] = sleep
    return BrainWatch(lambda: brain, poster, **kwargs)  # type: ignore[arg-type]


def brain_lines(caplog: pytest.LogCaptureFixture) -> list[tuple[str, str]]:
    return [(r.levelname, r.getMessage()) for r in caplog.records if r.name == "candidate_line.brain"]


def run_checks(watch: BrainWatch, clock: FakeClock, gaps_s: list[float]) -> None:
    """One check now, then one after each gap, on the fake clock."""

    async def go() -> None:
        await watch.check_once()
        for gap in gaps_s:
            clock.advance(gap)
            await watch.check_once()

    asyncio.run(go())


def alert_text(error: str, count: int, since: str, advice: str) -> str:
    return (
        "The Candidate Line cannot get a reply from its model. A caller hears the greeting, and then "
        '"Sorry, I lost that. Could you say it again?" on every turn.\n'
        "\n"
        f"The provider is anthropic and the model is claude-haiku-5-5. The error is {error}. "
        f"The line has failed {count} checks in a row since {since}.\n"
        "\n"
        f"{advice}\n"
        "\n"
        "This note repeats once a day while the check fails. One note follows when the line answers again, unless "
        "the line restarts first: a restarted line starts its count again and sends no recovery note, so after "
        '"make deploy STEP=brain-key" its own check is the proof.'
    )


KEY_ADVICE = (
    'What to do: make a new key, store it with "make secret NAME=ANTHROPIC_API_KEY" and run '
    '"make deploy STEP=brain-key".'
)
LOG_ADVICE = 'What to do: read the line\'s log for "brain check".'


# The card's ten examples.


def test_example_1_a_brain_that_replies_in_400_ms_passes_with_one_info_line_and_sends_nothing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    clock, timer = FakeClock(), FakeTimer()
    brain, poster = FakeBrain(ok_reply(), timer=timer, takes_s=0.4), FakePoster(clock)
    with caplog.at_level(logging.DEBUG, logger="candidate_line"):
        result = asyncio.run(watch_over(brain, poster, clock, timer).check_once())
    assert result == CheckResult(True, "anthropic", "claude-haiku-5-5", 400)
    assert brain_lines(caplog) == [("INFO", "brain check passed anthropic claude-haiku-5-5 400 ms")]
    assert poster.sent == []


def test_example_2_a_failure_then_a_pass_60_seconds_later_logs_both_and_sends_nothing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    clock, timer = FakeClock(), FakeTimer()
    brain = FakeBrain(auth_error(), ok_reply(), timer=timer, takes_s=0.4)
    poster, sleep = FakePoster(clock), FakeSleep(clock, checks=2)
    watch = watch_over(brain, poster, clock, timer, sleep)
    with caplog.at_level(logging.DEBUG, logger="candidate_line"), pytest.raises(StopWatch):
        asyncio.run(watch.run())
    assert sleep.delays == [60.0, 900.0]  # the recheck a minute after the first failure, then the interval
    assert brain_lines(caplog) == [
        ("ERROR", "brain check failed anthropic claude-haiku-5-5 AuthenticationError, HTTP 401, 1 in a row"),
        ("INFO", "brain check passed anthropic claude-haiku-5-5 400 ms"),
    ]
    assert poster.sent == [] and len(brain.calls) == 2 and watch.failures == 0


def test_example_3_two_failures_in_a_row_send_exactly_one_alert_in_the_fixed_words(
    caplog: pytest.LogCaptureFixture,
) -> None:
    clock = FakeClock()
    brain, poster = FakeBrain(auth_error()), FakePoster(clock)
    watch = watch_over(brain, poster, clock)
    with caplog.at_level(logging.DEBUG, logger="candidate_line"):
        run_checks(watch, clock, [60])
    [(sent_at, subject, text)] = poster.sent
    assert subject == "Candidate Line: the line cannot answer callers" == ALERT_SUBJECT
    assert "AuthenticationError, HTTP 401" in text and T0_WORDS in text and "2 checks in a row" in text
    assert text == alert_text("AuthenticationError, HTTP 401", 2, T0_WORDS, KEY_ADVICE)
    assert sent_at == T0 + timedelta(seconds=60)
    assert RECOVERY_LINE in text  # the line a caller hears, as persona.py says it, so the two cannot drift
    assert brain_lines(caplog)[-2:] == [
        ("ERROR", "brain check failed anthropic claude-haiku-5-5 AuthenticationError, HTTP 401, 2 in a row"),
        ("INFO", "brain check alert sent"),
    ]


def test_example_4_200_failures_over_50_hours_send_the_alert_and_a_reminder_after_24_and_48_hours() -> None:
    clock = FakeClock()
    brain, poster, sleep = FakeBrain(auth_error()), FakePoster(clock), FakeSleep(clock, checks=200)
    watch = watch_over(brain, poster, clock, sleep=sleep)
    with pytest.raises(StopWatch):
        asyncio.run(watch.run())
    assert len(brain.calls) == 200 and watch.failures == 200
    assert clock.now() - T0 == timedelta(hours=49, minutes=31)  # the 200th check, at 15-minute steps
    alert_at = T0 + timedelta(seconds=60)
    assert [(at, subject) for at, subject, _ in poster.sent] == [
        (alert_at, ALERT_SUBJECT),
        (alert_at + timedelta(hours=24), REMINDER_SUBJECT),
        (alert_at + timedelta(hours=48), REMINDER_SUBJECT),
    ]
    assert REMINDER_SUBJECT == "Candidate Line: the line still cannot answer callers"
    # The reminder carries the same words with the count at its time and the first failure's time.
    assert poster.sent[1][2] == alert_text("AuthenticationError, HTTP 401", 98, T0_WORDS, KEY_ADVICE)
    assert "194 checks in a row" in poster.sent[2][2]


def test_example_5_a_pass_after_an_alert_sends_one_recovery_and_a_later_failure_a_new_alert() -> None:
    clock = FakeClock()
    brain = FakeBrain(
        auth_error(), auth_error(), auth_error(), ok_reply(), connection_error(), connection_error()
    )
    poster = FakePoster(clock)
    watch = watch_over(brain, poster, clock)
    run_checks(watch, clock, [60, 900, 900, 3600, 60])
    subjects = [subject for _, subject, _ in poster.sent]
    assert subjects == [ALERT_SUBJECT, RECOVERY_SUBJECT, ALERT_SUBJECT]
    assert RECOVERY_SUBJECT == "Candidate Line: the line answers again"
    replied_at = "2:20 PM Central on Sunday 20 December 2026"  # T0 + 60 s + 900 s + 900 s
    assert poster.sent[1][2] == (
        f"The Candidate Line's model replied at {replied_at}. It had failed 3 checks in a row since {T0_WORDS}."
    )
    assert "It had failed 3 checks in a row since" in poster.sent[1][2]
    new_first = "3:20 PM Central on Sunday 20 December 2026"  # an hour after the pass
    assert poster.sent[2][2] == alert_text("APIConnectionError", 2, new_first, LOG_ADVICE)


def test_example_6_a_reply_that_takes_30_seconds_fails_at_the_timeout_and_starts_no_second_call() -> None:
    # The 10 seconds, scaled to a tenth of a second so the test runs fast; the default is the spec's.
    assert CHECK_TIMEOUT_S == 10.0
    assert inspect.signature(check_brain).parameters["timeout"].default == CHECK_TIMEOUT_S
    gate = threading.Event()
    brain = FakeBrain(ok_reply(), gate=gate)
    ticks: list[float] = []

    async def ticker() -> None:
        for _ in range(5):
            await asyncio.sleep(0.01)
            ticks.append(time.perf_counter())

    async def scenario() -> tuple[CheckResult, CheckResult, float, float]:
        started = time.perf_counter()
        first, _ = await asyncio.gather(check_brain(brain, timeout=0.1), ticker())
        returned = time.perf_counter()
        second = await check_brain(brain, timeout=0.1)
        return first, second, returned - started, returned

    try:
        first, second, took, returned = asyncio.run(scenario())
        assert (first.passed, first.error, first.status) == (False, "TimeoutError", None)
        assert 0.1 <= took < 2.0  # back at the timeout, not when the 30-second reply comes
        assert (
            len(ticks) == 5 and ticks[-1] < returned
        )  # the loop ran on while the call was out on its thread
        assert (second.passed, second.error) == (False, "TimeoutError")
        assert len(brain.calls) == 1  # no second call while the first still runs
    finally:
        gate.set()
    deadline = time.monotonic() + 5
    while id(brain) in check._calls_running and time.monotonic() < deadline:
        time.sleep(0.01)
    third = asyncio.run(check_brain(brain, timeout=1.0))
    assert third.passed and len(brain.calls) == 2  # once the slow call ends, the next check calls again


def test_example_6_through_the_watch_the_stuck_call_counts_and_alerts_with_no_http_part() -> None:
    clock, gate = FakeClock(), threading.Event()
    brain, poster = FakeBrain(ok_reply(), gate=gate), FakePoster(clock)
    watch = BrainWatch(lambda: brain, poster, clock=clock.now, timeout_s=0.05)
    try:
        run_checks(watch, clock, [60])
    finally:
        gate.set()
    assert len(brain.calls) == 1 and watch.failures == 2
    [(_, subject, text)] = poster.sent
    assert subject == ALERT_SUBJECT and "The error is TimeoutError." in text and "HTTP" not in text


def test_example_7_a_poster_that_raises_is_logged_by_class_and_the_alert_goes_at_the_next_failure(
    caplog: pytest.LogCaptureFixture,
) -> None:
    clock = FakeClock()
    brain, poster = FakeBrain(auth_error()), FakePoster(clock, fails=1)
    watch = watch_over(brain, poster, clock)
    with caplog.at_level(logging.DEBUG, logger="candidate_line"):
        run_checks(watch, clock, [60, 900, 900])
    assert ("ERROR", "brain check alert not sent: RuntimeError") in brain_lines(caplog)
    # The alert again at the third failure, with the count at that time; nothing at the fourth.
    [(sent_at, subject, text)] = poster.sent
    assert sent_at == T0 + timedelta(seconds=960) and subject == ALERT_SUBJECT
    assert text == alert_text("AuthenticationError, HTTP 401", 3, T0_WORDS, KEY_ADVICE)
    assert watch.failures == 4
    assert not any(KEY_SHAPE in message for _, message in brain_lines(caplog))


@pytest.mark.parametrize("to_the_log", [False, True])
def test_example_8_an_error_message_holding_a_key_reaches_no_log_line_and_no_alert(
    to_the_log: bool, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    clock = FakeClock()
    brain = FakeBrain(auth_error(f"invalid x-api-key: {KEY_SHAPE}"))
    poster = LogNotes() if to_the_log else FakePoster(clock)
    watch = watch_over(brain, poster, clock)
    with caplog.at_level(logging.DEBUG):
        run_checks(watch, clock, [60, 900])
    records = caplog.records
    assert any("brain check failed" in r.getMessage() for r in records)
    for r in records:
        assert KEY_SHAPE not in r.getMessage() and KEY_SHAPE not in str(r.args)
        assert r.exc_info is None and r.exc_text is None  # no traceback, which would print the message
    if to_the_log:
        [note] = [r for r in records if r.getMessage().startswith("[brain note]")]
        assert note.levelname == "WARNING" and "AuthenticationError, HTTP 401" in note.getMessage()
    else:
        [(_, subject, text)] = poster.sent  # type: ignore[union-attr]
        assert KEY_SHAPE not in subject and KEY_SHAPE not in text
    out, err = capsys.readouterr()
    assert KEY_SHAPE not in out and KEY_SHAPE not in err
    result = asyncio.run(check_brain(brain))
    assert KEY_SHAPE not in repr(result) and result.error == "AuthenticationError" and result.status == 401


@pytest.mark.parametrize("bad", ["-5", "1441", "soon"])
def test_example_9_brain_check_minutes_out_of_range_or_not_a_number_stops_the_settings(bad: str) -> None:
    with pytest.raises(ValueError, match="BRAIN_CHECK_MINUTES"):
        Settings.from_env({"BRAIN_CHECK_MINUTES": bad})


def test_example_9_zero_minutes_and_the_echo_brain_start_no_watch() -> None:
    assert default_deps(Settings.from_env({"BRAIN_CHECK_MINUTES": "0"})).brain_watch is None
    assert default_deps(Settings.from_env({"BRAIN_PROVIDER": "echo"})).brain_watch is None
    watch = default_deps(Settings.from_env({})).brain_watch  # the live brain, every 15 minutes by default
    assert isinstance(watch, BrainWatch) and watch.interval_s == 900
    assert isinstance(watch._poster, LogNotes)  # no topic: the log only
    every_hour = default_deps(Settings.from_env({"BRAIN_CHECK_MINUTES": "60", "BRAIN_PROVIDER": "bedrock"}))
    assert every_hour.brain_watch is not None and every_hour.brain_watch.interval_s == 3600


def test_example_10_an_error_with_no_status_reads_its_class_alone_with_no_http_part() -> None:
    clock = FakeClock()
    brain, poster = FakeBrain(connection_error()), FakePoster(clock)
    run_checks(watch_over(brain, poster, clock), clock, [60])
    [(_, subject, text)] = poster.sent
    assert subject == ALERT_SUBJECT
    assert "The error is APIConnectionError." in text and "HTTP" not in text
    assert text == alert_text("APIConnectionError", 2, T0_WORDS, LOG_ADVICE)


# The rest of the card's acceptance criteria.


def test_a_check_is_one_call_with_the_fixed_system_line_one_user_message_and_8_tokens() -> None:
    brain = FakeBrain()
    asyncio.run(check_brain(brain))
    [(system, messages, max_tokens, tools)] = brain.calls
    assert system == CHECK_SYSTEM and max_tokens == CHECK_MAX_TOKENS == 8 and tools == ()
    [message] = messages
    assert message.role == "user" and message.text and not message.tool_calls


def test_a_403_also_names_the_key_and_any_other_status_names_the_log() -> None:
    forbidden = CheckResult(False, "anthropic", "claude-haiku-5-5", 12, "PermissionDeniedError", 403)
    overloaded = CheckResult(False, "anthropic", "claude-haiku-5-5", 12, "InternalServerError", 529)
    assert check.alert_note(forbidden, T0, 2).text.count(KEY_ADVICE) == 1
    assert check.alert_note(overloaded, T0, 2).text == alert_text(
        "InternalServerError, HTTP 529", 2, T0_WORDS, LOG_ADVICE
    )


def test_a_brain_that_cannot_be_built_is_a_failed_check_and_the_watch_goes_on(
    caplog: pytest.LogCaptureFixture,
) -> None:
    clock, poster = FakeClock(), FakePoster(FakeClock())

    def unbuildable() -> FakeBrain:
        raise anthropic.AnthropicError(f"no credentials near {KEY_SHAPE}")

    watch = BrainWatch(unbuildable, poster, clock=clock.now)
    with caplog.at_level(logging.DEBUG, logger="candidate_line"):
        run_checks(watch, clock, [60])
    assert brain_lines(caplog)[0] == (
        "ERROR",
        "brain check failed unknown unknown AnthropicError, 1 in a row",
    )
    assert [subject for _, subject, _ in poster.sent] == [ALERT_SUBJECT]
    assert not any(KEY_SHAPE in m for _, m in brain_lines(caplog))


def test_the_watch_survives_an_exception_inside_a_check_and_logs_only_its_class(
    caplog: pytest.LogCaptureFixture,
) -> None:
    clock = FakeClock()
    times = iter([None, T0])

    def flaky_clock() -> datetime:
        at = next(times, T0)
        if at is None:
            raise ValueError(f"clock broke near {KEY_SHAPE}")
        return at

    sleep = FakeSleep(clock, checks=2)
    watch = BrainWatch(lambda: FakeBrain(), FakePoster(), clock=flaky_clock, sleep=sleep)
    with caplog.at_level(logging.DEBUG, logger="candidate_line"), pytest.raises(StopWatch):
        asyncio.run(watch.run())
    lines = brain_lines(caplog)
    assert lines[0] == ("ERROR", "brain check could not run: ValueError")
    assert lines[1][0] == "INFO" and lines[1][1].startswith("brain check passed anthropic claude-haiku-5-5")
    assert not any(KEY_SHAPE in m for _, m in lines)


def test_a_recovery_the_poster_refused_goes_at_the_next_pass_and_is_dropped_only_by_a_new_alert() -> None:
    clock = FakeClock()
    brain = FakeBrain(auth_error(), auth_error(), ok_reply(), ok_reply())
    poster = FakePoster(clock)
    watch = watch_over(brain, poster, clock)
    run_checks(watch, clock, [60])  # the alert
    poster.fails = 1
    run_checks(watch, clock, [900])  # two passes: the recovery refused, then sent
    assert [s for _, s, _ in poster.sent] == [ALERT_SUBJECT, RECOVERY_SUBJECT]
    assert watch.owed_recovery is None
    # One failure tells nobody (spec 10.3), so the recovery owed for the alert that was sent stays owed, and the
    # recheck's pass sends it.
    again_poster = FakePoster(clock)
    again = watch_over(
        FakeBrain(auth_error(), auth_error(), ok_reply(), auth_error(), ok_reply()), again_poster, clock
    )
    run_checks(again, clock, [60])
    again_poster.fails = 1
    run_checks(again, clock, [900])  # the recovery refused, then one failure: still owed
    assert again.owed_recovery is not None and again.failures == 1
    clock.advance(60)
    asyncio.run(again.check_once())  # the recheck passes
    assert [s for _, s, _ in again_poster.sent] == [ALERT_SUBJECT, RECOVERY_SUBJECT]
    assert "It had failed 2 checks in a row since" in again_poster.sent[1][2]
    assert again.owed_recovery is None and again.failures == 0
    # A second failure in a row starts a run that alerts: the owed recovery would say the wrong thing and goes.
    third_poster = FakePoster(clock)
    third = watch_over(
        FakeBrain(auth_error(), auth_error(), ok_reply(), auth_error(), auth_error()), third_poster, clock
    )
    run_checks(third, clock, [60])
    third_poster.fails = 1
    run_checks(third, clock, [900, 60])  # the recovery refused, then two failures in a row
    assert third.owed_recovery is None and third.failures == 2
    assert [s for _, s, _ in third_poster.sent] == [ALERT_SUBJECT, ALERT_SUBJECT]


def test_the_log_poster_writes_the_note_on_one_warning_line(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG, logger="candidate_line"):
        LogNotes().publish(ALERT_SUBJECT, "first line.\n\nsecond line.")
    assert brain_lines(caplog) == [
        ("WARNING", "[brain note] Candidate Line: the line cannot answer callers: first line. second line.")
    ]


def test_with_a_topic_set_the_watch_mails_through_the_sns_poster_on_a_bounded_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import boto3

    class FakeSns:
        def publish(self, **kwargs: str) -> dict[str, str]:
            return {"MessageId": "m-1"}

    built: list[tuple[str, str | None, object]] = []

    def client(service: str, region_name: str | None = None, config: object = None) -> FakeSns:
        built.append((service, region_name, config))
        return FakeSns()

    monkeypatch.setattr(boto3, "client", client)
    topic = "arn:aws:sns:us-east-1:000000000000:candidate-line-hand-offs"
    watch = default_deps(Settings.from_env({"SNS_TOPIC_ARN": topic})).brain_watch
    assert watch is not None and isinstance(watch._poster, SnsPoster)
    # The note's client, in the topic's region, ends a publish inside the watch's wait, so a publish the watch gave
    # up on is never delivered after it and sent again at the next failed check.
    [(service, region, config)] = [b for b in built if b[2] is not None]
    assert (service, region) == ("sns", "us-east-1")
    connect, read = config.connect_timeout, config.read_timeout  # type: ignore[attr-defined]
    attempts = config.retries["total_max_attempts"]  # type: ignore[attr-defined]
    assert (connect, read, attempts) == (5, 8, 2)
    assert attempts * (connect + read) < check.SEND_TIMEOUT_S
    with pytest.raises(ValueError, match="SNS_TOPIC_ARN"):
        check.note_poster("arn:aws:sns")  # a malformed ARN is refused with SnsPoster's own words


def test_the_lifespan_runs_the_watch_and_cancels_it_at_shutdown_without_waiting_on_the_brain() -> None:
    gate = threading.Event()
    brain = FakeBrain(ok_reply(), gate=gate)
    deps = Deps(
        transcriber=lambda: None,  # type: ignore[return-value]
        speaker=lambda: None,  # type: ignore[return-value]
        brain=lambda: None,  # type: ignore[return-value]
        hooks=default_hooks,
        brain_watch=BrainWatch(lambda: brain, FakePoster()),
    )
    app = create_app(Settings.from_env({"TRACE_STORE_PATH": ":memory:", "BRAIN_PROVIDER": "echo"}), deps)
    started = time.perf_counter()
    try:
        with TestClient(app) as client:
            # Startup did not wait for the check, and /health is unchanged while the brain hangs.
            assert client.get("/health").json() == {"status": "ok", "brain": "echo"}
            assert brain.entered.wait(5)
        assert time.perf_counter() - started < 5  # well under the 10-second wait and the 30-second reply
    finally:
        gate.set()
    assert len(brain.calls) == 1


def test_the_lifespan_cancels_the_watch_before_it_drains_the_hand_offs() -> None:
    order: list[str] = []
    sleeping = threading.Event()

    async def sleep_forever(_: float) -> None:
        sleeping.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            order.append("cancelled")
            raise

    class Drain:
        def drain(self, timeout: float = 5.0) -> None:
            order.append("drained")

    deps = Deps(
        transcriber=lambda: None,  # type: ignore[return-value]
        speaker=lambda: None,  # type: ignore[return-value]
        brain=lambda: None,  # type: ignore[return-value]
        hooks=default_hooks,
        escalations=Drain(),  # type: ignore[arg-type]
        brain_watch=BrainWatch(lambda: FakeBrain(), FakePoster(), sleep=sleep_forever),
    )
    app = create_app(Settings.from_env({"TRACE_STORE_PATH": ":memory:", "BRAIN_PROVIDER": "echo"}), deps)
    with TestClient(app):
        assert sleeping.wait(5)  # the first check has run and the watch waits for the next
    # The lifespan's own cancel, not the event loop's teardown after it, which would come after the drain.
    assert order == ["cancelled", "drained"]


def test_a_poster_that_hangs_is_bounded_and_the_alert_goes_at_the_next_failure(
    caplog: pytest.LogCaptureFixture,
) -> None:
    clock, gate = FakeClock(), threading.Event()

    class HangingOnce:
        def __init__(self) -> None:
            self.sent: list[str] = []
            self.hang = True

        def publish(self, subject: str, text: str) -> None:
            if self.hang:
                self.hang = False
                gate.wait(30)
                raise RuntimeError("late")
            self.sent.append(subject)

    poster = HangingOnce()
    watch = BrainWatch(lambda: FakeBrain(auth_error()), poster, clock=clock.now, send_timeout_s=0.05)
    started = time.perf_counter()
    try:
        with caplog.at_level(logging.DEBUG, logger="candidate_line"):
            run_checks(watch, clock, [60, 900])
    finally:
        gate.set()
    assert time.perf_counter() - started < 2
    assert ("ERROR", "brain check alert not sent: TimeoutError") in brain_lines(caplog)
    assert poster.sent == [ALERT_SUBJECT]


def test_the_checks_brain_is_the_turns_provider_and_model_with_its_wait_bounded_and_no_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import boto3

    # A made-up value, so the real client is built with no key from this shell and no call is made.
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-not-a-key")
    brain = check.make_check_brain(Settings.from_env({"BRAIN_PROVIDER": "anthropic"}))
    assert isinstance(brain, AnthropicMessagesBrain) and brain.model == "claude-haiku-5-5"
    assert brain._client.timeout == CHECK_TIMEOUT_S == 10.0 and brain._client.max_retries == 0
    built: list[tuple[str, str | None, object]] = []

    def client(service: str, region_name: str | None = None, config: object = None) -> object:
        built.append((service, region_name, config))
        return object()

    monkeypatch.setattr(boto3, "client", client)
    bedrock = check.make_check_brain(Settings.from_env({"BRAIN_PROVIDER": "bedrock"}))
    assert isinstance(bedrock, BedrockConverseBrain)
    assert bedrock.model == "us.anthropic.claude-haiku-4-5-20251001-v1:0"
    [(service, region, config)] = built
    assert (service, region) == ("bedrock-runtime", "us-east-1")
    connect, read = config.connect_timeout, config.read_timeout  # type: ignore[attr-defined]
    assert (connect, read, config.retries) == (5.0, 10.0, {"total_max_attempts": 1})  # type: ignore[attr-defined]
    # Either client has given up well before the recheck, so the recheck makes a fresh call.
    assert connect + read < check.RECHECK_AFTER_S
    # The watch the lifespan runs builds this brain, and names the settings' brain when it cannot be built.
    watch = default_deps(Settings.from_env({"BRAIN_PROVIDER": "bedrock"})).brain_watch
    assert watch is not None and isinstance(watch._make_brain(), BedrockConverseBrain)
    assert (watch._provider, watch._model) == ("bedrock", "us.anthropic.claude-haiku-4-5-20251001-v1:0")


def test_a_stalled_call_that_ends_before_the_recheck_counts_once_and_the_recheck_asks_again() -> None:
    clock, gate = FakeClock(), threading.Event()
    brain, poster = FakeBrain(ok_reply(), gate=gate), FakePoster(clock)
    watch = BrainWatch(lambda: brain, poster, clock=clock.now, timeout_s=0.05)

    async def go() -> tuple[CheckResult, CheckResult]:
        first = await watch.check_once()
        gate.set()  # the bounded client ends the stalled call well inside the minute
        deadline = time.monotonic() + 5
        while id(brain) in check._calls_running and time.monotonic() < deadline:
            await asyncio.sleep(0.01)
        clock.advance(60)
        return first, await watch.check_once()

    first, second = asyncio.run(go())
    assert (first.passed, first.error) == (False, "TimeoutError") and second.passed
    assert len(brain.calls) == 2 and watch.failures == 0 and poster.sent == []


def test_a_brain_that_cannot_be_built_is_named_by_the_settings_brain(
    caplog: pytest.LogCaptureFixture,
) -> None:
    clock, poster = FakeClock(), FakePoster(FakeClock())

    def unbuildable() -> FakeBrain:
        raise ValueError("botocore could not read its configuration")

    model = "us.anthropic.claude-haiku-4-5-20251001-v1:0"
    watch = BrainWatch(unbuildable, poster, clock=clock.now, provider="bedrock", model=model)
    with caplog.at_level(logging.DEBUG, logger="candidate_line"):
        run_checks(watch, clock, [60])
    assert brain_lines(caplog)[0] == ("ERROR", f"brain check failed bedrock {model} ValueError, 1 in a row")
    [(_, subject, text)] = poster.sent
    assert subject == ALERT_SUBJECT and f"The provider is bedrock and the model is {model}." in text


@pytest.mark.parametrize("interval", [0, -1, 59.0])
def test_a_watch_refuses_an_interval_shorter_than_the_recheck(interval: float) -> None:
    with pytest.raises(ValueError, match="interval_s must be at least 60 seconds"):
        BrainWatch(lambda: FakeBrain(), FakePoster(), interval_s=interval)
    assert (
        BrainWatch(lambda: FakeBrain(), FakePoster(), interval_s=60).interval_s == 60
    )  # 1 minute, spec 10.1


def test_a_bedrock_refusal_carries_its_http_status_and_never_the_anthropic_keys_advice() -> None:
    from botocore.exceptions import ClientError

    class AccessDeniedException(ClientError):
        """The class botocore builds for Bedrock's refusal, with its status in the response's metadata."""

    class BedrockBrain(FakeBrain):
        name = "bedrock"
        model = "us.anthropic.claude-haiku-4-5-20251001-v1:0"

    refused = AccessDeniedException(
        {
            "Error": {"Code": "AccessDeniedException", "Message": f"denied near {KEY_SHAPE}"},
            "ResponseMetadata": {"HTTPStatusCode": 403},
        },
        "Converse",
    )
    result = asyncio.run(check_brain(BedrockBrain(refused)))
    assert (result.passed, result.error, result.status) == (False, "AccessDeniedException", 403)
    text = check.alert_note(result, T0, 2).text
    assert "The error is AccessDeniedException, HTTP 403." in text and text.count(LOG_ADVICE) == 1
    assert KEY_ADVICE not in text and KEY_SHAPE not in text


@pytest.mark.parametrize(
    ("provider", "error", "status", "advice"),
    [
        (
            "anthropic",
            "BadRequestError",
            400,
            (
                "What to do: check the Anthropic account's spend limits in the Claude Console (a reached limit "
                'answers 400), then run "make brain-check" on the Mac.'
            ),
        ),
        (
            "anthropic",
            "APIStatusError",
            402,
            (
                "What to do: check the Anthropic account's billing and payment details in the Claude Console, then "
                'run "make brain-check" on the Mac.'
            ),
        ),
        (
            "anthropic",
            "NotFoundError",
            404,
            "What to do: the model id was not found; set a current model id and deploy a new image.",
        ),
        ("anthropic", "TypeError", None, KEY_ADVICE),  # the SDK's error when it finds no key at all
        ("anthropic", "RateLimitError", 429, LOG_ADVICE),
        ("bedrock", "ValidationException", 400, LOG_ADVICE),
        ("bedrock", "TypeError", None, LOG_ADVICE),
    ],
)
def test_each_error_with_a_cure_of_its_own_names_it_and_any_other_names_the_log(
    provider: str, error: str, status: int | None, advice: str
) -> None:
    result = CheckResult(False, provider, "m", 12, error, status)
    assert check.advice_words(result) == advice
    assert check.alert_note(result, T0, 2).text.count(advice) == 1


def test_a_brain_that_raises_a_base_exception_fails_at_once_by_its_class_and_prints_nothing(
    capsys: pytest.CaptureFixture[str],
) -> None:
    class Halt(BaseException):
        pass

    class HaltingBrain:
        name = "anthropic"
        model = "claude-haiku-5-5"

        def reply(self, system, messages, max_tokens=200, tools=()):  # the Brain protocol's signature
            raise Halt(f"stopped near {KEY_SHAPE}")

    started = time.perf_counter()
    result = asyncio.run(check_brain(HaltingBrain(), timeout=5.0))
    assert (result.passed, result.error, result.status) == (False, "Halt", None)
    assert time.perf_counter() - started < 2  # settled when it raised, not at the timeout
    out, err = capsys.readouterr()
    assert KEY_SHAPE not in out + err and "Traceback" not in err


def test_the_module_runs_one_check_prints_its_words_and_exits_by_the_result(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("BRAIN_PROVIDER", "anthropic")
    monkeypatch.delenv("BRAIN_CHECK_MINUTES", raising=False)
    # The module builds the check's bounded brain; the stand-in replaces the provider beneath it.
    monkeypatch.setattr(check, "make_check_brain", lambda settings: FakeBrain(ok_reply()))
    assert check.main() == 0
    assert capsys.readouterr().out.startswith("brain check passed anthropic claude-haiku-5-5 ")
    monkeypatch.setattr(check, "make_check_brain", lambda settings: FakeBrain(auth_error(f"bad {KEY_SHAPE}")))
    assert check.main() == 1
    out = capsys.readouterr().out
    assert out == "brain check failed anthropic claude-haiku-5-5 AuthenticationError, HTTP 401, 1 in a row\n"

    def unbuildable(settings: Settings) -> FakeBrain:
        raise anthropic.AnthropicError(f"no client near {KEY_SHAPE}")

    # A brain that cannot be built is named by the settings' provider and model, never "unknown".
    monkeypatch.setattr(check, "make_check_brain", unbuildable)
    assert check.main() == 1
    assert (
        capsys.readouterr().out
        == "brain check failed anthropic claude-haiku-5-5 AnthropicError, 1 in a row\n"
    )
    # Settings that do not load are no check at all, so brain-key never blames the key for them: 2.
    monkeypatch.setenv("BRAIN_CHECK_MINUTES", "soon")
    assert check.main() == 2
    assert capsys.readouterr().out == "brain check not run: the settings did not load\n"


def test_python_dash_m_runs_the_module_once_with_no_runpy_warning() -> None:
    done = subprocess.run(
        [sys.executable, "-m", "candidate_line.brain.check"],
        check=False,  # the exit status is what the test reads
        cwd=ROOT,
        env={"BRAIN_PROVIDER": "echo", "PATH": "/usr/bin:/bin", "STATE_PATH": ":memory:"},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 2
    assert done.stdout == "brain check not run: the echo brain has no model to check\n"
    assert "RuntimeWarning" not in done.stderr
