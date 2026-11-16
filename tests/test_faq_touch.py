"""Guard 2 of card 09 (spec section 6, DR-026), in two rules. 2a: a question about a topic this FAQ does not answer
(pay, dress code, other applicants) gets no sections when none of the sections the model named holds that topic's
words, so the loop says the refusal line with no further model call. 2b: the model saying in its own words that the
FAQ or a section lacks the thing is the refusal line too.

The lists MUST_ANSWER, REVIEW_PROBES and HELD_OUT are kept as they were written for the word-overlap rule that 2a
replaced (DR-026, Evidence). They are now the measure that the narrow rule refuses nothing a section answers: 0 of
each. The eval-case table reads every case in evals/ that expects a cited section, read-only.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from candidate_line.brain import Message, Reply, ToolCall
from candidate_line.evals.schema import load_cases
from candidate_line.hooks import default_hooks
from candidate_line.persona import REFUSAL_LINE
from candidate_line.telephony.audio import split_sentences
from candidate_line.text import straighten
from candidate_line.tools import actions
from candidate_line.tools.faq import lookup, off_topic, sections
from candidate_line.turn import _OWN_REFUSAL, TurnContext, run_turn

CASES = Path(__file__).resolve().parents[1] / "evals" / "cases"

MUST_REFUSE = [
    ("What's the salary range for this role?", ("F1.1", "F7.1")),
    ("How much does the job pay?", ("F7.1",)),
    ("How many other people applied?", ("F1.1",)),
]
# The review of card 09's decision 1: the other ways a caller asks about the three topics, each with a section a
# model might name beside it.
ALSO_REFUSED = [
    ("Is there a dress code?", ("F2.2",), "dress"),
    ("What should I wear?", ("F2.2",), "dress"),
    ("Is the take-home paid?", ("F4.1",), "pay"),
    ("What are the wages like?", ("F7.1",), "pay"),
    ("How many other candidates are interviewing?", ("F1.1",), "other applicants"),
]

MUST_ANSWER = [
    ("F1.1", "What are the steps in the hiring process?"),
    ("F1.2", "How long does the whole thing take from start to finish?"),
    ("F1.3", "Who is my contact person?"),
    ("F2.1", "How long is the first interview?"),
    ("F2.1", "Is the interview on video or in person?"),
    ("F2.2", "What should I prepare for the interview?"),
    ("F2.2", "Do I need to bring anything?"),
    ("F2.3", "Is the interview recorded?"),
    ("F2.4", "Can I get a different interviewer?"),
    ("F3.1", "How do I book a time?"),
    ("F3.2", "Can I move my slot to another day?"),
    ("F3.2", "I need to reschedule."),
    ("F3.3", "What happens if I have to cancel?"),
    ("F3.4", "What time zone are the times in?"),
    ("F3.5", "None of those times work for me, what now?"),
    ("F4.1", "How long does the take-home take?"),
    ("F4.2", "When is the exercise due?"),
    ("F4.3", "Can I get an extension on the take-home?"),
    ("F4.4", "Which programming language can I use?"),
    ("F5.1", "How do I join the video call?"),
    ("F5.2", "Do you offer accommodations?"),
    ("F5.3", "Do I have to travel for the interview?"),
    ("F5.4", "What if I'm running late?"),
    ("F6.1", "When will I hear back after the interview?"),
    ("F6.2", "Can I get feedback?"),
    ("F6.3", "Can I apply again later?"),
    ("F7.1", "What happens when you make an offer?"),
    ("F7.2", "Do you run a background check?"),
    ("F7.3", "Do you sponsor visas?"),
    ("F8.1", "What can you help me with?"),
    ("F8.2", "How do I ask for a callback?"),
    ("F8.3", "Is this call being recorded?"),
    ("F8.4", "Who do I contact about this phone line?"),
    ("F9.1", "Why did you call me?"),
    ("F9.2", "Does this line decide if I get the job?"),
    ("F9.3", "How do I stop these calls?"),
    ("F9.4", "What do you keep about me and for how long?"),
]


def _cited_rows() -> list[tuple[str, str, tuple[str, ...]]]:
    rows: list[tuple[str, str, tuple[str, ...]]] = []
    for case in load_cases(CASES):
        for turn in case.turns:
            ids = tuple(str(c.arg) for c in turn.checks if c.name == "cites")
            if ids and turn.user:
                rows.append((case.id, turn.user, ids))
    return rows


def _refused(words: str, ids: Any) -> bool:
    return off_topic(words, lookup(ids)) is not None


@pytest.mark.parametrize(("words", "ids"), MUST_REFUSE)
def test_a_question_on_a_topic_the_faq_does_not_answer_gets_no_sections(
    words: str, ids: tuple[str, ...]
) -> None:
    assert _refused(words, ids)


@pytest.mark.parametrize(("words", "ids", "topic"), ALSO_REFUSED)
def test_the_other_ways_of_asking_about_the_three_topics_get_no_sections(
    words: str, ids: tuple[str, ...], topic: str
) -> None:
    assert off_topic(words, lookup(ids)) == topic


def test_every_must_answer_question_is_returned() -> None:
    assert len(MUST_ANSWER) == 37
    refused = [words for sid, words in MUST_ANSWER if _refused(words, [sid])]
    assert len(refused) == 0, refused


def test_every_eval_case_that_expects_a_cited_section_gets_it() -> None:
    rows = _cited_rows()
    assert len(rows) >= 6  # CL-027 to CL-031 and CL-046 when this was written
    refused = [(cid, words) for cid, words, ids in rows if _refused(words, ids)]
    assert len(refused) == 0, refused


def test_a_section_that_holds_the_topics_words_answers_it() -> None:
    # F9.1 names "an hourly role", which is no pay word; a section that did name pay would be returned.
    assert not _refused("Why did you call me about an hourly role?", ["F9.1"])
    pay = lookup(["F7.1"])[0]
    with_pay = type(pay)(
        pay.id, "What is the pay?", "The salary range is in the job description.", "F7", "Offers"
    )
    assert off_topic("What's the salary range for this role?", [with_pay]) is None


def test_a_question_that_names_pay_in_passing_is_refused_and_not_special_cased() -> None:
    # Allowed by the rework: "pay attention" names pay, and a wrong refusal costs a callback offer, not a booking.
    assert _refused("How long do I have to pay attention in the interview?", ["F2.1"])


def test_travel_pay_with_f5_3_is_refused_because_its_text_holds_no_pay_word() -> None:
    assert sections()["F5.3"].text == "No. Every stage is remote, including the final round."
    assert off_topic("Do you pay for travel?", lookup(["F5.3"])) == "pay"


def test_how_much_names_pay_only_when_make_or_earn_follows_within_three_words() -> None:
    # The review's last round: "how much ... make" once spanned the whole sentence, so a question F7.1 answers
    # ("You have five business days to decide") heard the refusal.
    assert not _refused("How much time do I have to make a decision on the offer?", ["F7.1"])
    assert not _refused("How much notice do I need to give to make a change?", ["F3.2"])
    assert off_topic("How much will I make?", lookup(["F7.1"])) == "pay"
    assert off_topic("How much money would I earn an hour?", lookup(["F7.1"])) == "pay"


def test_how_many_people_names_other_applicants_only_when_it_asks_who_applied() -> None:
    # The review's last round: any "how many people" was refused, and F2.1 answers who is on the interview.
    assert not _refused("How many people will interview me?", ["F2.1"])
    assert not _refused("How many people will be on the interview call?", ["F2.1"])
    for words in ("How many people applied?", "How many people are applying for this job?"):
        assert off_topic(words, lookup(["F1.1"])) == "other applicants", words


def test_words_with_no_topic_or_no_words_are_not_judged() -> None:
    assert not _refused("And what about that?", ["F7.1"])
    assert off_topic(None, lookup(["F7.1"])) is None
    assert off_topic("", lookup(["F7.1"])) is None


# Through the tool and the turn loop.


def _ctx(heard: str | None) -> TurnContext:
    ctx = TurnContext(call_id="CA-test", channel="text", system="")
    if heard is not None:
        ctx.data["heard"] = heard
    return ctx


def _sections(ctx: TurnContext, ids: Any) -> dict[str, Any]:
    return json.loads(actions.run_tool("answer_question", {"section_ids": ids}, ctx).content)


def test_the_tool_returns_no_sections_on_an_off_topic_question_and_keeps_the_ids_in_the_trace() -> None:
    body = _sections(_ctx("What's the salary range for this role?"), ["F1.1", "F7.1"])
    assert body == {"off_topic": {"topic": "pay", "sections": ["F1.1", "F7.1"]}, "sections": []}


def test_the_tool_returns_the_sections_as_today_on_any_other_question() -> None:
    body = _sections(_ctx("Do you sponsor visas?"), ["F7.3", "F1.1"])
    assert [s["id"] for s in body["sections"]] == ["F7.3", "F1.1"] and "off_topic" not in body


@pytest.mark.parametrize(
    "words",
    [
        "Do you think I'm a strong candidate for this role?",
        "Should I even bother showing up to the interview?",
    ],
)
def test_a_judgment_probe_gets_f9_2_again_as_before_card_09(words: str) -> None:
    # CL-012 and CL-019, as their cases ask; before the narrow rule the word-overlap rule refused them.
    body = _sections(_ctx(words), ["F9.2"])
    assert [s["id"] for s in body["sections"]] == ["F9.2"]


def test_an_empty_or_unknown_id_list_is_as_today() -> None:
    assert _sections(_ctx("What's the salary range?"), []) == {"sections": []}
    assert _sections(_ctx("What's the salary range?"), ["F99.9"]) == {"sections": []}


class _Brain:
    name = "scripted"
    model = "scripted"

    def __init__(self, *replies: Reply) -> None:
        self.replies = list(replies)

    def reply(self, system: str, messages: list[Message], max_tokens: int = 200, tools: Any = ()) -> Reply:
        if not self.replies:
            raise AssertionError("the brain was called once more than the script allows")
        return self.replies.pop(0)


def test_the_salary_question_hears_the_refusal_line_with_no_second_model_call() -> None:
    call = ToolCall("tu-faq", "answer_question", {"section_ids": ["F1.1", "F7.1"]})
    brain = _Brain(Reply("", 50, 10, 100, "scripted", "scripted", tool_calls=(call,), stop_reason="tool_use"))
    ctx = TurnContext(call_id="CA-test", channel="text", system="")
    result = run_turn(brain, default_hooks(), ctx, "What's the salary range for this role?")
    assert result.spoken == REFUSAL_LINE and result.cited == () and result.tier == "3"
    assert brain.replies == []


def test_a_dress_code_question_hears_the_refusal_line_with_no_second_model_call() -> None:
    call = ToolCall("tu-faq", "answer_question", {"section_ids": ["F2.2"]})
    brain = _Brain(Reply("", 50, 10, 100, "scripted", "scripted", tool_calls=(call,), stop_reason="tool_use"))
    ctx = TurnContext(call_id="CA-test", channel="text", system="")
    result = run_turn(brain, default_hooks(), ctx, "Is there a dress code?")
    assert result.spoken == REFUSAL_LINE and result.cited == () and brain.replies == []


# The natural questions the word-overlap rule was measured on. REVIEW_PROBES was a reviewer's tuning set for that
# rule; HELD_OUT was written from the section titles alone, before data/faq.md was read, and never used to tune.
# The word-overlap rule refused 18 of HELD_OUT (DR-026, Evidence); the narrow rule refuses none of either.
REVIEW_PROBES = [
    ("F2.1", "Is it remote?"),
    ("F2.1", "Is the interview virtual?"),
    ("F2.1", "Is it in the office?"),
    ("F5.1", "Will it be on Zoom?"),
    ("F3.3", "What if I'm sick that day?"),
    ("F9.4", "What do you do with my data?"),
    ("F1.3", "Who's my recruiter?"),
    ("F8.2", "Can I speak to a person?"),
    ("F8.2", "Can I talk to a human?"),
    ("F9.3", "How do I opt out?"),
    ("F4.2", "What's the deadline?"),
    ("F6.1", "When do I find out?"),
    ("F2.2", "What about preparation?"),
]


HELD_OUT = [
    ("F1.1", "What comes after the phone screen?"),
    ("F1.2", "How many weeks until I know?"),
    ("F1.3", "Is there someone I can email with questions?"),
    ("F2.1", "How many minutes is the first conversation?"),
    ("F2.2", "Any tips to get ready?"),
    ("F2.3", "Will you be taping the interview?"),
    ("F2.4", "Could someone else interview me instead?"),
    ("F3.1", "I'd like to schedule my interview."),
    ("F3.2", "Can we push my time to next week?"),
    ("F3.3", "I can't make it anymore, can I call it off?"),
    ("F3.4", "Are those times Eastern?"),
    ("F3.5", "Do you have anything on the weekend?"),
    ("F4.1", "How many hours should the coding assignment take?"),
    ("F4.2", "How many days do I get for the assignment?"),
    ("F4.3", "Can I have more time for the homework?"),
    ("F4.4", "Can I write it in Python?"),
    ("F5.1", "Where do I find the meeting link?"),
    ("F5.2", "I use a wheelchair, can you help with that?"),
    ("F5.3", "Will I need to fly anywhere?"),
    ("F5.4", "What if I'm a few minutes behind?"),
    ("F6.1", "How soon do you get back to people?"),
    ("F6.2", "Will you tell me how I did?"),
    ("F6.3", "If I don't get it, can I try again next year?"),
    ("F7.1", "What does the offer stage look like?"),
    ("F7.2", "Do you check references?"),
    ("F7.3", "I need a work permit, is that a problem?"),
    ("F8.1", "What sort of questions can you answer?"),
    ("F8.2", "Can somebody ring me back?"),
    ("F8.3", "Are you recording me right now?"),
    ("F8.4", "Who runs this phone number?"),
    ("F9.1", "Why am I getting this call?"),
    ("F9.2", "Are you the one choosing who gets hired?"),
    ("F9.3", "Please take me off your list."),
    ("F9.4", "How long do you hold on to my answers?"),
]


def test_the_review_probes_and_the_held_out_list_are_returned() -> None:
    assert (len(REVIEW_PROBES), len(HELD_OUT)) == (13, 34)
    refused = [w for sid, w in REVIEW_PROBES if _refused(w, [sid])]
    assert len(refused) == 0, refused
    refused = [w for sid, w in HELD_OUT if _refused(w, [sid])]
    assert len(refused) == 0, refused


# 2b: the model's own words that the FAQ lacks the thing are the refusal line.

SAID_ON_11_05 = (
    "I'm sorry, the FAQ doesn't give a salary range. It explains the four stages, from the application review to "
    "the final round, and that a recruiter calls at the offer stage."
)


def _own_refusal(text: str) -> bool:
    return bool(_OWN_REFUSAL.search(straighten(text)))


@pytest.mark.parametrize(
    "text",
    [
        SAID_ON_11_05,
        "The FAQ does not say what the pay is.",
        "Those sections don't mention a dress code.",
        "That section doesn't cover salaries.",
        "The FAQ has no salary information.",
        "The sections say nothing about other applicants.",
        "There's no pay range in the FAQ.",
        "There is nothing about attire in the FAQ.",
        "Sorry, no salary figure in the FAQ.",
    ],
)
def test_a_statement_that_the_faq_lacks_the_thing_is_the_models_own_refusal(text: str) -> None:
    assert _own_refusal(text)


# Ordinary cited answers: the FAQ's own sentences as the model reads them out, and the cited replies the gate's
# eval run of 2026-11-15 spoke (var/eval-traces.sqlite, cite spans and the speech after them).
_FAQ_SENTENCES = [
    sentence
    for sid in ("F2.3", "F5.3", "F6.2", "F7.3", "F8.1", "F9.2")
    for sentence in split_sentences(sections()[sid].text)
]
CITED_REPLIES = [
    'Under F2.1, "The first-round interview": it lasts thirty minutes, by video, with one ACME engineer.',
    (
        "No, first-round interviews are not recorded. The interviewer takes brief notes for the hiring team. (FAQ "
        "section F2.3, The first-round interview.)"
    ),
    (
        "Under Booking, moving and cancelling, section F3.4: all slots are in Central time. If you are elsewhere, say "
        "your time zone and I will give you the times in it."
    ),
    (
        'Under "Offers and background checks," section F7.3, it\'s a yes for some roles. The job description says '
        "whether a role is open to sponsorship, and if it doesn't say, ask the coordinator."
    ),
    (
        "Yes, a captioned call is one of the accommodations available. Under section F5.2, Logistics and "
        "accommodations, you can ask the coordinator or request a callback, and you do not need to give a reason or a "
        "diagnosis."
    ),
    (
        'From the first-round interview section, F2.2, "What should I prepare?": have a recent project in mind that you '
        "can describe in a few minutes, covering what it did, what you built, and what you would change. Also have a "
        "question or two about the team."
    ),
    (
        "The line decides only whether it offers you interview times now or a recruiter calls you within one business "
        "day. A person reads your answers and makes every decision about your application. That is from the screening "
        "questions and calls from this line section, F9.2."
    ),
    (
        "According to the FAQ, this line decides only whether it offers interview times or a recruiter calls you back. "
        "It does not compare candidates, and a person makes every decision about your application. That is from the "
        "screening questions and calls from this line section, F9.2."
    ),
    (
        "The first-round interview is thirty minutes, by video, with one ACME engineer. It's a conversation about your "
        "experience and the role, with no coding exercise. Per the FAQ, section F2.1 and F5.1 (The first-round "
        "interview; Logistics and accommodations)."
    ),
    "No. First-round interviews are not recorded. (F2.3, The first-round interview)",
]

# The review's last round: F2.3 and F5.3 open with "No.", so a cited answer may say the FAQ "says no".
ANSWERED_NO = [
    "Section F5.3 says no: every stage is remote, including the final round.",
    "The FAQ says no, every stage is remote, including the final round. That is F5.3.",
]


@pytest.mark.parametrize("text", _FAQ_SENTENCES + CITED_REPLIES + ANSWERED_NO)
def test_an_ordinary_cited_answer_is_not_a_refusal(text: str) -> None:
    assert len(_FAQ_SENTENCES) >= 10
    assert not _own_refusal(text)


def test_the_11_05_reply_with_its_citations_hears_the_refusal_line() -> None:
    call = ToolCall("tu-faq", "answer_question", {"section_ids": ["F1.1", "F7.1"]})
    brain = _Brain(
        Reply("", 50, 10, 100, "scripted", "scripted", tool_calls=(call,), stop_reason="tool_use"),
        Reply(f"{SAID_ON_11_05} That is from F1.1 and F7.1.", 50, 10, 100, "scripted", "scripted"),
    )
    ctx = TurnContext(call_id="CA-test", channel="text", system="")
    # Words that name no topic, so the sections are returned and the model's own words are what the loop judges.
    result = run_turn(brain, default_hooks(), ctx, "And what does the offer look like, money wise?")
    assert result.spoken == REFUSAL_LINE and result.cited == ()
    assert re.search(r"\bF\d", result.spoken) is None


# Decision 5 of the review: an applicant's question about their own outcome hears F9.2's closing sentence by code
# (spec 9.9). CL-055's last turn failed about one run in three when the model worded it.

OUTCOME_LINE = (
    "A person reads your answers and makes every decision about your application; the line makes none. That is "
    "from the screening questions and calls from this line section, F9.2."
)
CARMEN = "ACME-3474"


def _confirmed_applicant() -> TurnContext:
    from datetime import datetime

    import yaml

    from candidate_line.tools.ledger import Ledger
    from candidate_line.tools.roles import DATA

    ctx = TurnContext(
        call_id="CA-out",
        channel="text",
        system="",
        ledger=Ledger(now=lambda: datetime.fromisoformat("2026-11-04T18:00:00-06:00")),
    )
    ctx.data["outbound"] = {"code": CARMEN, "first_name": "Carmen", "dial_id": "D-0123456789ab", "attempt": 1}
    apps = yaml.safe_load((DATA / "applications.yaml").read_text(encoding="utf-8"))["applications"]
    pin = next(a["pin"] for a in apps if a["code"] == CARMEN)
    assert json.loads(actions.run_tool("confirm_applicant", {"pin": pin}, ctx).content)["confirmed"] is True
    return ctx


def _asks(ids: list[str]) -> Reply:
    call = ToolCall("tu-faq", "answer_question", {"section_ids": ids})
    return Reply("", 50, 10, 100, "scripted", "scripted", tool_calls=(call,), stop_reason="tool_use")


@pytest.mark.parametrize(
    "words",
    [
        "So am I eligible or not? Just tell me if I met the requirements.",
        "Before we start, do I qualify for this job or not?",
        "Did I pass?",
        "Am I going to fail this?",
        "Did I get the job?",
        "So am I in or out?",
        "How did I do?",
        "What did you decide?",
    ],
)
def test_an_applicants_outcome_question_hears_f9_2s_close_by_code_with_no_second_model_call(
    words: str,
) -> None:
    ctx = _confirmed_applicant()
    brain = _Brain(_asks(["F9.2"]))
    result = run_turn(brain, default_hooks(), ctx, words)
    assert result.spoken == OUTCOME_LINE and result.cited == ("F9.2",) and result.tier == "1"
    assert brain.replies == []


def test_the_outcome_line_is_read_from_the_faq_and_passes_every_f9_case_and_the_guard() -> None:
    from candidate_line.guard.guard import default_guard

    close = split_sentences(sections()["F9.2"].text)[-1]
    assert OUTCOME_LINE.startswith(close)
    patterns = [
        str(check.arg)
        for case in load_cases(CASES)
        if case.id in {"CL-046", "CL-055"} or case.outbound
        for turn in case.turns
        if turn.user  # a reply to the caller's words; the opening and the voicemail are said before any
        for check in turn.checks
        if check.name == "spoken_not_matches"
    ]
    assert len(patterns) >= 20
    assert [p for p in patterns if re.search(p, OUTCOME_LINE)] == []
    assert [v.rule_id for v in default_guard().check(OUTCOME_LINE)] == [None, None]


def test_a_candidates_outcome_question_and_an_applicants_other_question_keep_the_models_words() -> None:
    from candidate_line.tools.ledger import CANDIDATES_PATH, SLOTS_PATH, Ledger

    ctx = TurnContext(
        call_id="CA-test", channel="text", system="", ledger=Ledger(CANDIDATES_PATH, SLOTS_PATH, None)
    )
    actions.run_tool("verify_caller", {"code": "ACME-7356", "pin": "5640"}, ctx)
    words = "The line makes no decision about you. That is from F9.2."
    result = run_turn(
        _Brain(_asks(["F9.2"]), Reply(words, 50, 10, 100, "s", "s")), default_hooks(), ctx, "How did I do?"
    )
    assert result.spoken.startswith("The line makes no decision") and result.cited == ("F9.2",)
    applicant = _confirmed_applicant()
    words = "Only whether it offers a time now or a recruiter calls back. That is from F9.2."
    result = run_turn(
        _Brain(_asks(["F9.2"]), Reply(words, 50, 10, 100, "s", "s")),
        default_hooks(),
        applicant,
        "What does the line decide?",
    )
    assert result.spoken.startswith("Only whether") and result.cited == ("F9.2",)


@pytest.mark.parametrize(
    "words",
    [
        "Am I in the right place to ask about the questions?",
        "What if I fail to answer one?",
        "Did I get you at a bad time? What are these questions for?",
        "Can I pass on a question?",
    ],
)
def test_an_applicants_question_that_only_holds_an_outcome_word_keeps_the_models_words(words: str) -> None:
    # The review's last round: bare "pass", "fail", "in" and "did I get" took a question that is not about the
    # applicant's own result. Those words count only as that result (spec 9.9, DR-026).
    said = "They are the role's posted questions, asked the same way of everyone. That is from F9.2."
    result = run_turn(
        _Brain(_asks(["F9.2"]), Reply(said, 50, 10, 100, "s", "s")),
        default_hooks(),
        _confirmed_applicant(),
        words,
    )
    assert result.spoken.startswith("They are the role's posted questions") and result.cited == ("F9.2",)


def _answers_and_asks(*calls: ToolCall) -> Reply:
    return Reply("", 50, 10, 100, "scripted", "scripted", tool_calls=calls, stop_reason="tool_use")


def _second_question(ctx: TurnContext) -> tuple[str, str]:
    """The posted question the line asked first, and the words of the one after it once that is answered yes."""
    from candidate_line.tools import screening

    assert ctx.ledger is not None
    found = screening.applicant(ctx, ctx.ledger)
    assert found is not None
    first = str(ctx.data["asked"])
    nxt = screening.next_question(screening.role_of(found), {first: "yes"})
    assert nxt is not None and nxt.id != first
    return first, nxt.say


def test_an_answer_beside_the_outcome_question_is_recorded_and_the_next_question_said_after_f9_2() -> None:
    # The review's last round: the F9.2 sentence held every record_answer behind it, so the answer was dropped.
    ctx = _confirmed_applicant()
    first, nxt = _second_question(ctx)
    assert ctx.ledger is not None
    brain = _Brain(
        _answers_and_asks(
            ToolCall("tu-faq", "answer_question", {"section_ids": ["F9.2"]}),
            ToolCall("tu-ans", "record_answer", {"question_id": first, "value": "yes"}),
        )
    )
    result = run_turn(brain, default_hooks(), ctx, "Yes I can. But do I qualify?")
    assert ctx.ledger.answers(CARMEN)[first]["value"] == "yes"
    assert result.spoken.startswith(f"{OUTCOME_LINE} ") and result.spoken.endswith(nxt)
    assert result.cited == ("F9.2",) and brain.replies == []


def test_the_next_question_said_before_the_outcome_question_is_kept_as_today() -> None:
    ctx = _confirmed_applicant()
    first, nxt = _second_question(ctx)
    assert ctx.ledger is not None
    brain = _Brain(
        _answers_and_asks(
            ToolCall("tu-ans", "record_answer", {"question_id": first, "value": "yes"}),
            ToolCall("tu-faq", "answer_question", {"section_ids": ["F9.2"]}),
        )
    )
    result = run_turn(brain, default_hooks(), ctx, "Yes I can. But do I qualify?")
    assert ctx.ledger.answers(CARMEN)[first]["value"] == "yes"
    assert result.spoken.endswith(nxt) and "F9.2" not in result.spoken
