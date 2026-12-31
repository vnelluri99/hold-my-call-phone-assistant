import pytest

from hold_my_call.brain import RecordedBrain, Reply, ToolCall
from hold_my_call.intake import CannotCall, IntakeAgent, clear_yes

DETAILS = "I'm Robin Vale, number 44172093. No fees, and I don't want any offers."


def proposal(**changes):
    values = {
        "member_name": "Robin Vale",
        "member_number": "44172093",
        "max_fee_usd": 0,
        "allow_free_period": False,
        "allow_discount": False,
        "allow_pause": False,
    }
    return Reply(tool_calls=[ToolCall(id="p", name="propose_request", input={**values, **changes})])


def intake(*replies, problem=None):
    started = []

    def start(request):
        started.append(request)
        if problem:
            raise CannotCall(problem)
        return "123456"

    return IntakeAgent(RecordedBrain(list(replies)), start, "calls dot test"), started


def test_reads_back_then_starts_on_a_yes():
    agent, started = intake(proposal())
    speech = agent.on_line(DETAILS).speech
    assert "Robin Vale" in speech and "not pay any fee" in speech and "call you back" in speech
    assert started == []
    turn = agent.on_line("Yes, that's right.")
    assert turn.hang_up and "go to calls dot test and enter 123456" in turn.speech
    assert started[0].member_number == "44172093"


@pytest.mark.parametrize("answer", ["No.", "Yes, but change the number.", "What was that?"])
def test_anything_but_a_clear_yes_does_not_start(answer):
    agent, started = intake(proposal(), Reply(text="What should I change?"))
    agent.on_line(DETAILS)
    agent.on_line(answer)
    agent.on_line("Yes")  # there is no longer a request to agree to
    assert started == []


def test_yes_before_hearing_it_all_does_not_count():
    agent, started = intake(proposal(), proposal())
    agent.on_line(DETAILS)
    agent.interrupted("Let me check. I'll cancel")
    assert "Let me check" in agent.on_line("Yes").speech
    assert started == []


def test_made_up_details_are_rejected():
    for change in ({"member_number": "99999999"}, {"member_name": "Sam Hill"}):
        agent, _ = intake(proposal(**change), Reply(text="Could you repeat that?"))
        assert agent.on_line(DETAILS).speech == "Could you repeat that?"


def test_refused_call_is_explained():
    agent, _ = intake(proposal(), problem="I can't make that call today.")
    agent.on_line(DETAILS)
    turn = agent.on_line("Yes")
    assert turn.hang_up and "can't make that call" in turn.speech


def test_silent_caller():
    agent, _ = intake(Reply(text="Hello?"), Reply(text="Are you there?"))
    turns = [agent.on_line(None) for _ in range(3)]
    assert [t.hang_up for t in turns] == [False, False, True]


def test_clear_yes():
    assert clear_yes("Yep, go ahead.") and clear_yes("That is correct")
    assert not clear_yes("That's not right") and not clear_yes("Hmm")


def test_a_read_back_nobody_heard_cannot_be_agreed_to():
    agent, started = intake(proposal(), proposal())
    assert agent.on_line(DETAILS, lambda words, must=False: must).speech == ""
    assert "Let me check" in agent.on_line("Yes").speech
    assert started == []
