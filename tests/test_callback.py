import pytest

from hold_my_call.callback import CallbackAgent, news, opening

NEWS = "Hi Robin, your doctor's appointment is booked."


def callback(**options):
    heard = []
    agent = CallbackAgent(
        "Robin Vale",
        NEWS,
        told=lambda: heard.append("told"),
        refused=lambda: heard.append("refused"),
        **options,
    )
    return agent, heard


def test_the_opening_gives_nothing_away():
    assert opening("Robin").endswith("Am I speaking with Robin?")
    assert news(NEWS) == "Thank you, Robin. Your doctor's appointment is booked."
    assert news("Something else.") == "Thank you. Something else."


@pytest.mark.parametrize(
    "answer",
    [
        "Yes.",
        "Yeah, who's this?",
        "Speaking.",
        "Yes, this is Robin Vale.",
        "It's me.",
        "Um, y-yes.",
        "Oh, hi, yes it is.",
        "That's right.",
        "This is she.",
        "Yes, go ahead.",
    ],
)
def test_the_right_person_hears_the_result(answer):
    agent, heard = callback()
    assert "appointment is booked" in agent.on_line(answer).speech and heard == ["told"]


@pytest.mark.parametrize(
    "answer",
    [
        "Hello?",
        "Yes?",
        "Who is this?",
        "What is it about?",
        "Hi, this is Robin.",  # how voicemail starts, too
        "One moment.",
        "Okay.",
        "Sure, who is it?",
        "Go ahead and say your name and why you're calling.",
        "Yes, this is Robin's wife.",
        "Yes, he's right here.",
        "Yes, one moment, I'll get him.",
        "Yes, can I take a message?",
        "Thanks for calling, please hold.",
        None,
    ],
)
def test_anyone_else_is_asked_again(answer):
    agent, heard = callback()
    turn = agent.on_line(answer)
    assert "only for Robin" in turn.speech and "doctor" not in turn.speech
    assert not turn.hang_up and heard == []
    assert "appointment is booked" in agent.on_line("This is Robin.").speech


@pytest.mark.parametrize("answer", ["No.", "No, wrong number.", "Robin isn't here."])
def test_the_wrong_person_learns_nothing(answer):
    agent, heard = callback()
    turn = agent.on_line(answer)
    assert turn.hang_up and "doctor" not in turn.speech and heard == ["refused"]


@pytest.mark.parametrize(
    "lines",
    [
        ["You've reached Robin. Leave a message after the tone."],
        ["Hi, this is Robin.", "I can't come to the phone."],
        ["Yes, hello, this is the voicemail of Robin."],
        [None, None],
    ],
)
def test_voicemail_only_gets_a_request_to_call_back(lines):
    agent, heard = callback()
    turns = [agent.on_line(line) for line in lines]
    assert turns[-1].hang_up and "Please call me back" in turns[-1].speech
    assert not any("doctor" in turn.speech for turn in turns) and heard == []


def test_it_does_not_ask_for_ever():
    agent, heard = callback()
    assert [agent.on_line("Hm.").hang_up for _ in range(4)] == [False, False, False, True]
    assert heard == ["refused"]


def test_the_result_can_be_repeated():
    agent, _ = callback()
    agent.on_line("Yes")
    assert "appointment is booked" in agent.on_line("Yes please.").speech
    assert "appointment is booked" in agent.on_line("Sorry, what was that?").speech
    turn = agent.on_line("No thanks.")
    assert turn.hang_up and "Goodbye" in turn.speech
    assert "Goodbye" in agent.time_up()
