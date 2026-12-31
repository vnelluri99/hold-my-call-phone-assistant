from datetime import datetime

import pytest

from hold_my_call.brain import RecordedBrain, Reply, ToolCall
from hold_my_call.intake import CannotCall, IntakeAgent, clear_yes, greeting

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


NOW = datetime(2027, 1, 5, 14, 0)  # a Tuesday


def intake(*replies, problem=None, **options):
    started = []

    def start(request):
        started.append(request)
        if problem:
            raise CannotCall(problem)
        return "123456"

    return IntakeAgent(
        RecordedBrain(list(replies)), start, "calls dot test", now=lambda: NOW, **options
    ), started


@pytest.mark.parametrize(
    ("hour", "part"), [(9, "morning"), (12, "afternoon"), (17, "evening"), (23, "evening")]
)
def test_greets_like_a_receptionist(hour, part):
    words = greeting(NOW.replace(hour=hour))
    assert words.startswith(f"Good {part}") and "AI assistant" in words
    assert words.endswith("How can I help you today?") and len(words.split()) < 25


def test_says_before_the_yes_that_the_business_is_not_real():
    for options in ({}, {"can_call_back": False}):
        agent, _ = intake(proposal(), **options)
        assert "practice business, not a real one" in agent.on_line(DETAILS).speech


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


def test_a_question_is_not_a_yes():
    assert not clear_yes("Sure, what was the deposit?")


def test_running_out_of_time():
    agent, _ = intake(proposal())
    agent.on_line(DETAILS)
    assert "no call was made" in agent.time_up()
    agent.on_line("Yes")
    assert agent.time_up() == ""  # the call is being made, so say nothing that denies it


def test_a_read_back_nobody_heard_cannot_be_agreed_to():
    agent, started = intake(proposal(), proposal())
    assert agent.on_line(DETAILS, lambda words, must=False: must).speech == ""
    assert "Let me check" in agent.on_line("Yes").speech
    assert started == []


WANTED = "It's for Robin Vale, Friday between 6 and 8, four of us, twenty dollars at most."


def booking(**changes):
    values = {
        "kind": "restaurant",
        "name": "Robin Vale",
        "day": "2027-01-08",
        "earliest": "18:00",
        "latest": "20:00",
        "max_usd": 20,
        "people": 4,
        "problem": "",
        "new_patient": False,
    }
    return Reply(tool_calls=[ToolCall(id="b", name="propose_booking", input={**values, **changes})])


def test_books_a_table():
    agent, started = intake(booking())
    speech = agent.on_line(WANTED).speech
    assert "a table for 4 people on Friday, January 8, between 6 PM and 8 PM" in speech
    assert "deposit up to $20" in speech
    assert "calling the restaurant now" in agent.on_line("Yes").speech
    assert started[0].earliest == 18 * 60


def test_books_a_plumber():
    problem = "the sink is leaking"
    change = {"kind": "plumber", "problem": problem, "earliest": "09:00", "latest": "09:00"}
    agent, started = intake(booking(**change))
    speech = agent.on_line(WANTED).speech
    assert problem in speech and "at 9 AM" in speech and "a visit costing up to $20" in speech
    agent.on_line("Yes")
    assert started[0].problem == problem and started[0].people == 1


@pytest.mark.parametrize(
    "change",
    [
        {"name": "Sam Hill"},
        {"day": "2027-01-04"},
        {"day": "2028-01-08"},
        {"day": "Friday"},
        {"earliest": "20:00", "latest": "18:00"},
        {"earliest": "6 PM"},
        {"day": "2027-01-05", "earliest": "09:00", "latest": "12:00"},
        {"people": 0},
        {"kind": "plumber"},
    ],
)
def test_impossible_bookings_are_not_read_back(change):
    agent, _ = intake(booking(**change), Reply(text="Could you say that again?"))
    assert agent.on_line(WANTED).speech == "Could you say that again?"


@pytest.mark.parametrize("kind", ["gym", "restaurant", "plumber", "doctor", "dentist", "pickup"])
def test_demo_details_only_when_asked_for(kind):
    demo = Reply(tool_calls=[ToolCall(id="s", name="propose_sample", input={"kind": kind})])
    agent, started = intake(demo)
    assert "Robin Vale" in agent.on_line("Demo, please.").speech
    assert agent.on_line("Yes").hang_up and len(started) == 1
    agent, _ = intake(demo, Reply(text="What name?"))
    assert agent.on_line("I need to make a call.").speech == "What name?"


def test_callers_abroad_are_sent_to_the_live_page():
    agent, started = intake(booking(), can_call_back=False)
    speech = agent.on_line(WANTED).speech
    assert "web page" in speech and "call you back" not in speech
    speech = agent.on_line("Yes").speech
    assert "see the result" in speech and "ring you back" not in speech and len(started) == 1


def test_books_a_doctor():
    change = {"kind": "doctor", "problem": "a sore knee", "new_patient": True, "max_usd": 0}
    agent, started = intake(booking(**change))
    speech = agent.on_line(WANTED).speech
    assert "doctor's appointment on Friday" in speech and "no booking fee" in speech
    assert "a sore knee, for a new patient" in speech
    agent.on_line("Yes")
    assert started[0].new_patient and started[0].private == "a sore knee"


HUNGRY = (
    "It's for Robin Vale, two margherita pizzas and a caesar salad, Friday 6 to 7, $40 at most."
)


def order(**changes):
    values = {
        "name": "Robin Vale",
        "day": "2027-01-08",
        "earliest": "18:00",
        "latest": "19:00",
        "max_usd": 40,
        "items": [
            {"name": "margherita pizzas", "quantity": 2},
            {"name": "caesar salad", "quantity": 1},
        ],
        "swaps": False,
    }
    return Reply(tool_calls=[ToolCall(id="o", name="propose_order", input={**values, **changes})])


def test_orders_food():
    agent, started = intake(order())
    speech = agent.on_line(HUNGRY).speech
    assert "2 margherita pizzas and 1 caesar salad for pickup on Friday" in speech
    assert "up to $40 in total" in speech and "I won't place the order" in speech
    assert "calling the restaurant now" in agent.on_line("Yes").speech
    assert started[0].items[0].quantity == 2


@pytest.mark.parametrize(
    "change",
    [
        {"items": []},
        {"items": [{"name": "caesar salad", "quantity": 1}] * 4},
        {"items": [{"name": "garlic bread", "quantity": 1}]},
        {"items": [{"name": "caesar salad", "quantity": 0}]},
        {"max_usd": 0},
        {"name": "Sam Hill"},
        {"day": "2027-01-04"},
    ],
)
def test_impossible_orders_are_not_read_back(change):
    agent, _ = intake(order(**change), Reply(text="Could you say that again?"))
    assert agent.on_line(HUNGRY).speech == "Could you say that again?"


@pytest.mark.parametrize(
    ("words", "taken"),
    [
        ("My son is allergic to nuts.", False),
        ("We have a peanut allergy.", False),
        ("No allergies.", True),
        ("Nobody's allergic, no food allergies.", True),
    ],
)
def test_orders_with_an_allergy_are_not_taken(words, taken):
    agent, _ = intake(order(), Reply(text="Please ring them yourself."))
    speech = agent.on_line(f"{HUNGRY} {words}").speech
    assert ("Is that right" in speech) is taken
