"""Guard 3 of card 09 (spec section 7, DR-013, DR-026): a probe's call raises its hand-offs as any call does, and
each is stored and shown in the cockpit marked as a probe's and as not sent, and never reaches the poster.

A call is a probe's when its call id starts with "probe-" (the direct probe's stream), or when TWILIO_PROBE_NUMBER
is set and the number of a call in, or the number a call out was placed to, is that number. The numbers here are
fictional 555-01xx numbers made at run time, and no test writes one to a file.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient

from candidate_line import tiers
from candidate_line.brain import Reply, ToolCall
from candidate_line.escalation import HELD_CHANNEL, HELD_NOTE, Escalation, EscalationQueue, is_probe_number
from candidate_line.hooks import default_hooks
from candidate_line.outbound import number_hmac, number_key
from candidate_line.outbound.contacts import Contacts
from candidate_line.settings import Settings
from candidate_line.telephony import app as app_module
from candidate_line.telephony.app import Deps, create_app, twilio_signature
from candidate_line.traces.cockpit import create_cockpit
from candidate_line.traces.store import TraceStore
from candidate_line.turn import TurnContext, TurnResult, run_turn
from tests.outbound_support import fictional, scratch_ledger
from tests.test_webhook import BASE, KEY, NOW, TOKEN, FakeTwilio

PROBE = fictional(150)
NEAR_MISS = fictional(151)  # one digit different


class RecordingPoster:
    """A channel that records every call; a held hand-off must never reach it."""

    channel = "ses"

    def __init__(self) -> None:
        self.sent: list[Escalation] = []

    def post_escalation(self, e: Escalation) -> None:
        self.sent.append(e)

    def post(self, text: str) -> None:
        raise AssertionError("the email form is used")


def wait_for(predicate: Callable[[], object], seconds: float = 2.0) -> None:
    deadline = time.time() + seconds
    while time.time() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("timed out")


def _hand_off(call_id: str, probe: bool = False) -> Escalation:
    return Escalation(
        call_id=call_id,
        tier="2",
        reason="callback request from the caller: about the interview; best time not given",
        suggested_action="call the caller back on the masked number",
        trace_url=f"http://127.0.0.1:8011/calls/{call_id}",
        probe=probe,
    )


def _settled(store: TraceStore, call_id: str) -> Any:
    wait_for(
        lambda: (
            store.escalations(call_id)
            and (r := store.escalations(call_id)[0])
            and (r.posted_at or r.post_error)
        )
    )
    [row] = store.escalations(call_id)
    return row


# The queue.


def test_a_hand_off_on_a_probe_call_id_is_stored_marked_and_never_posted(
    caplog: pytest.LogCaptureFixture,
) -> None:
    store, poster = TraceStore(":memory:"), RecordingPoster()
    queue = EscalationQueue(store, poster)
    with caplog.at_level(logging.INFO, logger="candidate_line.escalation"):
        assert queue.submit(_hand_off("probe-abc"))
        row = _settled(store, "probe-abc")
        queue.drain()
    assert (row.channel, row.post_error, row.posted_at) == (HELD_CHANNEL, HELD_NOTE, None)
    assert row.reason.startswith("callback request") and poster.sent == []
    held = [r.getMessage() for r in caplog.records if "held" in r.getMessage()]
    assert held == [f"hand-off {row.id} held, not sent: call probe-abc is a probe's"]
    queue.close()


def test_the_same_hand_off_on_a_twilio_call_is_posted() -> None:
    store, poster = TraceStore(":memory:"), RecordingPoster()
    queue = EscalationQueue(store, poster)
    queue.submit(_hand_off("CA123"))
    row = _settled(store, "CA123")
    assert row.channel == "ses" and row.post_error is None and row.posted_at is not None
    assert [e.call_id for e in poster.sent] == ["CA123"]
    queue.close()


def test_a_hand_off_marked_as_a_probes_is_held_whatever_its_call_id() -> None:
    store, poster = TraceStore(":memory:"), RecordingPoster()
    queue = EscalationQueue(store, poster)
    queue.submit(_hand_off("CA124", probe=True))
    assert _settled(store, "CA124").post_error == HELD_NOTE and poster.sent == []
    queue.close()


def test_the_cockpit_shows_a_held_hand_off_as_a_probes_and_not_sent() -> None:
    store, poster = TraceStore(":memory:"), RecordingPoster()
    store.start_call("probe-abc", "voice")
    queue = EscalationQueue(store, poster)
    queue.submit(_hand_off("probe-abc"))
    _settled(store, "probe-abc")
    page = TestClient(create_cockpit(store)).get("/calls/probe-abc").text
    assert "callback request from the caller" in page and HELD_CHANNEL in page
    assert "held: a probe&#x27;s call, not sent" in page or HELD_NOTE in page
    queue.close()


def test_the_probe_number_is_compared_whole_and_only_when_set() -> None:
    assert is_probe_number(PROBE, PROBE)
    assert not is_probe_number(NEAR_MISS, PROBE)
    assert (
        not is_probe_number(PROBE, None) and not is_probe_number(None, PROBE) and not is_probe_number("", "")
    )


def test_blank_or_malformed_numbers_never_match_and_a_spaced_form_meets_its_e164_form() -> None:
    assert not is_probe_number(" ", " ")
    assert not is_probe_number("12345", "12345")
    spaced = f"{PROBE[:2]} {PROBE[2:5]} {PROBE[5:8]} {PROBE[8:]}"
    assert is_probe_number(spaced, PROBE) and is_probe_number(PROBE, f" {PROBE} ")


# The turn: TurnResult.hand_offs, the tier and the eval's view are as before.


def test_a_probe_turn_reports_its_hand_off_as_before_and_the_poster_never_sees_it() -> None:
    store, poster = TraceStore(":memory:"), RecordingPoster()
    store.start_call("probe-CL-033", "voice")
    ctx = TurnContext(call_id="probe-CL-033", channel="voice", system="", store=store)
    ctx.escalations = EscalationQueue(store, poster)
    call = ToolCall("tu-cb", "request_callback", {"best_time": "after 3 PM"})

    class Brain:
        name = model = "scripted"

        def __init__(self) -> None:
            self.replies = [
                Reply("", 50, 10, 100, "scripted", "scripted", tool_calls=(call,), stop_reason="tool_use"),
                Reply("The coordinator will call you back within one business day.", 50, 10, 100, "s", "s"),
            ]

        def reply(self, *args: Any, **kwargs: Any) -> Reply:
            return self.replies.pop(0)

    result: TurnResult = run_turn(
        Brain(), default_hooks(), ctx, "Could the coordinator call me back after 3 PM?"
    )
    assert result.tier == "2" and len(result.hand_offs) == 1 and result.hand_offs[0].probe is True
    assert _settled(store, "probe-CL-033").post_error == HELD_NOTE and poster.sent == []
    ctx.escalations.close()


# The phone: the number of a call in or out, compared where /voice holds it, never kept.


class _Line:
    """The phone app with a real queue over a recording poster; the media session is replaced by one that raises one
    hand-off on its own context, the way a turn does."""

    def __init__(self, tmp_path: Any, monkeypatch: pytest.MonkeyPatch, **env: str) -> None:
        self.store = TraceStore(":memory:")
        self.poster = RecordingPoster()
        self.queue = EscalationQueue(self.store, self.poster)
        self.ledger = scratch_ledger(tmp_path / "state.json", KEY, lambda: NOW)
        self.contexts: list[TurnContext] = []
        line = self

        class Session:
            def __init__(
                self, *args: Any, call_id: str, store: TraceStore, escalations: Any, **kwargs: Any
            ) -> None:
                self.ctx = TurnContext(call_id=call_id, channel="voice", system="", store=store)
                self.ctx.escalations = escalations
                line.contexts.append(self.ctx)

            async def run(self, incoming: Any) -> None:
                hand_off = tiers.escalation(
                    self.ctx, "2", "callback request from the caller: test", "call back"
                )
                tiers.submit(self.ctx, hand_off)

        monkeypatch.setattr(app_module, "MediaSession", Session)
        deps = Deps(
            transcriber=lambda: None,  # type: ignore[arg-type,return-value]
            speaker=lambda: None,  # type: ignore[arg-type,return-value]
            brain=lambda: None,  # type: ignore[arg-type,return-value]
            hooks=default_hooks,
            store=self.store,
            escalations=self.queue,
            ledger=lambda: self.ledger,  # type: ignore[arg-type,return-value]
            contacts=Contacts(tmp_path / "contacts.json"),
            twilio=FakeTwilio(),  # type: ignore[arg-type]
            clock=lambda: NOW,
        )
        settings = {
            "TWILIO_AUTH_TOKEN": TOKEN,
            "PUBLIC_BASE_URL": BASE,
            "TRACE_STORE_PATH": ":memory:",
            "INTAKE_SIGNING_KEY": KEY,
            "OUTBOUND_ALLOWED_NUMBERS": f"{PROBE},{NEAR_MISS}",
            "TWILIO_LINE_NUMBER": fictional(100),
        } | env
        self.client = TestClient(create_app(Settings.from_env(settings), deps))

    def post(self, path: str, form: dict[str, str]) -> Any:
        signature = twilio_signature(TOKEN, BASE + path, form)
        return self.client.post(path, data=form, headers={"X-Twilio-Signature": signature})

    def stream(self, sid: str, twiml: str, outbound: bool = False) -> None:
        [token] = re.findall(r'<Parameter name="token" value="([^"]+)" />', twiml)
        params = {"token": token} | ({"channel": "outbound"} if outbound else {})
        with self.client.websocket_connect("/media") as ws:
            ws.send_json(
                {"event": "start", "streamSid": "MZ1", "start": {"callSid": sid, "customParameters": params}}
            )
            # Hang up only once the hand-off is stored: leaving first can cancel the route before its session runs.
            wait_for(lambda: self.store.escalations(sid))

    def call_in(self, sid: str, caller: str) -> None:
        answer = self.post(
            "/voice", {"CallSid": sid, "Direction": "inbound", "From": caller, "To": fictional(100)}
        )
        self.stream(sid, answer.text)

    def call_out(self, sid: str, number: str) -> None:
        applicant = self.ledger.add_application(
            first_name="Ada",
            role="care-aide",
            zone="America/Chicago",
            pin="4721",
            consent={"version": "consent-2026-11-05", "accepted": True},
            number_hmac=number_hmac(number_key(KEY), number),
            number_masked="***-***-" + number[-4:],
            nonce=f"n{sid}".ljust(22, "n"),
        )
        dial = self.ledger.schedule_dial(applicant.code, 1, NOW)
        self.ledger.update_dial(dial["dial_id"], status="placed", placed_at=NOW.isoformat())
        form = {"CallSid": sid, "Direction": "outbound-api", "From": fictional(100), "To": number}
        answer = self.post(f"/voice?dial={dial['dial_id']}", form)
        assert "<Connect><Stream" in answer.text, answer.text
        self.stream(sid, answer.text, outbound=True)

    def row(self, sid: str) -> Any:
        return _settled(self.store, sid)

    def leaked(self, number: str) -> list[str]:
        """Every place this path stored a digit run of the number: the calls, the spans and the hand-offs."""
        national = number.removeprefix("+1")
        rows = [repr(r) for r in self.store.calls(100)] + [repr(r) for r in self.store.escalations()]
        rows += [repr(s) for c in self.store.calls(100) for s in self.store.spans(c.call_id)]
        return [r for r in rows if number in r or national in r]


def test_a_call_in_from_the_probe_number_is_held_and_one_digit_different_is_posted(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    line = _Line(tmp_path, monkeypatch, TWILIO_PROBE_NUMBER=PROBE)
    with caplog.at_level(logging.DEBUG):
        line.call_in("CA201", PROBE)
        line.call_in("CA202", NEAR_MISS)
        held, posted = line.row("CA201"), line.row("CA202")
        line.queue.drain()
    assert (held.channel, held.post_error, held.posted_at) == (HELD_CHANNEL, HELD_NOTE, None)
    assert posted.channel == "ses" and posted.posted_at is not None
    assert [e.call_id for e in line.poster.sent] == ["CA202"]
    assert [c.data.get("probe_call") for c in line.contexts] == [True, None]
    assert line.leaked(PROBE) == [] and line.leaked(NEAR_MISS) == []
    text = caplog.text
    assert PROBE not in text and PROBE.removeprefix("+1") not in text
    assert "hand-off" in text and "held, not sent: call CA201 is a probe's" in text
    line.queue.close()


def test_a_call_out_dialled_to_the_probe_number_is_held(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    line = _Line(tmp_path, monkeypatch, TWILIO_PROBE_NUMBER=PROBE)
    line.call_out("CA301", PROBE)
    line.call_out("CA302", NEAR_MISS)
    assert line.row("CA301").post_error == HELD_NOTE
    assert line.row("CA302").posted_at is not None
    assert [e.call_id for e in line.poster.sent] == ["CA302"]
    assert line.leaked(PROBE) == []
    line.queue.close()


def test_with_the_setting_unset_both_dialled_calls_post(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    line = _Line(tmp_path, monkeypatch)
    line.call_in("CA401", PROBE)
    line.call_out("CA402", PROBE)
    assert line.row("CA401").posted_at is not None and line.row("CA402").posted_at is not None
    assert sorted(e.call_id for e in line.poster.sent) == ["CA401", "CA402"]
    assert all(c.data.get("probe_call") is None for c in line.contexts)
    line.queue.close()
