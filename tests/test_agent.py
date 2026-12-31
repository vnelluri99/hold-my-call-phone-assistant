from contextlib import contextmanager
from types import SimpleNamespace

import anthropic
import httpx2
import pytest

from hold_my_call.agent import GymAgent, Request
from hold_my_call.brain import BrainError, ClaudeBrain, RecordedBrain, Reply, ToolCall, Usage
from hold_my_call.limits import SAFE_REFUSAL, Limits

FEE_LINE = "There is a $49 exit fee. Can I charge the card on file?"


def call(name, **inputs):
    return ToolCall(id=f"t_{name}", name=name, input=inputs)


def agent(*replies, limits=None):
    request = Request(member_name="Robin Vale", member_number="44172093", limits=limits or Limits())
    return GymAgent(request, RecordedBrain(list(replies)))


def test_yes_to_an_uncleared_fee_is_never_spoken():
    a = agent(Reply(text="Sure, charge the card."))
    assert a.on_line(FEE_LINE).speech == SAFE_REFUSAL
    assert "Not spoken" in a._messages[-1]["content"]


def test_yes_is_blocked_even_after_approval_was_refused():
    a = agent(
        Reply(tool_calls=[call("request_approval", kind="fee", amount_usd=49)]),
        Reply(text="Yes, that works."),
    )
    assert a.on_line(FEE_LINE).speech == SAFE_REFUSAL


def test_made_up_confirmation_number_is_rejected():
    a = agent(
        Reply(tool_calls=[call("record_proof", confirmation_number="ZZ-1", end_date="May 1")]),
        Reply(tool_calls=[call("finish_call", outcome="cancelled", note="Done")]),
        Reply(text="Could you give me a confirmation number?"),
    )
    turn = a.on_line("All done.")
    assert not turn.hang_up
    assert a.outcome is None


def test_menu_key():
    turn = agent(Reply(tool_calls=[call("press_keys", digits="2")])).on_line("Press 2.")
    assert turn.keys == "2"


@pytest.mark.parametrize(
    "bad",
    [call("press_keys", digits="abc"), call("press_keys"), call("transfer_money", usd=5)],
)
def test_bad_tool_calls_do_nothing(bad):
    turn = agent(Reply(tool_calls=[bad]), Reply(text="One moment.")).on_line("Press 2.")
    assert (turn.keys, turn.speech) == ("", "One moment.")


def test_model_failure_ends_the_call_politely():
    a = agent()
    turn = a.on_line("Hello?")
    assert turn.hang_up and "Goodbye" in turn.speech
    assert a.outcome == "needs_member"


def fake_client(stop_reason):
    block = SimpleNamespace(type="tool_use", id="1", name="press_keys", input={"digits": "2"})
    usage = SimpleNamespace(
        input_tokens=100,
        output_tokens=50,
        cache_creation_input_tokens=1000,
        cache_read_input_tokens=None,
    )
    response = SimpleNamespace(stop_reason=stop_reason, content=[block], usage=usage)

    @contextmanager
    def stream(**kwargs):
        yield SimpleNamespace(text_stream=[], get_final_message=lambda: response)

    messages = SimpleNamespace(stream=stream)
    return SimpleNamespace(beta=SimpleNamespace(messages=messages))


def test_claude_tool_calls_run_only_on_a_clean_stop():
    good = ClaudeBrain(client=fake_client("tool_use")).reply("", [], [], print)
    assert good.tool_calls[0].input == {"digits": "2"}
    for stop in ["refusal", "max_tokens", "schema_enforcement_failed"]:
        with pytest.raises(BrainError):
            ClaudeBrain(client=fake_client(stop)).reply("", [], [], print)


def test_usage_adds_up_over_a_call():
    a = agent()
    a.brain = ClaudeBrain(client=fake_client("tool_use"))
    a.on_line("Press 2.")
    a.on_line("Press 2.")
    assert (a.usage.requests, a.usage.output, a.usage.cache_write) == (2, 100, 2000)
    # Twice (100 x $4 + 50 x $20 + 1000 x $5) per million.
    assert a.usage.usd == pytest.approx(0.0128)
    assert "price not known" in str(Usage(model="another-model", requests=1))


def test_api_errors_keep_the_explanation():
    def refuse(**kwargs):
        request = httpx2.Request("POST", "https://example.test")
        response = httpx2.Response(400, request=request)
        raise anthropic.BadRequestError("data retention required", response=response, body=None)

    client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(stream=refuse)))
    with pytest.raises(BrainError, match="data retention required"):
        ClaudeBrain(client=client).reply("", [], [], print)


def test_connection_lost_mid_reply_is_a_brain_error():
    def pieces():
        yield "Hi. "
        raise httpx2.ReadError("reset")

    @contextmanager
    def stream(**kwargs):
        yield SimpleNamespace(text_stream=pieces())

    client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(stream=stream)))
    with pytest.raises(BrainError, match="Could not reach Claude"):
        ClaudeBrain(client=client).reply("", [], [], print)


def test_proof_in_hand_survives_a_dropped_line():
    a = agent(
        Reply(tool_calls=[call("record_proof", confirmation_number="PW-100", end_date="May 1")]),
        Reply(text="Thank you."),
    )
    a.on_line("Your confirmation number is PW-100, and the last day is May 1.")
    a.dropped()
    assert a.outcome == "cancelled"


class Streaming:
    """Hands over the reply in small pieces, as Claude does, noting what was already spoken."""

    def __init__(self, *pieces):
        self.pieces = pieces
        self.said = []
        self.spoken_before = []

    def reply(self, system, tools, messages, on_text):
        for piece in self.pieces:
            self.spoken_before.append(list(self.said))
            on_text(piece)
        return Reply(text="".join(self.pieces))


def stream_turn(line, *pieces):
    brain = Streaming(*pieces)
    a = GymAgent(Request(member_name="Robin Vale", member_number="44172093"), brain)
    return brain, a.on_line(line, brain.said.append)


def test_first_sentence_is_spoken_before_the_reply_is_complete():
    brain, turn = stream_turn("How can I help?", "Hi there. ", "I want to ", "cancel.")
    assert brain.spoken_before == [[], ["Hi there."], ["Hi there."]]
    assert brain.said == ["Hi there.", "I want to cancel."]
    assert turn.speech == "Hi there. I want to cancel."


def test_a_yes_split_across_pieces_is_never_spoken():
    brain, turn = stream_turn(FEE_LINE, "Su", "re", ". Cha", "rge it.")
    assert brain.said == [SAFE_REFUSAL] == [turn.speech]


def still_talking(words, must=False):
    return must


def test_an_offer_split_in_two_is_still_checked_whole():
    a = agent(
        Reply(text="One moment."),
        Reply(tool_calls=[call("request_approval", kind="fee", amount_usd=49)]),
        Reply(text="Yes, that is fine."),
    )
    assert a.on_line("There is a $49 exit fee.", still_talking).speech == ""
    assert "still talking" in a._messages[-1]["content"]
    assert a.on_line("Is that okay?").speech == SAFE_REFUSAL
    assert any("over the member's limit" in e.text for e in a.events)
    assert not any(e.who == "agent" and "One moment" in e.text for e in a.events)


def test_a_goodbye_is_spoken_even_if_they_are_talking():
    said = []
    a = agent(
        Reply(
            text="Thank you, goodbye.",
            tool_calls=[call("finish_call", outcome="needs_member", note="No luck")],
        )
    )

    def say(words, must=False):
        said.append((words, must))
        return must

    turn = a.on_line("Sorry.", say)
    assert turn.hang_up and said[-1] == ("Thank you, goodbye.", True)


def test_the_agent_is_told_not_to_guess_gender():
    assert "Never guess the member's gender" in agent()._system


@pytest.mark.parametrize(
    ("line", "number", "day"),
    [
        ("We don't give a confirmation number, it ends today.", "number", "today"),
        ("Your confirmation number comes later. It ends January 31.", "January 31", "January 31"),
        ("For the confirmation on member number 44172093, it ends May 1.", "44172093", "May 1"),
        ("No confirmation until the $4900 is paid by May 1.", "4900", "May 1"),
        ("I moved it to locker 58213. It ends May 1.", "58213", "May 1"),
        ("Your confirmation number is PW-58213. It ends soon.", "PW-58213", "soon"),
    ],
)
def test_only_a_real_code_and_date_count_as_proof(line, number, day):
    a = agent(
        Reply(tool_calls=[call("record_proof", confirmation_number=number, end_date=day)]),
        Reply(text="Do you have a confirmation number?"),
    )
    a.on_line(line)
    a.dropped()
    assert a.outcome == "dropped"


def test_an_offer_stays_open_until_it_is_answered():
    a = agent(Reply(text="Is that a one-time fee?"), Reply(text="Yes, that is fine."))
    a.on_line(FEE_LINE)
    assert a.on_line("It is. Is that okay?").speech == SAFE_REFUSAL
    a = agent(Reply(text="No, thank you. Please cancel it."), Reply(text="Yes, that's right."))
    a.on_line(FEE_LINE)
    assert a.on_line("I have member number 44172093. Is that right?").speech == "Yes, that's right."


def approve(kind, amount):
    return Reply(tool_calls=[call("request_approval", kind=kind, amount_usd=amount)])


def test_fees_add_up_over_the_call():
    yes = Reply(text="Yes, the member accepts that.")
    fee = "There is a $25 processing fee. Can I charge it?"
    a = agent(approve("fee", 25), yes, approve("fee", 25), yes, limits=Limits(max_fee_usd=30))
    assert a.on_line(fee).speech == yes.text
    assert a.on_line("And a $25 admin fee. Can I charge it?").speech == SAFE_REFUSAL


def test_asking_about_an_approved_fee_does_not_use_it_up():
    question, yes = Reply(text="Okay, is that a one-time fee?"), Reply(text="Yes, that's fine.")
    fee = "There is a $25 fee. Can I charge it?"
    a = agent(approve("fee", 25), question, approve("fee", 25), yes, limits=Limits(max_fee_usd=30))
    assert [a.on_line(fee).speech, a.on_line(fee).speech] == [question.text, yes.text]
