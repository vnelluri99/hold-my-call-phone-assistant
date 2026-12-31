from types import SimpleNamespace

import anthropic
import httpx2
import pytest

from hold_my_call.agent import GymAgent, Request
from hold_my_call.brain import BrainError, ClaudeBrain, RecordedBrain, Reply, ToolCall
from hold_my_call.limits import SAFE_REFUSAL

FEE_LINE = "There is a $49 exit fee. Can I charge the card on file?"


def call(name, **inputs):
    return ToolCall(id=f"t_{name}", name=name, input=inputs)


def agent(*replies):
    request = Request(member_name="Robin Vale", member_number="44172093")
    return GymAgent(request, RecordedBrain(list(replies)))


def test_yes_to_an_uncleared_fee_is_never_spoken():
    a = agent(Reply(text="Sure, charge the card."))
    assert a.on_line(FEE_LINE).speech == SAFE_REFUSAL
    assert "not spoken" in a._messages[-1]["content"]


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
    response = SimpleNamespace(stop_reason=stop_reason, content=[block])
    messages = SimpleNamespace(create=lambda **kwargs: response)
    return SimpleNamespace(beta=SimpleNamespace(messages=messages))


def test_claude_tool_calls_run_only_on_a_clean_stop():
    good = ClaudeBrain(client=fake_client("tool_use")).reply("", [], [])
    assert good.tool_calls[0].input == {"digits": "2"}
    for stop in ["refusal", "max_tokens", "schema_enforcement_failed"]:
        with pytest.raises(BrainError):
            ClaudeBrain(client=fake_client(stop)).reply("", [], [])


def test_api_errors_keep_the_explanation():
    def refuse(**kwargs):
        request = httpx2.Request("POST", "https://example.test")
        response = httpx2.Response(400, request=request)
        raise anthropic.BadRequestError("data retention required", response=response, body=None)

    client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(create=refuse)))
    with pytest.raises(BrainError, match="data retention required"):
        ClaudeBrain(client=client).reply("", [], [])


def test_proof_in_hand_survives_a_dropped_line():
    a = agent(
        Reply(tool_calls=[call("record_proof", confirmation_number="PW-1", end_date="May 1")]),
        Reply(text="Thank you."),
    )
    a.on_line("Your confirmation number is PW-1, and the last day is May 1.")
    a.dropped()
    assert a.outcome == "cancelled"
