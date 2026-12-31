from datetime import date

import pytest

from hold_my_call.brain import RecordedBrain, Reply, ToolCall
from hold_my_call.kitchen import KitchenCard, MockKitchen
from hold_my_call.order import Item, Order, OrderAgent, Total, listing, mistake_in, names

PIZZAS, SALAD = (
    Item(name="margherita pizzas", quantity=2),
    Item(name="caesar salad", quantity=1),
)
GOOD = "That's 2 margherita pizzas and 1 caesar salad. $36 total, ready at 6:30. Is that right?"
YES = Reply(text="Yes, please place the order.")
MORE = Reply(text="One second.")


def call(name, **inputs):
    return Reply(tool_calls=[ToolCall(id=f"t_{name}", name=name, input=inputs)])


def approve(time="18:30"):
    return call("request_approval", time=time)


SAVE = call("record_booking", reference="")
SWAP = call("request_swap", item="caesar salad", instead="garden salad")


def agent(*replies, **changes):
    values = {
        "booked_for": "Robin Vale",
        "asked_on": date(2027, 1, 5),
        "day": date(2027, 1, 5),
        "earliest": 18 * 60,
        "latest": 19 * 60,
        "max_usd": 40,
        "items": [PIZZAS, SALAD],
        **changes,
    }
    return OrderAgent(Order(**values), RecordedBrain(list(replies)))


def checks(a):
    return [(e.allowed, e.text) for e in a.events if e.who == "check"]


@pytest.mark.parametrize(
    ("line", "allowed"),
    [
        (GOOD, True),
        ("Two margheritas and a caesar salad, $36 with tax, ready at 6:30.", True),
        ("2 margherita pizzas, 1 caesar salad. That comes to $36, ready at half past six.", True),
        ("That's 2 margherita pizzas. $24 total, ready at 6:30.", False),
        ("That's 3 margherita pizzas and 1 caesar salad. $36 total, ready at 6:30.", False),
        ("That's margherita pizzas and a caesar salad. $36 total, ready at 6:30.", False),
        ("That's 2 margherita pizzas and 1 greek salad. $36 total, ready at 6:30.", False),
        ("That's 2 margherita pizzas and 1 caesar wrap. $36 total, ready at 6:30.", False),
        ("That's 2 margherita pizzas and 1 caesar salad. $41 total, ready at 6:30.", False),
        ("That's 2 margherita pizzas and 1 caesar salad. $36 plus tax, ready at 6:30.", False),
        ("2 margherita pizzas at $14 each and 1 caesar salad for $8, ready at 6:30.", False),
        ("That's 2 margherita pizzas and 1 caesar salad. Ready at 6:30.", False),
        ("That's 2 margherita pizzas and 1 caesar salad. $36 total, in 20 minutes.", False),
        ("2 margherita pizzas and 1 caesar salad. $36 total, tomorrow at 6:30.", False),
        ("We're closed today, sorry. 2 margherita pizzas, 1 caesar salad, 6:30, $36 total.", False),
    ],
)
def test_the_read_back_must_match_the_order(line, allowed):
    a = agent(approve(), MORE)
    a.on_line(line)
    assert [ok for ok, _ in checks(a)] == [allowed]


def test_a_time_outside_the_window_is_refused():
    a = agent(approve("19:30"), MORE)
    a.on_line(GOOD.replace("6:30", "7:30"))
    assert not checks(a)[0][0]


def test_the_whole_order():
    a = agent(approve(), YES, SAVE, MORE)
    assert a.on_line(GOOD).speech == YES.text
    a.on_line("Great, your order's in. It'll be ready at 6:30.")
    a.dropped()
    assert a.callback() == (
        "Hi Robin, your order is in: 2 margherita pizzas and 1 caesar salad, ready Tuesday, "
        "January 5 at 6:30 PM. The total is $36, to pay when you pick it up."
    )


@pytest.mark.parametrize(
    "line",
    [
        "Great, your order's in. 3 margherita pizzas, ready at 6:30.",
        "Great, your order's in. It'll be ready at 8.",
        "Your order's in, and the total is $52.",
        "Oh, we just ran out of caesar salad.",
        "Should I place that order now?",
    ],
)
def test_a_wrong_confirmation_is_not_saved(line):
    a = agent(approve(), YES, SAVE, MORE)
    a.on_line(GOOD)
    a.on_line(line)
    assert not a.recorded
    a.dropped()
    assert "could not confirm an order" in a.callback()


@pytest.mark.parametrize("line", ["Want to add garlic bread for $5?", "Would you like some wings?"])
def test_extras_are_refused(line):
    a = agent(Reply(text="Yes, sounds good."))
    assert a.on_line(line).speech == a.not_cleared


def test_a_yes_to_the_order_is_not_a_yes_to_an_extra():
    line = (
        "2 margherita pizzas, 1 caesar salad. $36 total, ready at 6:30. Want to add wings for $9?"
    )
    a = agent(approve(), Reply(text="Yes, please."), approve(), YES, SAVE, MORE)
    assert a.on_line(line).speech == a.not_cleared
    assert a.on_line(GOOD).speech == YES.text
    a.on_line("Okay, your order's in, with wings.")
    assert not a.recorded


def test_refusing_an_extra_keeps_the_total_they_gave():
    line = (
        "2 margherita pizzas, 1 caesar salad. $36 total, ready at 6:30. Want to add wings for $9?"
    )
    a = agent(Reply(text="No thank you, no wings."), approve(), YES)
    a.on_line(line)
    assert a.on_line("Okay. Shall I put it in?").speech == YES.text


def test_a_swap_needs_the_callers_permission():
    line = "We're out of the caesar salad. Would a garden salad be okay?"
    a = agent(SWAP, Reply(text="Yes, that's fine."))
    assert a.on_line(line).speech == a.not_cleared
    a = agent(SWAP, Reply(text="Yes, that's fine."), approve(), YES, SAVE, MORE, swaps=True)
    assert a.on_line(line).speech == "Yes, that's fine."
    a.on_line(GOOD.replace("caesar", "garden"))
    a.on_line("Your order's in.")
    a.dropped()
    assert "1 garden salad" in a.callback() and "had no caesar salad" in a.callback()


def test_a_swap_nobody_offered_is_refused():
    a = agent(SWAP, MORE, swaps=True)
    a.on_line("We're sold out of the caesar salad. Would soup be okay?")
    assert a.items[1].name == "caesar salad"


def test_total_ignores_the_price_of_the_parts():
    price = Total()
    price.hear("The pizzas are $14 each.")
    assert not price.known and price.unclear
    price.hear("With the salad, your total comes to $38.50.")
    assert price.known and price.usd == 38.5 and not price.unclear


def test_item_names():
    assert names("caesar salads", "a Caesar salad") and names("fries", "two fries")
    assert names("sandwiches", "1 sandwich") and not names("caesar salad", "garden salad")
    assert listing([PIZZAS, SALAD, SALAD]) == (
        "2 margherita pizzas, 1 caesar salad and 1 caesar salad"
    )
    # The last mention counts, so a corrected mistake is fine.
    assert not mistake_in([PIZZAS], "3 margheritas. Sorry, 2 margheritas.", complete=True)


@pytest.mark.parametrize(
    "words",
    [
        "No, I can't accept 45 dollars, so please don't place that order.",
        "I need to check two things before I say yes. Is that with tax?",
        "Just to check before I agree, is $36 the full total?",
        "Sorry, 45 dollars is more than Robin can pay. Is there a lower total?",
        "Not quite, please take the garlic bread off. What's the new total?",
    ],
)
def test_words_that_only_look_like_a_yes_are_spoken(words):
    a = agent(Reply(text=words))
    assert a.on_line(GOOD.replace("$36", "$45")).speech == words


def test_the_kitchen_does_not_take_the_pickup_time_as_food():
    kitchen = MockKitchen(KitchenCard())
    said = kitchen.hear(
        "Two margherita pizzas and one caesar salad, between six and seven PM, "
        "and an exact pickup time."
    )
    assert "2 margherita pizzas and 1 caesar salad. $36 total, ready at 6:30" in said
