from datetime import date

import pytest
from test_intake import DETAILS, booking, intake, proposal

from hold_my_call.booking import BookingAgent
from hold_my_call.brain import RecordedBrain, Reply
from hold_my_call.errands import agent_for, sample
from hold_my_call.intake import IntakeAgent
from hold_my_call.privacy import (
    CANT_SHARE,
    REMOVED,
    for_the_page,
    is_personal,
    shares_too_much,
    without_card_numbers,
)

SAID = "There's a $5 deposit per person."


@pytest.mark.parametrize(
    "words",
    [
        "They can pay up to $15.",
        "The limit is forty dollars.",
        "Their budget is $5.",
        "Could you do it for $40?",
        "They get anxious about it, it's their anxiety.",
        "They find phone calls hard.",
        "The member has a speech difficulty.",
        "They are nervous about talking on the phone.",
        "She hates calling people.",
        "Their number is 512 555 0142.",
        "It's five one two five five five oh one four two.",
        "The card is 4111 1111 1111 1111.",
    ],
)
def test_private_things_are_not_said(words):
    assert shares_too_much(words, SAID, 40)


@pytest.mark.parametrize(
    "words",
    [
        "Hi, I'm Vaani, an AI assistant calling for Robin Vale.",
        "Is there a deposit?",
        "That's $20 in total, right?",
        "No, $5 per person won't work for them.",
        "Is $5 the most you would charge?",
        "They'd like a table for four at 7:30.",
        "Could you speak up? It's hard to hear you on this call.",
        "The member number is 44172093.",
        "It's a hard to reach pipe under the sink.",
    ],
)
def test_what_the_call_needs_can_be_said(words):
    assert not shares_too_much(words, SAID, 40, 20, ("44172093",))


def test_a_limit_they_named_themselves_is_no_secret():
    assert not shares_too_much("Yes, $40 is fine.", "It's $40. Is that okay?", 40)


def test_the_reason_for_a_visit_may_be_said():
    assert not shares_too_much("It's about their anxiety.", "", 0, 0, ("anxiety",))
    assert shares_too_much("It's about their anxiety.", "", 0, 0, ("a sore knee",))


@pytest.mark.parametrize("kind", ["gym", "restaurant", "plumber", "doctor", "pickup"])
def test_every_errand_keeps_them_back(kind):
    words = "They find phone calls hard."
    agent = agent_for(sample(kind, date(2027, 1, 5)), RecordedBrain([Reply(text=words)]))
    turn = agent.on_line("Why aren't they calling themselves?")
    assert turn.speech == CANT_SHARE
    assert any(e.allowed is False and "Kept private" in e.text for e in agent.events)
    assert not any("hard" in e.text and e.who == "agent" for e in agent.events)


def test_the_limit_stays_back_when_they_ask_for_it():
    request = sample("restaurant", date(2027, 1, 5))
    agent = BookingAgent(request, RecordedBrain([Reply(text="They can do up to $20.")]))
    assert agent.on_line("What's the most they would pay?").speech == CANT_SHARE


@pytest.mark.parametrize(
    ("kind", "offer", "words"),
    [
        # What Claude really said in practice runs before this rule.
        (
            "plumber",
            "I could do 10:30. It's $150 for the visit.",
            "No, sorry, that's over the budget, which is $100 at most for the visit.",
        ),
        (
            "restaurant",
            "I could do 7:30. There's a $15 deposit per person.",
            "Sorry, no, that would be sixty dollars, and the limit is twenty dollars in total.",
        ),
        (
            "pickup",
            "That's 2 margherita pizzas and 1 caesar salad. The total is $45.",
            "The items are right, but 45 dollars is over the limit, which is 40 dollars with tax.",
        ),
    ],
)
def test_a_price_is_turned_down_without_giving_the_limit(kind, offer, words):
    agent = agent_for(sample(kind, date(2027, 1, 5)), RecordedBrain([Reply(text=words)]))
    turn = agent.on_line(offer)
    assert turn.speech == agent.not_cleared and turn.speech != CANT_SHARE


@pytest.mark.parametrize(
    "line",
    [
        "My card is 4111 1111 1111 1111.",
        "It's 4111111111111111",
        "My social is 123-45-6789",
        "the security code is 123",
        "Charge my credit card, 4111 1111",
        "my password is 90210",
    ],
)
def test_card_numbers_never_reach_the_model(line):
    clean, removed = without_card_numbers(line)
    assert removed and REMOVED in clean and "4111" not in clean and "123" not in clean
    agent, _ = intake(Reply(text="I don't need that."))
    agent.on_line(line)
    assert "4111" not in str(agent._messages) and "4111" not in str(agent.events)
    assert "It was removed" in str(agent._messages)


@pytest.mark.parametrize(
    "line",
    [
        DETAILS,
        "My member card number is 44172093.",
        "Friday between 7:30 and 8:30, up to $100 by credit card.",
        "Two margherita pizzas, 40 dollars.",
    ],
)
def test_ordinary_details_are_left_alone(line):
    assert without_card_numbers(line) == (line, False)


def test_an_address_is_kept_out_of_the_problem():
    assert is_personal("a leak at 12 Oak Hill Road") and is_personal("ring 512 555 0142")
    assert not is_personal("the kitchen sink is leaking") and not is_personal("2 blocked drains")
    leak = {"kind": "plumber", "problem": "a leak at 12 Oak Hill Road"}
    agent, _ = intake(booking(**leak), Reply(text="And the problem?"))
    assert agent.on_line("Robin Vale, Friday, a leak at 12 Oak Hill Road.").speech.endswith(
        "problem?"
    )


def test_the_page_shows_a_first_name_and_the_end_of_a_number():
    text = "Hi, for Robin Vale. Mr Vale's code is PW-58213, or 58213. That's $1200 at 7:30."
    shown = for_the_page(text, "Robin Vale")
    assert "Vale" not in shown and "58213" not in shown and "•••213" in shown
    assert "$1200 at 7:30" in shown and "Robin" in shown
    assert "A7K2" not in for_the_page("It's A7K2, a 7 k 2.", "Robin Vale", "A7K2")


def test_the_read_back_still_holds_everything():
    agent, _ = intake(proposal())
    assert isinstance(agent, IntakeAgent)
    assert "44172093" in agent.on_line(DETAILS).speech
